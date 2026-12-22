import pytest

from leadfinder import db, export, outreach
from leadfinder.__main__ import main
from leadfinder.sources.osm import parse_element


def el(id_, **tags):
    return {"type": "node", "id": id_, "tags": {"shop": "bakery", **tags}}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.upsert_leads(c, "osm", [
        parse_element(el(1, name="Casey's Car Wash", phone="+1-970-226-2222",
                         email="info@caseys.com")),
        parse_element(el(2, name="Cups Coffee", phone="+1-970-482-2377")),
    ])
    return c


def lead_id(conn, name):
    return conn.execute("SELECT id FROM leads WHERE name = ?", (name,)).fetchone()[0]


def stage(conn, lid):
    return conn.execute("SELECT stage FROM leads WHERE id = ?", (lid,)).fetchone()[0]


def test_stage_moves_forward_with_outcomes(conn):
    lid = lead_id(conn, "Cups Coffee")
    assert outreach.log_attempt(conn, lid, "phone", "no_answer") == ("new", "contacted")
    assert outreach.log_attempt(conn, lid, "phone", "callback") == ("contacted", "replied")
    # a later voicemail doesn't move it backward
    assert outreach.log_attempt(conn, lid, "phone", "voicemail") == ("replied", "replied")
    assert len(outreach.history(conn, lid)) == 3


def test_not_interested_closes_lead(conn):
    lid = lead_id(conn, "Cups Coffee")
    outreach.log_attempt(conn, lid, "phone", "not_interested", notes="has a nephew doing it")
    assert stage(conn, lid) == "lost"
    assert outreach.history(conn, lid)[0]["notes"] == "has a nephew doing it"


def test_closed_stages_stay_put():
    assert outreach.next_stage("won", "no_answer") == "won"
    assert outreach.next_stage("meeting", "interested") == "meeting"
    assert outreach.next_stage("skip", "interested") == "skip"


def test_outcome_must_fit_channel(conn):
    lid = lead_id(conn, "Cups Coffee")
    with pytest.raises(outreach.OutreachError, match="Outcome for phone"):
        outreach.log_attempt(conn, lid, "phone", "bounced")
    with pytest.raises(outreach.OutreachError, match="No lead"):
        outreach.log_attempt(conn, 9999, "phone", "no_answer")


def test_do_not_contact_blocks_logging_and_exports(conn):
    lid = lead_id(conn, "Casey's Car Wash")
    outreach.add_do_not_contact(conn, lid, reason="asked not to be called")
    assert stage(conn, lid) == "skip"
    with pytest.raises(outreach.OutreachError, match="do-not-contact"):
        outreach.log_attempt(conn, lid, "email", "sent")
    assert [r["name"] for r in export.rows(conn, "all")] == ["Cups Coffee"]


def test_bare_email_on_dnc_blocks_matching_lead(conn):
    outreach.add_do_not_contact(conn, email="INFO@caseys.com")
    lead = outreach.get_lead(conn, lead_id(conn, "Casey's Car Wash"))
    assert outreach.is_do_not_contact(conn, lead)


def test_find_by_name_and_formatted_phone(conn):
    assert [r["name"] for r in outreach.find(conn, "casey")] == ["Casey's Car Wash"]
    assert [r["name"] for r in outreach.find(conn, "(970) 482-2377")] == ["Cups Coffee"]


def test_cli_log_and_show(tmp_path, monkeypatch, capsys, conn):
    monkeypatch.setenv("LEADFINDER_DB", str(tmp_path / "t.db"))
    file_conn = db.connect(tmp_path / "t.db")
    db.upsert_leads(file_conn, "osm", [parse_element(el(5, name="Fox Den", phone="1"))])
    lid = lead_id(file_conn, "Fox Den")

    assert main(["log", str(lid), "phone", "voicemail", "-n", "left msg"]) == 0
    assert "new -> contacted" in capsys.readouterr().out
    assert main(["show", str(lid)]) == 0
    out = capsys.readouterr().out
    assert "voicemail - left msg" in out and "contacted" in out
    assert main(["log", str(lid), "email", "no_answer"]) == 1
