import sqlite3

from leadfinder import db
from leadfinder.enrich import match
from leadfinder.sources.colorado_sos import SosRecord
from leadfinder.sources.osm import OsmRecord


def test_normalize_name():
    assert match.normalize_name("Joe's Pizza, LLC") == "joes pizza"
    assert match.normalize_name("The Rock & Roll Co.") == "rock and roll"
    assert match.normalize_name("Smith Plumbing L.L.C.") == "smith plumbing"


def test_normalize_address():
    assert match.normalize_address("123 North College Avenue Suite 4") == ("123", "n college ave")
    assert match.normalize_address("123 N. College Ave.") == ("123", "n college ave")
    assert match.normalize_address(None) == (None, None)


def test_same_business_with_suffix_differences_auto_links():
    sos = {"name": "Joe's Pizza LLC", "address": "123 N College Ave"}
    osm = {"name": "Joe's Pizzeria", "address": "123 North College Avenue"}
    assert match.match_score(sos, osm) >= match.AUTO_THRESHOLD


def test_same_name_without_address_needs_review():
    sos = {"name": "Joe's Pizza LLC", "address": None}
    osm = {"name": "Joe's Pizzeria", "address": "123 College Ave"}
    s = match.match_score(sos, osm)
    assert match.REVIEW_THRESHOLD <= s < match.AUTO_THRESHOLD


def test_same_name_home_address_goes_to_review_not_auto():
    # SOS often lists the owner's home; the shop is elsewhere
    sos = {"name": "Bloom Florals LLC", "address": "88 Quiet Ct"}
    osm = {"name": "Bloom Florals", "address": "200 Mountain Ave"}
    s = match.match_score(sos, osm)
    assert match.REVIEW_THRESHOLD <= s < match.AUTO_THRESHOLD


def test_neighbors_in_same_strip_mall_do_not_match():
    sos = {"name": "Sunrise Nails LLC", "address": "1000 S Lemay Ave"}
    osm = {"name": "Sunrise Bagels", "address": "1000 S Lemay Ave"}
    assert match.match_score(sos, osm) < match.AUTO_THRESHOLD
    sos2 = {"name": "Peak Dental LLC", "address": "1000 S Lemay Ave"}
    assert match.match_score(sos2, osm) < match.REVIEW_THRESHOLD


def test_candidate_pairs_only_compare_shared_tokens():
    sos = [{"id": 1, "name": "Joe's Pizza LLC"}, {"id": 2, "name": "Totally Different Inc"}]
    osm = [{"id": 10, "name": "Joe's Pizzeria"}, {"id": 11, "name": "Pizza Hut"}]
    pairs = {(s["id"], o["id"]) for s, o in match.candidate_pairs(sos, osm)}
    assert pairs == {(1, 10), (1, 11)}


def test_candidate_pairs_ignore_common_words():
    osm = [{"id": i, "name": f"Denver Shop {i}"} for i in range(5)]
    osm.append({"id": 99, "name": "Denver Bike Works"})
    sos = [{"id": 1, "name": "Denver Bike Works LLC"}, {"id": 2, "name": "Denver Shop"}]
    pairs = {(s["id"], o["id"]) for s, o in match.candidate_pairs(sos, osm, common_limit=3)}
    # "denver" is common, so SOS 1 only pairs through "bike"/"works"
    assert {p for p in pairs if p[0] == 1} == {(1, 99)}
    # SOS 2 has only common words, so it falls back to them instead of being skipped
    assert {p for p in pairs if p[0] == 2} == {(2, i) for i in range(5)} | {(2, 99)}


def sos_rec(id_, name, address):
    return SosRecord(id_, name, address, "Fort Collins", "CO", "80524", "DLLC",
                     "Good Standing", "2026-11-01", None)


def osm_rec(id_, name, address):
    return OsmRecord(id_, name, address, "Fort Collins", "CO", None, "shop=x", None, None,
                     "970-555-0100", None, None, None, "none", 0)


def setup_db():
    conn = db.connect(":memory:")
    db.upsert_leads(conn, "colorado_sos", [
        sos_rec("s1", "Joe's Pizza LLC", "123 N College Ave"),
        sos_rec("s2", "Bloom Florals LLC", "88 Quiet Ct"),
    ])
    db.upsert_leads(conn, "osm", [
        osm_rec("node/1", "Joe's Pizzeria", "123 North College Avenue"),
        osm_rec("node/2", "Bloom Florals", "200 Mountain Ave"),
        osm_rec("node/3", "Pizza Hut", "500 Harmony Rd"),
    ])
    return conn


def test_run_links_and_respects_your_decisions():
    conn = setup_db()
    counts = match.run(conn)
    assert counts["auto"] == 1 and counts["review"] == 1

    review = db.list_links(conn, status="review")
    assert len(review) == 1 and review[0]["osm_name"] == "Bloom Florals"
    db.set_link_status(conn, review[0]["id"], "rejected")

    match.run(conn)  # re-running must not undo your rejection
    assert db.list_links(conn, status="rejected")[0]["osm_name"] == "Bloom Florals"
    assert db.list_links(conn, status="review") == []


def test_migration_adds_new_columns_to_v01_database(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("""CREATE TABLE leads (id INTEGER PRIMARY KEY, source TEXT NOT NULL,
        source_id TEXT NOT NULL, name TEXT NOT NULL, address TEXT, city TEXT, state TEXT,
        zip TEXT, entity_type TEXT, status TEXT, formed_on TEXT, agent_org TEXT, phone TEXT,
        email TEXT, website TEXT, website_status TEXT, score REAL,
        stage TEXT NOT NULL DEFAULT 'new',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')), UNIQUE (source, source_id))""")
    old.execute("INSERT INTO leads (source, source_id, name) VALUES ('colorado_sos', '1', 'Old LLC')")
    old.commit()
    old.close()

    conn = db.connect(path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(leads)")}
    assert {"category", "lat", "lon", "is_chain", "social_url"} <= cols
    assert db.list_leads(conn)[0]["name"] == "Old LLC"
