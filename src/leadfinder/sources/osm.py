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
import urllib.parse
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlparse

ENDPOINT = "https://overpass-api.de/api/interpreter"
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


def build_query(city: str, state: str = "Colorado", timeout: int = 180) -> str:
    """Overpass QL for named businesses inside a city's boundary.

    Cities are usually admin_level 8. Consolidated city-counties like Denver
    can be mapped at the county level (6), so both are accepted; counties
    named after a city ("Larimer County") don't collide with city names.
    """
    city_q = city.replace('"', '\\"')
    state_q = state.replace('"', '\\"')
    return f"""[out:json][timeout:{timeout}];
area["name"="{state_q}"]["boundary"="administrative"]["admin_level"="4"]->.st;
area["name"="{city_q}"]["boundary"="administrative"]["admin_level"~"^(6|8)$"](area.st)->.a;
(
  nwr["name"]["shop"](area.a);
  nwr["name"]["craft"](area.a);
  nwr["name"]["office"](area.a);
  nwr["name"]["healthcare"](area.a);
  nwr["name"]["amenity"~"^({AMENITY_VALUES})$"](area.a);
  nwr["name"]["leisure"~"^({LEISURE_VALUES})$"](area.a);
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


def _post(query: str, timeout: int = 240) -> dict:
    body = urllib.parse.urlencode({"data": query}).encode("utf-8")
    req = urllib.request.Request(ENDPOINT, data=body, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch(city: str, state: str = "Colorado") -> list[OsmRecord]:
    data = _post(build_query(city, state))
    records = []
    seen = set()
    for el in data.get("elements", []):
        rec = parse_element(el)
        if rec and rec.source_id not in seen:
            seen.add(rec.source_id)
            # Businesses inside the city boundary often lack addr:city; fill it in
            if not rec.city:
                rec.city = city
            records.append(rec)
    return records
