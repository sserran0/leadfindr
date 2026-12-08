from leadfinder import db
from leadfinder.sources import osm


def el(tags, type_="node", id_=1, **extra):
    return {"type": type_, "id": id_, "tags": tags, "lat": 40.58, "lon": -105.08, **extra}


def test_parse_basic_node():
    r = osm.parse_element(el({
        "name": "Example Bakery", "shop": "bakery",
        "addr:housenumber": "123", "addr:street": "College Avenue",
        "addr:city": "Fort Collins", "addr:postcode": "80524",
        "phone": "+1 970-555-0100",
    }))
    assert r.source_id == "node/1"
    assert r.category == "shop=bakery"
    assert r.address == "123 College Avenue"
    assert r.phone == "+1 970-555-0100"
    assert r.website_status == "none"
    assert r.is_chain == 0


def test_way_uses_center_coordinates():
    r = osm.parse_element({"type": "way", "id": 9, "tags": {"name": "X", "craft": "plumber"},
                           "center": {"lat": 40.5, "lon": -105.0}})
    assert (r.lat, r.lon) == (40.5, -105.0)
    assert r.source_id == "way/9"


def test_contact_prefixed_tags_and_multi_values():
    r = osm.parse_element(el({"name": "Y", "shop": "florist",
                              "contact:phone": "+1 970-555-0101;+1 970-555-0102",
                              "contact:email": "hi@example.com"}))
    assert r.phone == "+1 970-555-0101"
    assert r.email == "hi@example.com"


def test_website_classification():
    assert osm.classify_website(None, None) == "none"
    assert osm.classify_website(None, "https://facebook.com/x") == "social_only"
    assert osm.classify_website("https://www.facebook.com/x", None) == "social_only"
    assert osm.classify_website("https://m.facebook.com/x", None) == "social_only"
    assert osm.classify_website("https://shop.square.site", None) == "platform_only"
    assert osm.classify_website("joesbakery.com", None) == "listed"
    # a domain that merely contains a social name isn't social
    assert osm.classify_website("https://notfacebook.com.example.org", None) == "listed"


def test_website_tag_pointing_at_facebook_becomes_social():
    r = osm.parse_element(el({"name": "Z", "shop": "hairdresser",
                              "website": "https://www.facebook.com/zsalon"}))
    assert r.website_status == "social_only"
    assert r.social_url == "https://www.facebook.com/zsalon"


def test_chain_detection_and_unnamed_skipped():
    assert osm.parse_element(el({"name": "Big Chain", "shop": "supermarket", "brand": "Big"})).is_chain == 1
    assert osm.parse_element(el({"shop": "bakery"})) is None


def test_query_targets_city_inside_state():
    q = osm.build_query("Fort Collins")
    assert '["name"="Fort Collins"]' in q and '["admin_level"~"^(6|8)$"]' in q
    assert '["name"="Colorado"]' in q and "(area.st)" in q
    assert "out center tags;" in q


def test_fetch_dedupes_and_fills_city(monkeypatch):
    data = {"elements": [
        el({"name": "A", "shop": "bakery"}, id_=1),
        el({"name": "A", "shop": "bakery"}, id_=1),
        el({"name": "B", "shop": "books", "addr:city": "Timnath"}, id_=2),
    ]}
    monkeypatch.setattr(osm, "_post", lambda q, timeout=240: data)
    recs = osm.fetch("Fort Collins")
    assert [r.name for r in recs] == ["A", "B"]
    assert recs[0].city == "Fort Collins" and recs[1].city == "Timnath"


def test_upsert_keeps_contact_info_you_added():
    conn = db.connect(":memory:")
    rec = osm.parse_element(el({"name": "A", "shop": "bakery"}))
    db.upsert_leads(conn, "osm", [rec])
    conn.execute("UPDATE leads SET phone = '970-555-0199', website_status = 'live'")

    rec2 = osm.parse_element(el({"name": "A", "shop": "bakery", "phone": "970-555-0000"}))
    assert db.upsert_leads(conn, "osm", [rec2]) == (0, 1)
    row = conn.execute("SELECT phone, website_status FROM leads").fetchone()
    assert row["phone"] == "970-555-0199"
    assert row["website_status"] == "live"


def test_list_filters():
    conn = db.connect(":memory:")
    recs = [
        osm.parse_element(el({"name": "No Site", "shop": "bakery", "phone": "1"}, id_=1)),
        osm.parse_element(el({"name": "Has Site", "shop": "bakery", "phone": "2",
                              "website": "hassite.com"}, id_=2)),
        osm.parse_element(el({"name": "No Phone", "shop": "bakery"}, id_=3)),
        osm.parse_element(el({"name": "Chain", "shop": "bakery", "phone": "3", "brand": "C"}, id_=4)),
    ]
    db.upsert_leads(conn, "osm", recs)
    names = [r["name"] for r in db.list_leads(conn, has_phone=True, no_website=True)]
    assert names == ["No Site"]
    assert len(db.list_leads(conn, include_chains=True)) == 4
