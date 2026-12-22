"""CSV exports for outreach, one preset per way you'll work the list."""

from __future__ import annotations

import csv
import sqlite3
from datetime import date
from pathlib import Path

NO_SITE = "l.website_status IN ('none', 'social_only')"

PRESETS = {
    # Ready to call: phone listed, no website (or social media only)
    "call-list": f"l.is_chain = 0 AND l.phone IS NOT NULL AND l.phone != '' AND {NO_SITE}",
    # Ready to email
    "email-list": f"l.is_chain = 0 AND l.email IS NOT NULL AND l.email != '' AND {NO_SITE}",
    # No website and no contact info listed: look these up by hand
    "lookup": (f"l.is_chain = 0 AND {NO_SITE} AND (l.phone IS NULL OR l.phone = '') "
               "AND (l.email IS NULL OR l.email = '')"),
    # Listed website is down or parked: pitch a fix/rebuild
    "broken-sites": ("l.is_chain = 0 AND l.website_status = 'broken' AND "
                     "((l.phone IS NOT NULL AND l.phone != '') OR (l.email IS NOT NULL AND l.email != ''))"),
    # Everything, chains included
    "all": "1 = 1",
}

COLUMNS = [
    "id", "name", "category", "phone", "email", "social_url", "website",
    "website_status", "website_check", "possible_website", "address", "city", "zip", "registered_on", "stage",
    "times_contacted", "last_contacted", "last_outcome", "source", "notes",
]

QUERY = """
SELECT l.id, l.name, l.category, l.phone, l.email, l.social_url, l.website,
       l.website_status, l.website_check, l.possible_website, l.address, l.city, l.zip,
       -- formation date: the lead's own (SOS) or from a linked SOS registration
       COALESCE(l.formed_on, (
           SELECT s.formed_on FROM lead_links k JOIN leads s ON s.id = k.sos_lead_id
           WHERE k.osm_lead_id = l.id AND k.status IN ('auto', 'confirmed')
           ORDER BY k.score DESC LIMIT 1)) AS registered_on,
       l.stage,
       (SELECT COUNT(*) FROM outreach_log o WHERE o.lead_id = l.id) AS times_contacted,
       (SELECT datetime(MAX(o.created_at), 'localtime') FROM outreach_log o
        WHERE o.lead_id = l.id) AS last_contacted,
       (SELECT o.outcome FROM outreach_log o WHERE o.lead_id = l.id
        ORDER BY o.created_at DESC, o.id DESC LIMIT 1) AS last_outcome,
       l.source,
       '' AS notes
FROM leads l
WHERE {where}
  -- never export anyone on the do-not-contact list
  AND NOT EXISTS (SELECT 1 FROM do_not_contact d
                  WHERE d.lead_id = l.id
                     OR (d.phone IS NOT NULL AND d.phone = l.phone)
                     OR (d.email IS NOT NULL AND lower(d.email) = lower(l.email)))
  {extra}
ORDER BY l.category IS NULL, l.category, l.name
"""


def readable_category(category: str | None) -> str:
    """'shop=car_repair' -> 'car repair'"""
    if not category:
        return ""
    return category.split("=", 1)[-1].replace("_", " ")


def rows(conn: sqlite3.Connection, preset: str, city: str | None = None,
         stages: list[str] | None = None) -> list[dict]:
    if preset not in PRESETS:
        raise ValueError(f"unknown preset {preset!r}; choose from {', '.join(PRESETS)}")
    extra, params = "", []
    if city:
        extra += " AND upper(l.city) = upper(?)"
        params.append(city)
    if stages:
        extra += f" AND l.stage IN ({', '.join('?' * len(stages))})"
        params.extend(stages)
    sql = QUERY.format(where=PRESETS[preset], extra=extra)
    out = []
    for r in conn.execute(sql, params):
        d = dict(r)
        d["category"] = readable_category(d["category"])
        out.append(d)
    return out


def default_path(preset: str, city: str | None = None, today: date | None = None) -> Path:
    today = today or date.today()
    slug = f"-{city.lower().replace(' ', '-')}" if city else ""
    return Path("data") / f"{preset}{slug}-{today.isoformat()}.csv"


def write_csv(path: str | Path, data: list[dict]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel shows accented names (e.g. "Café") correctly
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(data)
    return path
