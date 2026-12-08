from datetime import date

from leadfinder import db
from leadfinder.sources import colorado_sos

# Shape matches a real record from the dataset (values are made up).
RAW = {
    "entityid": "20260000001",
    "entityname": "  Example Bakery LLC ",
    "principaladdress1": "123 Main St",
    "principalcity": "Fort Collins",
    "principalstate": "CO",
    "principalzipcode": "80521",
    "entitystatus": "Good Standing",
    "entitytype": "DLLC",
    "agentorganizationname": "Some Registered Agent LLC",
    "entityformdate": "2026-12-01T00:00:00.000",
}


def test_parse_record():
    r = colorado_sos.parse_record(RAW)
    assert r.source_id == "20260000001"
    assert r.name == "Example Bakery LLC"
    assert r.formed_on == "2026-12-01"
    assert r.agent_org == "Some Registered Agent LLC"


def test_parse_record_missing_optional_fields():
    r = colorado_sos.parse_record({"entityid": "1", "entityname": "Bare LLC"})
    assert r.address is None and r.formed_on is None


def test_build_where_escapes_quotes():
    where = colorado_sos.build_where("Fort O'Collins", date(2026, 1, 1))
    assert "FORT O''COLLINS" in where
    assert "entityformdate >= '2026-01-01T00:00:00.000'" in where
    assert "Good Standing" in where


def test_fetch_paginates(monkeypatch):
    pages = [[RAW] * colorado_sos.PAGE_SIZE, [dict(RAW, entityid="x")]]
    calls = []

    def fake_get(params, token, timeout=30):
        calls.append(params["$offset"])
        return pages.pop(0) if pages else []

    monkeypatch.setattr(colorado_sos, "_get", fake_get)
    records = colorado_sos.fetch("Fort Collins", max_records=5000)
    assert len(records) == colorado_sos.PAGE_SIZE + 1
    assert calls == [0, colorado_sos.PAGE_SIZE]


def test_upsert_keeps_pipeline_fields():
    conn = db.connect(":memory:")
    rec = colorado_sos.parse_record(RAW)
    assert db.upsert_leads(conn, "colorado_sos", [rec]) == (1, 0)

    conn.execute("UPDATE leads SET stage = 'contacted', phone = '970-555-0100'")
    assert db.upsert_leads(conn, "colorado_sos", [rec]) == (0, 1)

    row = db.list_leads(conn)[0]
    assert row["stage"] == "contacted"
    assert row["phone"] == "970-555-0100"
