import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from leadfinder import db  # noqa: E402
from leadfinder.api import create_app  # noqa: E402
from leadfinder.sources.colorado_sos import SosRecord  # noqa: E402
from leadfinder.sources.osm import parse_element  # noqa: E402


def el(id_, **tags):
    tags.setdefault("shop", "bakery")
    # shop=None means "no shop tag" (e.g. a cafe tagged amenity=cafe instead)
    return {"type": "node", "id": id_, "tags": {k: v for k, v in tags.items() if v is not None}}


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    db.upsert_leads(conn, "osm", [
        parse_element(el(1, name="Cups Coffee", phone="+1-970-482-2377", amenity="cafe",
                         shop=None, **{"addr:city": "Fort Collins"})),
        parse_element(el(2, name="Casey's Car Wash", phone="+1-970-226-2222",
                         email="info@caseys.com", **{"addr:city": "Fort Collins"})),
        parse_element(el(3, name="Has Site Bakery", website="hassite.com",
                         **{"addr:city": "Denver"})),
        parse_element(el(4, name="Big Chain", brand="Big", **{"addr:city": "Denver"})),
        parse_element(el(5, name="Blocked Bakery", phone="+1-303-555-0101",
                         **{"addr:city": "Denver"})),
    ])
    db.upsert_leads(conn, "colorado_sos", [SosRecord(
        "s1", "Cups Coffee LLC", None, "Fort Collins", "CO", None, "DLLC",
        "Good Standing", "2026-10-01", None)])
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM leads")}
    conn.execute("INSERT INTO lead_links (sos_lead_id, osm_lead_id, score, status) "
                 "VALUES (?, ?, 0.9, 'auto')", (ids["Cups Coffee LLC"], ids["Cups Coffee"]))
    conn.execute("INSERT INTO do_not_contact (phone, reason) VALUES ('+1-303-555-0101', 'asked')")
    conn.commit()
    conn.close()
    c = TestClient(create_app(db_path=path, static_dir=tmp_path / "no-ui"))
    c.ids = ids
    return c


def names(resp):
    return sorted(i["name"] for i in resp.json()["items"])


def test_meta(client):
    m = client.get("/api/meta").json()
    assert "contacted" in m["stages"]
    assert "voicemail" in m["outcomes"]["phone"]
    assert {c["city"] for c in m["cities"]} >= {"Fort Collins", "Denver"}
    assert any(c["label"] == "cafe" for c in m["categories"])


def test_list_defaults_hide_chains_and_dnc(client):
    r = client.get("/api/leads")
    assert r.status_code == 200
    assert names(r) == ["Casey's Car Wash", "Cups Coffee", "Cups Coffee LLC", "Has Site Bakery"]
    assert r.json()["total"] == 4
    assert "Big Chain" in names(client.get("/api/leads?include_chains=true"))
    blocked = client.get("/api/leads?include_dnc=true").json()["items"]
    assert next(i for i in blocked if i["name"] == "Blocked Bakery")["dnc"] is True


def test_filters(client):
    assert names(client.get("/api/leads?city=fort collins&source=osm")) == [
        "Casey's Car Wash", "Cups Coffee"]
    assert names(client.get("/api/leads?website=no_site&has_phone=true")) == [
        "Casey's Car Wash", "Cups Coffee"]
    assert names(client.get("/api/leads?has_email=true")) == ["Casey's Car Wash"]
    assert names(client.get("/api/leads?category=amenity=cafe")) == ["Cups Coffee"]


def test_search_by_name_and_formatted_phone(client):
    assert names(client.get("/api/leads?q=casey")) == ["Casey's Car Wash"]
    assert names(client.get("/api/leads?q=(970) 482-2377")) == ["Cups Coffee"]


def test_sort_and_paging(client):
    r = client.get("/api/leads?sort=name&order=desc&limit=2&offset=0").json()
    assert [i["name"] for i in r["items"]] == ["Has Site Bakery", "Cups Coffee LLC"]
    r2 = client.get("/api/leads?sort=name&order=desc&limit=2&offset=2").json()
    assert [i["name"] for i in r2["items"]] == ["Cups Coffee", "Casey's Car Wash"]
    assert r["total"] == r2["total"] == 4


def test_bad_inputs_are_400_not_500(client):
    assert client.get("/api/leads?sort=id;DROP TABLE leads").status_code == 400
    assert client.get("/api/leads?stage=nope").status_code == 400
    assert client.get("/api/leads?website=nope").status_code == 400
    assert client.get("/api/leads?limit=1000").status_code == 422


def test_detail_includes_history_and_links(client):
    lid = client.ids["Cups Coffee"]
    d = client.get(f"/api/leads/{lid}").json()
    assert d["name"] == "Cups Coffee" and d["history"] == []
    assert d["links"][0]["name"] == "Cups Coffee LLC"
    assert d["links"][0]["formed_on"] == "2026-10-01"
    assert client.get("/api/leads/99999").status_code == 404


def test_log_moves_stage_and_returns_detail(client):
    lid = client.ids["Cups Coffee"]
    r = client.post(f"/api/leads/{lid}/log",
                    json={"channel": "phone", "outcome": "voicemail", "notes": "ask for Maria"})
    assert r.status_code == 200
    d = r.json()
    assert d["stage"] == "contacted" and d["times_contacted"] == 1
    assert d["history"][0]["notes"] == "ask for Maria"


def test_log_rejects_bad_outcome_and_dnc(client):
    lid = client.ids["Cups Coffee"]
    r = client.post(f"/api/leads/{lid}/log", json={"channel": "phone", "outcome": "bounced"})
    assert r.status_code == 400 and "Outcome for phone" in r.json()["detail"]
    blocked = client.ids["Blocked Bakery"]
    r = client.post(f"/api/leads/{blocked}/log", json={"channel": "phone", "outcome": "no_answer"})
    assert r.status_code == 400 and "do-not-contact" in r.json()["detail"]
    assert client.post("/api/leads/99999/log",
                       json={"channel": "phone", "outcome": "no_answer"}).status_code == 404


def test_stage_and_dnc_endpoints(client):
    lid = client.ids["Casey's Car Wash"]
    assert client.patch(f"/api/leads/{lid}", json={"stage": "meeting"}).json()["stage"] == "meeting"
    assert client.patch(f"/api/leads/{lid}", json={"stage": "bogus"}).status_code == 422
    d = client.post(f"/api/leads/{lid}/dnc", json={"reason": "asked"}).json()
    assert d["dnc"] is True and d["stage"] == "skip"


def test_pipeline_groups_by_stage(client):
    a, b = client.ids["Cups Coffee"], client.ids["Casey's Car Wash"]
    client.post(f"/api/leads/{a}/log", json={"channel": "phone", "outcome": "no_answer"})
    client.patch(f"/api/leads/{b}", json={"stage": "won"})
    p = client.get("/api/pipeline").json()
    cols = {c["stage"]: c for c in p["columns"]}
    assert [i["name"] for i in cols["contacted"]["items"]] == ["Cups Coffee"]
    assert cols["won"]["count"] == 1
    assert p["new_count"] >= 2
    assert client.get("/api/pipeline?city=Denver").json()["columns"][1]["count"] == 0


def test_serves_built_ui_when_present(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<div id=root></div>")
    c = TestClient(create_app(db_path=tmp_path / "t.db", static_dir=dist))
    assert "root" in c.get("/").text
    assert "root" in c.get("/pipeline").text          # client-side routes fall back to index.html
    assert c.get("/api/nope").status_code == 404      # unknown API routes don't
