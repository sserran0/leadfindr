"""OpenStreetMap businesses via the Overpass API (free, no key).

Gives us real storefronts with whatever contact tags mappers added:
phone, email, website, social links. Coverage is good for shops and
restaurants and weak for trades with no storefront. A missing `website`
tag only means nobody mapped one, so treat "none" as "unverified".

Overpass is a shared community service: keep queries small and don't
run them in a loop. https://wiki.openstreetmap.org/wiki/Overpass_API
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

# Public Overpass servers, tried in order. The main one is often overloaded
# (502/504), especially for big cities, so we fall back to the others.
ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
RETRYABLE_STATUS = {429, 502, 503, 504}
ROUNDS = 3                 # passes through all servers before giving up on a group
BACKOFF_SECONDS = (0, 10, 30)
PAUSE_BETWEEN_GROUPS = 2   # be polite to a shared community service
SOURCE_NAME = "osm"
USER_AGENT = "leadfindr/0.1 (https://github.com/sserran0/leadfindr)"

# amenity / leisure values that are local businesses (not benches, parking, etc.)
AMENITY_VALUES = (
    "restaurant|cafe|bar|pub|fast_food|ice_cream|food_court|biergarten|"
    "dentist|doctors|clinic|veterinary|pharmacy|car_repair|car_wash|"
    "childcare|driving_school|language_school|music_school|"
    "beauty|hairdresser|massage|tattoo"
)
LEISURE_VALUES = "fitness_centre|sports_centre|dance|escape_game|bowling_alley"

SOCIAL_DOMAINS = (
    "facebook.com", "fb.com", "instagram.com", "tiktok.com",
    "x.com", "twitter.com", "linkedin.com", "yelp.com",
)
PLATFORM_DOMAINS = (
    "square.site", "squareup.com", "toasttab.com", "vagaro.com",
    "linktr.ee", "booksy.com", "schedulicity.com", "styleseat.com",
    "clover.com", "doordash.com", "grubhub.com", "ubereats.com",
    "business.site", "godaddysites.com",
)

TAG_KEYS = ("shop", "craft", "office", "healthcare", "amenity", "leisure")


@dataclass
class OsmRecord:
    source_id: str          # "node/123", "way/456"
    name: str
    address: str | None
    city: str | None
    state: str | None
    zip: str | None
    category: str | None    # e.g. "shop=bakery"
    lat: float | None
    lon: float | None
    phone: str | None
    email: str | None
    website: str | None
    social_url: str | None
    website_status: str     # none | social_only | platform_only | listed
    is_chain: int           # 1 if tagged with a brand (chains already have sites)


# One query per group keeps each request small enough for busy servers.
GROUPS = {
    "shops": 'nwr["name"]["shop"](area.a);',
    "trades": 'nwr["name"]["craft"](area.a);',
    "offices": 'nwr["name"]["office"](area.a);',
    "healthcare": 'nwr["name"]["healthcare"](area.a);',
    "food and services": f'nwr["name"]["amenity"~"^({AMENITY_VALUES})$"](area.a);',
    "fitness and leisure": f'nwr["name"]["leisure"~"^({LEISURE_VALUES})$"](area.a);',
}


def build_query(city: str, state: str = "Colorado", timeout: int = 180,
                groups: list[str] | None = None) -> str:
    """Overpass QL for named businesses inside a city's boundary.

    Cities are usually admin_level 8. Consolidated city-counties like Denver
    can be mapped at the county level (6), so both are accepted; counties
    named after a city ("Larimer County") don't collide with city names.
    """
    city_q = city.replace('"', '\\"')
    state_q = state.replace('"', '\\"')
    selectors = "\n".join("  " + GROUPS[g] for g in (groups or GROUPS))
    return f"""[out:json][timeout:{timeout}];
area["name"="{state_q}"]["boundary"="administrative"]["admin_level"="4"]->.st;
area["name"="{city_q}"]["boundary"="administrative"]["admin_level"~"^(6|8)$"](area.st)->.a;
(
{selectors}
);
out center tags;"""


def _domain(url: str) -> str:
    if "://" not in url:
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _matches(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def classify_website(website: str | None, social: str | None) -> str:
    if website:
        host = _domain(website)
        if _matches(host, SOCIAL_DOMAINS):
            return "social_only"
        if _matches(host, PLATFORM_DOMAINS):
            return "platform_only"
        return "listed"
    return "social_only" if social else "none"


def _first(tags: dict, *keys: str) -> str | None:
    for k in keys:
        v = tags.get(k)
        if v:
            # OSM allows "a;b" for multiple values; keep the first
            return v.split(";")[0].strip()
    return None


def parse_element(el: dict) -> OsmRecord | None:
    tags = el.get("tags") or {}
    name = (tags.get("name") or "").strip()
    if not name:
        return None

    category = next((f"{k}={tags[k]}" for k in TAG_KEYS if k in tags), None)
    lat = el.get("lat", (el.get("center") or {}).get("lat"))
    lon = el.get("lon", (el.get("center") or {}).get("lon"))

    number, street = tags.get("addr:housenumber"), tags.get("addr:street")
    address = " ".join(p for p in (number, street) if p) or None

    website = _first(tags, "website", "contact:website", "url")
    social = _first(tags, "contact:facebook", "facebook", "contact:instagram", "instagram")
    # A website tag that points at Facebook is really a social link
    if website and _matches(_domain(website), SOCIAL_DOMAINS):
        social = social or website

    return OsmRecord(
        source_id=f"{el['type']}/{el['id']}",
        name=name,
        address=address,
        city=tags.get("addr:city"),
        state=tags.get("addr:state"),
        zip=tags.get("addr:postcode"),
        category=category,
        lat=lat,
        lon=lon,
        phone=_first(tags, "phone", "contact:phone"),
        email=_first(tags, "email", "contact:email"),
        website=website,
        social_url=social,
        website_status=classify_website(website, social),
        is_chain=1 if ("brand" in tags or "brand:wikidata" in tags) else 0,
    )


class OverpassError(RuntimeError):
    pass


class _Retryable(Exception):
    pass


@dataclass
class FetchResult:
    records: list[OsmRecord] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)   # groups no server could answer


_sleep = time.sleep  # swapped out in tests


def _post_once(endpoint: str, query: str, timeout: int = 240) -> dict:
    body = urllib.parse.urlencode({"data": query}).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in RETRYABLE_STATUS:
            raise _Retryable(f"{endpoint}: HTTP {e.code}") from e
        raise OverpassError(f"{endpoint} rejected the query: HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise _Retryable(f"{endpoint}: {e}") from e
    # A query that runs out of time can still come back as 200 with partial
    # results and a "runtime error" remark; partial data would look complete.
    remark = data.get("remark") or ""
    if "runtime error" in remark.lower():
        raise _Retryable(f"{endpoint}: {remark[:120]}")
    return data


def _post(query: str) -> dict:
    """Try each server, a few rounds with backoff. Raises _Retryable if all fail."""
    last = None
    for round_ in range(ROUNDS):
        if BACKOFF_SECONDS[round_]:
            _sleep(BACKOFF_SECONDS[round_])
        for endpoint in ENDPOINTS:
            try:
                return _post_once(endpoint, query)
            except _Retryable as e:
                last = e
    raise _Retryable(str(last))


def fetch(city: str, state: str = "Colorado", on_progress=None) -> FetchResult:
    """Query each business group separately; a group that fails doesn't sink the rest."""
    result = FetchResult()
    seen = set()
    for i, group in enumerate(GROUPS):
        if i:
            _sleep(PAUSE_BETWEEN_GROUPS)
        try:
            data = _post(build_query(city, state, groups=[group]))
        except _Retryable as e:
            result.failed.append(group)
            if on_progress:
                on_progress(group, None, str(e))
            continue
        count = 0
        for el in data.get("elements", []):
            rec = parse_element(el)
            if rec and rec.source_id not in seen:
                seen.add(rec.source_id)
                # Businesses inside the city boundary often lack addr:city; fill it in
                if not rec.city:
                    rec.city = city
                result.records.append(rec)
                count += 1
        if on_progress:
            on_progress(group, count, None)
    return result
