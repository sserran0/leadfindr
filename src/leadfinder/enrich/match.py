"""Link Colorado SOS registrations to OpenStreetMap businesses.

SOS tells us a business exists and when it formed; OSM tells us it has a
storefront and how to reach it. A link between the two means "same
business". Scoring is name similarity, adjusted by address:

- same street number and street  -> strong boost
- same street only               -> small boost
- both addresses present, differ -> penalty (SOS often lists a home
  address, so a different address alone doesn't rule a match out; it
  just sends the pair to manual review)
- an address missing             -> name only, discounted

Pairs at or above AUTO_THRESHOLD link automatically. Pairs between
REVIEW_THRESHOLD and AUTO_THRESHOLD wait for you to confirm or reject.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from difflib import SequenceMatcher

AUTO_THRESHOLD = 0.85
REVIEW_THRESHOLD = 0.70
MIN_NAME_FOR_AUTO = 0.85  # auto-linking also needs a strong name match on its own

NAME_STOPWORDS = {
    "llc", "l", "c", "inc", "incorporated", "co", "corp", "corporation",
    "company", "ltd", "limited", "pllc", "plc", "lp", "llp", "pc", "dba", "the",
}
STREET_ABBREV = {
    "street": "st", "avenue": "ave", "road": "rd", "drive": "dr",
    "boulevard": "blvd", "lane": "ln", "court": "ct", "place": "pl",
    "parkway": "pkwy", "highway": "hwy", "circle": "cir", "trail": "trl",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "suite": "ste", "unit": "ste",
}


def normalize_name(name: str) -> str:
    s = name.lower().replace("&", " and ").replace("'", "").replace("’", "")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    tokens = [t for t in s.split() if t not in NAME_STOPWORDS]
    return " ".join(tokens)


def normalize_address(address: str | None) -> tuple[str | None, str | None]:
    """Returns (house_number, street) with common abbreviations applied."""
    if not address:
        return None, None
    s = re.sub(r"[^a-z0-9 ]+", " ", address.lower())
    # drop anything from a unit/suite marker onward
    s = re.split(r"\b(?:ste|suite|unit|apt)\b", s)[0]
    tokens = [STREET_ABBREV.get(t, t) for t in s.split()]
    if not tokens:
        return None, None
    if tokens[0].isdigit():
        return tokens[0], " ".join(tokens[1:]) or None
    return None, " ".join(tokens)


def name_score(a: str, b: str) -> float:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # Character similarity alone over-rewards a shared first word
    # ("sunrise nails" vs "sunrise bagels"), so average it with a
    # word-by-word comparison: each word of the shorter name against
    # its closest word in the longer one.
    seq = SequenceMatcher(None, na, nb).ratio()
    ta, tb = na.split(), nb.split()
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    words = sum(max(SequenceMatcher(None, w, x).ratio() for x in long_) for w in short) / len(short)
    return round((seq + words) / 2, 3)


def address_score(a: str | None, b: str | None) -> float | None:
    na, sa = normalize_address(a)
    nb, sb = normalize_address(b)
    if not sa or not sb:
        return None
    street_same = SequenceMatcher(None, sa, sb).ratio() >= 0.85
    if street_same and na and nb and na == nb:
        return 1.0
    if street_same and (na is None or nb is None):
        return 0.5
    return 0.0


def match_score(sos: dict, osm: dict) -> float:
    ns = name_score(sos["name"], osm["name"])
    ad = address_score(sos.get("address"), osm.get("address"))
    if ad is None:
        score = ns * 0.85
    else:
        score = 0.7 * ns + 0.3 * ad
    # A shared address supports a name match but can't replace one:
    # neighbors in a strip mall share an address. Without a strong name
    # match, the best a pair can get is manual review.
    if ns < MIN_NAME_FOR_AUTO:
        score = min(score, AUTO_THRESHOLD - 0.01)
    return round(score, 3)


def _tokens(name: str) -> set[str]:
    return {t for t in normalize_name(name).split() if len(t) > 1}


COMMON_TOKEN_LIMIT = 150  # words shared by more OSM names than this don't count as a link


def candidate_pairs(sos_rows, osm_rows, common_limit: int = COMMON_TOKEN_LIMIT):
    """Only compare pairs that share at least one distinctive name word.

    Words like "denver", "services" or "and" appear in hundreds of names; using
    them would compare nearly everything with everything in a big city. A name
    made only of common words still falls back to them so it isn't skipped.
    """
    index = defaultdict(list)
    for o in osm_rows:
        for t in _tokens(o["name"]):
            index[t].append(o)
    for s in sos_rows:
        tokens = _tokens(s["name"])
        distinctive = {t for t in tokens if len(index.get(t, ())) <= common_limit}
        seen = set()
        for t in distinctive or tokens:
            for o in index.get(t, ()):
                if o["id"] not in seen:
                    seen.add(o["id"])
                    yield s, o


LINK_UPSERT = """
INSERT INTO lead_links (sos_lead_id, osm_lead_id, score, status)
VALUES (?, ?, ?, ?)
ON CONFLICT (sos_lead_id, osm_lead_id) DO UPDATE SET
    score = excluded.score,
    status = CASE WHEN lead_links.status IN ('confirmed', 'rejected')
                  THEN lead_links.status ELSE excluded.status END
"""


def run(conn: sqlite3.Connection, city: str | None = None,
        auto: float = AUTO_THRESHOLD, review: float = REVIEW_THRESHOLD) -> dict:
    """Score SOS x OSM pairs and store links. Your confirm/reject decisions are kept."""
    where, params = "", []
    if city:
        where, params = " AND upper(city) = upper(?)", [city]
    sos = [dict(r) for r in conn.execute(
        f"SELECT id, name, address FROM leads WHERE source = 'colorado_sos'{where}", params)]
    osm = [dict(r) for r in conn.execute(
        f"SELECT id, name, address FROM leads WHERE source = 'osm'{where}", params)]

    counts = {"compared": 0, "auto": 0, "review": 0}
    with conn:
        for s, o in candidate_pairs(sos, osm):
            counts["compared"] += 1
            score = match_score(s, o)
            if score >= auto:
                status = "auto"
            elif score >= review:
                status = "review"
            else:
                continue
            counts[status] += 1
            conn.execute(LINK_UPSERT, (s["id"], o["id"], score, status))
    return counts
