"""Colorado Secretary of State business registry (data.colorado.gov).

Dataset: "Business Entities in Colorado" (4ykn-tg5h), public domain,
served through the Socrata API. No key needed; an optional app token
(SOCRATA_APP_TOKEN) raises the rate limit.

What it gives us: name, principal address, entity type, status and
formation date. What it doesn't: phone, email or website - those come
from later enrichment steps.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, timedelta

ENDPOINT = "https://data.colorado.gov/resource/4ykn-tg5h.json"
PAGE_SIZE = 1000
SOURCE_NAME = "colorado_sos"


@dataclass
class SosRecord:
    source_id: str
    name: str
    address: str | None
    city: str | None
    state: str | None
    zip: str | None
    entity_type: str | None
    status: str | None
    formed_on: str | None  # YYYY-MM-DD
    agent_org: str | None  # registered-agent company, if one is used


def build_where(city: str, since: date, good_standing_only: bool = True) -> str:
    """SoQL WHERE clause: one city, formed on/after `since`."""
    city_sql = city.upper().replace("'", "''")
    clauses = [
        f"upper(principalcity) = '{city_sql}'",
        f"entityformdate >= '{since.isoformat()}T00:00:00.000'",
    ]
    if good_standing_only:
        clauses.append("entitystatus = 'Good Standing'")
    return " AND ".join(clauses)


def parse_record(raw: dict) -> SosRecord:
    formed = raw.get("entityformdate")
    return SosRecord(
        source_id=raw["entityid"],
        name=(raw.get("entityname") or "").strip(),
        address=raw.get("principaladdress1"),
        city=raw.get("principalcity"),
        state=raw.get("principalstate"),
        zip=raw.get("principalzipcode"),
        entity_type=raw.get("entitytype"),
        status=raw.get("entitystatus"),
        formed_on=formed[:10] if formed else None,
        agent_org=raw.get("agentorganizationname"),
    )


def _get(params: dict, app_token: str | None, timeout: int = 30) -> list[dict]:
    url = f"{ENDPOINT}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    if app_token:
        req.add_header("X-App-Token", app_token)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch(
    city: str,
    days: int = 90,
    app_token: str | None = None,
    max_records: int = 5000,
    good_standing_only: bool = True,
) -> list[SosRecord]:
    """Fetch businesses registered in `city` within the last `days` days."""
    since = date.today() - timedelta(days=days)
    where = build_where(city, since, good_standing_only)
    records: list[SosRecord] = []
    offset = 0
    while len(records) < max_records:
        page = _get(
            {
                "$where": where,
                "$order": "entityformdate DESC, entityid",
                "$limit": min(PAGE_SIZE, max_records - len(records)),
                "$offset": offset,
            },
            app_token,
        )
        if not page:
            break
        records.extend(parse_record(r) for r in page)
        offset += len(page)
        if len(page) < PAGE_SIZE:
            break
    return records
