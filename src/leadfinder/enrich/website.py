"""Check whether a lead already has a website, using only free lookups.

For a lead with a listed website: load it and mark it live or broken
(a broken site is a lead too: "your website is down").

For a lead with no website listed:
  1. If its email is on its own domain (info@joesbakery.com), try that domain.
  2. Otherwise guess domains from the name (joesbakery.com, joes-bakery.com,
     joesbakerydenver.com, ...).
  3. Skip guesses that don't exist in DNS; load the rest and look for the
     business name on the page.

Results:
  found      - a live page with the business name on it; they have a site
  maybe      - a live page, but the name couldn't be confirmed; check by hand
  not_found  - no live site at any guess
  live / broken - for leads whose website was already listed
Parked or for-sale domains never count as a website.
"""

from __future__ import annotations

import re
import socket
import ssl
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from urllib.parse import urlparse

from ..sources.osm import PLATFORM_DOMAINS, SOCIAL_DOMAINS, _domain, _matches
from .match import normalize_name

USER_AGENT = "Mozilla/5.0 (compatible; leadfindr/0.1; +https://github.com/sserran0/leadfindr)"
TIMEOUT = 8
MAX_BYTES = 300_000
MIN_GUESS_LENGTH = 6   # "pizza.com" belongs to someone else; don't guess from very short names

FREEMAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "aol.com", "icloud.com", "me.com", "mac.com", "comcast.net",
    "att.net", "q.com", "centurylink.net", "protonmail.com", "proton.me", "gmx.com",
}
PARKED_MARKERS = (
    "domain is for sale", "this domain may be for sale", "buy this domain", "domain for sale",
    "is available for purchase", "domain has expired", "this domain has been registered",
    "parkingcrew", "sedoparking", "hugedomains", "afternic", "dan.com", "bodis.com",
    "godaddy.com/forsale", "related searches", "parked free",
)


@dataclass
class Page:
    url: str          # final URL after redirects
    status: int
    text: str


@dataclass
class CheckResult:
    lead_id: int
    result: str            # found | maybe | not_found | live | broken
    url: str | None = None
    note: str | None = None


def city_slug(city: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (city or "").lower())


def domain_guesses(name: str, city: str | None = None, email: str | None = None,
                   limit: int = 8) -> list[str]:
    """Likely domains for a business, most likely first."""
    guesses: list[str] = []
    if email and "@" in email:
        dom = email.rsplit("@", 1)[1].strip().lower()
        if dom and dom not in FREEMAIL and not _matches(dom, SOCIAL_DOMAINS):
            guesses.append(dom)

    tokens = [t for t in normalize_name(name).split() if t != "and"]
    joined = "".join(tokens)
    if len(joined) >= MIN_GUESS_LENGTH:
        guesses += [f"{joined}.com", f"{joined}.net", f"{joined}.co"]
        if len(tokens) > 1:
            guesses.append(f"{'-'.join(tokens)}.com")
        with_and = "".join(normalize_name(name).split())
        if with_and != joined:
            guesses.append(f"{with_and}.com")
        slug = city_slug(city)
        if slug and slug not in joined:
            guesses.append(f"{joined}{slug}.com")

    out = []
    for g in guesses:
        if g not in out:
            out.append(g)
    return out[:limit]


def resolves(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 443)
        return True
    except (socket.gaierror, UnicodeError, OSError):
        return False


def fetch_page(url: str) -> Page | None:
    """GET a page (following redirects). None if it can't be reached at all."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read(MAX_BYTES)
            return Page(resp.geturl(), resp.status, body.decode("utf-8", errors="ignore"))
    except urllib.error.HTTPError as e:
        return Page(e.geturl() or url, e.code, "")
    except (urllib.error.URLError, ssl.SSLError, TimeoutError, ConnectionError, OSError,
            ValueError):
        return None


def fetch_site(host_or_url: str) -> Page | None:
    """Try https, then http."""
    if "://" in host_or_url:
        page = fetch_page(host_or_url)
        if page is not None or host_or_url.startswith("http://"):
            return page
        host_or_url = urlparse(host_or_url).hostname or host_or_url
    return fetch_page(f"https://{host_or_url}") or fetch_page(f"http://{host_or_url}")


def online() -> bool:
    """Can we reach the web at all? Without this, being offline would mark
    every listed website as broken."""
    for url in ("https://example.com", "https://www.wikipedia.org"):
        page = fetch_page(url)
        if page is not None and page.status < 400:
            return True
    return False


def _letters(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def classify_page(page: Page | None, name: str) -> str:
    """down | parked | social | platform | confirmed | unconfirmed"""
    if page is None or page.status >= 400:
        return "down"
    host = _domain(page.url)
    if _matches(host, SOCIAL_DOMAINS):
        return "social"
    if _matches(host, PLATFORM_DOMAINS):
        return "platform"
    lower = page.text.lower()
    if any(m in lower for m in PARKED_MARKERS) or len(lower.strip()) < 200:
        return "parked"
    tokens = [t for t in normalize_name(name).split() if t != "and"]
    # "Rock & Roll" may be written "Rock and Roll" on the page, or the other way round
    variants = {"".join(tokens), "".join(normalize_name(name).split())}
    text = _letters(page.text)
    # A one-word name ("Bloom") shows up on plenty of unrelated pages; never confirm on it alone.
    if len(tokens) >= 2 and any(v and v in text for v in variants):
        return "confirmed"
    return "unconfirmed"


def check_lead(lead: dict) -> CheckResult:
    lid, name = lead["id"], lead["name"]

    if lead.get("website_status") in ("listed", "broken") and lead.get("website"):
        cls = classify_page(fetch_site(lead["website"]), name)
        if cls in ("down", "parked"):
            return CheckResult(lid, "broken", lead["website"], cls)
        return CheckResult(lid, "live", lead["website"])

    maybe = None
    for host in domain_guesses(name, lead.get("city"), lead.get("email")):
        if not resolves(host):
            continue
        page = fetch_site(host)
        cls = classify_page(page, name)
        if cls == "confirmed":
            return CheckResult(lid, "found", page.url)
        if cls == "unconfirmed" and maybe is None:
            maybe = page.url
    if maybe:
        return CheckResult(lid, "maybe", maybe, "live page; business name not confirmed")
    return CheckResult(lid, "not_found")


SELECT = """
SELECT id, name, city, email, website, website_status FROM leads
WHERE is_chain = 0
  AND stage IN ('new', 'qualified')
  AND website_status IN ('none', 'social_only', 'listed', 'broken')
  {recheck}
  {extra}
ORDER BY (phone IS NOT NULL OR email IS NOT NULL) DESC, id
"""


def select_leads(conn, city=None, callable_only=False, recheck=False, limit=None) -> list[dict]:
    extra, params = "", []
    if city:
        extra += " AND upper(city) = upper(?)"
        params.append(city)
    if callable_only:
        extra += " AND ((phone IS NOT NULL AND phone != '') OR (email IS NOT NULL AND email != ''))"
    recheck_sql = "" if recheck else (
        "AND (website_checked_at IS NULL OR website_checked_at < datetime('now', '-30 days'))")
    sql = SELECT.format(recheck=recheck_sql, extra=extra)
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return [dict(r) for r in conn.execute(sql, params)]


def save(conn, r: CheckResult) -> None:
    if r.result in ("live", "broken"):
        conn.execute(
            "UPDATE leads SET website_status = ?, website_check = ?, website_checked_at = "
            "datetime('now'), updated_at = datetime('now') WHERE id = ?",
            (r.result, r.result, r.lead_id))
    elif r.result == "found":
        conn.execute(
            "UPDATE leads SET website_status = 'live', website = COALESCE(website, ?), "
            "website_check = 'found', possible_website = NULL, website_checked_at = "
            "datetime('now'), updated_at = datetime('now') WHERE id = ?",
            (r.url, r.lead_id))
    else:  # maybe / not_found: still a lead
        conn.execute(
            "UPDATE leads SET website_check = ?, possible_website = ?, website_checked_at = "
            "datetime('now'), updated_at = datetime('now') WHERE id = ?",
            (r.result, r.url, r.lead_id))


def run(conn, leads: list[dict], workers: int = 16, on_progress=None) -> dict:
    counts = {"found": 0, "maybe": 0, "not_found": 0, "live": 0, "broken": 0}
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(check_lead, lead) for lead in leads]
        for fut in as_completed(futures):
            r = fut.result()
            with conn:   # writes happen on this thread only (sqlite connections aren't shared)
                save(conn, r)
            counts[r.result] += 1
            done += 1
            if on_progress:
                on_progress(done, len(leads), counts)
    return counts
