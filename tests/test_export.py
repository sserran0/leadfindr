import csv
from datetime import date

from leadfinder import db, export
from leadfinder.sources.colorado_sos import SosRecord
from leadfinder.sources.osm import parse_element


def el(id_, **tags):
    return {"type": "node", "id": id_, "tags": {"shop": "bakery", **tags}}


def setup():
    conn = db.connect(":memory:")
    db.upsert_leads(conn, "osm", [
        parse_element(el(1, name="Callable", phone="970-555-0001", **{"addr:city": "Fort Collins"})),
        parse_element(el(2, name="Has Site", phone="970-555-0002", website="hassite.com")),
        parse_element(el(3, name="Emailable", email="hi@emailable.com")),
        parse_element(el(4, name="Nothing Listed")),
        parse_element(el(5, name="Chain", phone="970-555-0005", brand="C")),
        parse_element(el(6, name="Blocked", phone="970-555-0006")),
        parse_element(el(7, name="Social Only", phone="970-555-0007",
                         **{"contact:facebook": "https://facebook.com/x", "craft": "plumber"})),
    ])
    conn.execute("INSERT INTO do_not_contact (phone, reason) VALUES ('970-555-0006', 'asked')")
    return conn


def names(rows):
    return sorted(r["name"] for r in rows)


def test_presets():
    conn = setup()
    assert names(export.rows(conn, "call-list")) == ["Callable", "Social Only"]
    assert names(export.rows(conn, "email-list")) == ["Emailable"]
    assert names(export.rows(conn, "lookup")) == ["Nothing Listed"]
    assert len(export.rows(conn, "all")) == 6  # everything except do-not-contact


def test_contacted_leads_drop_off_unless_asked():
    conn = setup()
    lead_id = conn.execute("SELECT id FROM leads WHERE name = 'Callable'").fetchone()[0]
    conn.execute("UPDATE leads SET stage = 'contacted' WHERE id = ?", (lead_id,))
    conn.execute("INSERT INTO outreach_log (lead_id, channel, outcome, created_at) "
                 "VALUES (?, 'phone', 'no_answer', '2026-12-01 10:00:00')", (lead_id,))
    conn.execute("INSERT INTO outreach_log (lead_id, channel, outcome, created_at) "
                 "VALUES (?, 'phone', 'voicemail', '2026-12-03 10:00:00')", (lead_id,))
    assert names(export.rows(conn, "call-list", stages=["new", "qualified"])) == ["Social Only"]

    row = next(r for r in export.rows(conn, "call-list") if r["name"] == "Callable")
    assert row["times_contacted"] == 2
    assert row["last_outcome"] == "voicemail"
    # shown in local time, so only the date is stable across time zones
    assert row["last_contacted"].startswith("2026-12-0")


def test_registered_on_comes_from_linked_sos_record():
    conn = setup()
    db.upsert_leads(conn, "colorado_sos", [SosRecord("s1", "Callable LLC", None, "Fort Collins",
                                                     "CO", None, "DLLC", "Good Standing",
                                                     "2026-10-15", None)])
    sos_id = conn.execute("SELECT id FROM leads WHERE source='colorado_sos'").fetchone()[0]
    osm_id = conn.execute("SELECT id FROM leads WHERE name='Callable'").fetchone()[0]
    conn.execute("INSERT INTO lead_links (sos_lead_id, osm_lead_id, score, status) "
                 "VALUES (?, ?, 0.9, 'auto')", (sos_id, osm_id))
    row = next(r for r in export.rows(conn, "call-list") if r["name"] == "Callable")
    assert row["registered_on"] == "2026-10-15"


def test_city_filter_and_readable_category():
    conn = setup()
    rows = export.rows(conn, "call-list", city="fort collins")
    assert names(rows) == ["Callable"]
    assert rows[0]["category"] == "bakery"
    assert export.readable_category("shop=car_repair") == "car repair"


def test_write_csv_round_trip(tmp_path):
    conn = setup()
    path = export.write_csv(tmp_path / "out" / "x.csv", export.rows(conn, "call-list"))
    with path.open(encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == export.COLUMNS
        assert {r["name"] for r in reader} == {"Callable", "Social Only"}


def test_default_path():
    p = export.default_path("call-list", "Fort Collins", today=date(2026, 12, 7))
    assert str(p) == "data/call-list-fort-collins-2026-12-07.csv"
