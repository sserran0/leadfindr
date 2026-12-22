import pytest

from leadfinder import db, export
from leadfinder.enrich import website
from leadfinder.enrich.website import Page, check_lead, classify_page, domain_guesses
from leadfinder.sources.osm import parse_element

FILLER = " lorem ipsum" * 40   # real pages are longer than a parking stub


def page(url, text, status=200):
    return Page(url, status, text + FILLER)


# ---- domain guesses ----

def test_email_domain_comes_first_and_freemail_is_ignored():
    g = domain_guesses("Casey's Car Wash & Detail Center", "Fort Collins", "Info@CaseysCarWash.com")
    assert g[0] == "caseyscarwash.com"
    assert "caseyscarwashdetailcenter.com" in g
    assert domain_guesses("Casey's Car Wash", None, "casey@gmail.com")[0] == "caseyscarwash.com"


def test_guess_variants_and_city():
    g = domain_guesses("Joe's Pizza LLC", "Fort Collins")
    assert g[:3] == ["joespizza.com", "joespizza.net", "joespizza.co"]
    assert "joes-pizza.com" in g and "joespizzafortcollins.com" in g


def test_short_names_are_not_guessed():
    assert domain_guesses("Pizza", "Denver") == []
    assert domain_guesses("Pizza", "Denver", "hi@pizzaplace.com") == ["pizzaplace.com"]


# ---- page classification ----

def test_confirmed_when_name_on_page():
    p = page("https://joespizza.com/", "<title>Joe’s Pizza | Fort Collins</title>")
    assert classify_page(p, "Joe's Pizza LLC") == "confirmed"


def test_and_ampersand_variants_confirm():
    p = page("https://rockandroll.com/", "<h1>Rock and Roll Cafe</h1>")
    assert classify_page(p, "Rock & Roll Cafe") == "confirmed"


def test_unconfirmed_when_name_missing_or_single_word():
    assert classify_page(page("https://joespizza.net/", "Some other company"), "Joe's Pizza") == "unconfirmed"
    assert classify_page(page("https://bloom.com/", "Bloom"), "Bloom") == "unconfirmed"


def test_parked_social_platform_and_down():
    assert classify_page(page("https://parked.example/", "This domain is for sale! Buy this domain"), "Joe's Pizza") == "parked"
    assert classify_page(Page("https://x.example/", 200, "tiny"), "Joe's Pizza") == "parked"
    assert classify_page(page("https://www.facebook.com/joes", "Joe's Pizza"), "Joe's Pizza") == "social"
    assert classify_page(page("https://joes.square.site/", "Joe's Pizza"), "Joe's Pizza") == "platform"
    assert classify_page(None, "Joe's Pizza") == "down"
    assert classify_page(Page("https://a.com/", 404, ""), "Joe's Pizza") == "down"


# ---- whole-lead checks (network faked) ----

@pytest.fixture
def fake_net(monkeypatch):
    sites = {}
    monkeypatch.setattr(website, "resolves", lambda host: host in sites)
    monkeypatch.setattr(website, "fetch_site",
                        lambda h: sites.get(h.split("://")[-1].strip("/"), None))
    return sites


def test_found_on_guessed_domain(fake_net):
    fake_net["joespizza.net"] = page("https://joespizza.net/", "Welcome to Joe's Pizza")
    r = check_lead({"id": 1, "name": "Joe's Pizza", "city": "Denver", "website_status": "none"})
    assert (r.result, r.url) == ("found", "https://joespizza.net/")


def test_maybe_when_only_unconfirmed_pages(fake_net):
    fake_net["joespizza.com"] = page("https://joespizza.com/", "A pizza chain in Ohio")
    r = check_lead({"id": 1, "name": "Joe's Pizza", "city": "Denver", "website_status": "none"})
    assert r.result == "maybe" and r.url == "https://joespizza.com/"


def test_not_found_and_parked_dont_count(fake_net):
    fake_net["joespizza.com"] = page("https://joespizza.com/", "This domain may be for sale")
    r = check_lead({"id": 1, "name": "Joe's Pizza", "city": "Denver", "website_status": "none"})
    assert r.result == "not_found"


def test_listed_site_live_or_broken(fake_net):
    fake_net["ok.com"] = page("https://ok.com/", "Anything")
    lead = {"id": 1, "name": "Ok Co", "website": "https://ok.com", "website_status": "listed"}
    assert check_lead(lead).result == "live"
    lead["website"] = "https://gone.com"
    assert check_lead(lead).result == "broken"


# ---- database + exports ----

def el(id_, **tags):
    return {"type": "node", "id": id_, "tags": {"shop": "bakery", **tags}}


def test_run_updates_leads_and_exports(fake_net):
    conn = db.connect(":memory:")
    db.upsert_leads(conn, "osm", [
        parse_element(el(1, name="Joe's Pizza", phone="1")),
        parse_element(el(2, name="Maria's Tamales", phone="2")),
        parse_element(el(3, name="Dead Site Bakery", phone="3", website="https://deadsite.com")),
        parse_element(el(4, name="Sunny Nails", phone="4")),
    ])
    fake_net["joespizza.com"] = page("https://joespizza.com/", "Joe's Pizza - order online")
    fake_net["sunnynails.com"] = page("https://sunnynails.com/", "Unrelated salon in Texas")

    leads = website.select_leads(conn)
    assert len(leads) == 4
    counts = website.run(conn, leads, workers=4)
    assert counts == {"found": 1, "maybe": 1, "not_found": 1, "live": 0, "broken": 1}

    call = {r["name"]: r for r in export.rows(conn, "call-list")}
    assert set(call) == {"Maria's Tamales", "Sunny Nails"}   # Joe's has a site now
    assert call["Sunny Nails"]["possible_website"] == "https://sunnynails.com/"
    assert [r["name"] for r in export.rows(conn, "broken-sites")] == ["Dead Site Bakery"]

    # checked leads are skipped next time unless --recheck
    assert website.select_leads(conn) == []
    # --recheck retries everything still a lead, including broken sites (they can come back);
    # Joe's now has a confirmed live site and isn't checked again
    assert {l["name"] for l in website.select_leads(conn, recheck=True)} == {
        "Maria's Tamales", "Sunny Nails", "Dead Site Bakery"}


def test_refetch_keeps_found_website(fake_net):
    conn = db.connect(":memory:")
    rec = parse_element(el(1, name="Joe's Pizza", phone="1"))
    db.upsert_leads(conn, "osm", [rec])
    fake_net["joespizza.com"] = page("https://joespizza.com/", "Joe's Pizza")
    website.run(conn, website.select_leads(conn))
    db.upsert_leads(conn, "osm", [rec])   # fetch-osm again: OSM still says no website
    row = conn.execute("SELECT website, website_status FROM leads").fetchone()
    assert row["website"] == "https://joespizza.com/" and row["website_status"] == "live"


def test_cli_refuses_to_run_offline(monkeypatch, tmp_path, capsys):
    from leadfinder.__main__ import main
    monkeypatch.setenv("LEADFINDER_DB", str(tmp_path / "t.db"))
    conn = db.connect(tmp_path / "t.db")
    db.upsert_leads(conn, "osm", [parse_element(el(1, name="Ok Bakery", phone="1",
                                                     website="https://ok.com"))])
    monkeypatch.setattr(website, "online", lambda: False)
    assert main(["check-websites"]) == 1
    assert "Can't reach the internet" in capsys.readouterr().err
    assert conn.execute("SELECT website_status FROM leads").fetchone()[0] == "listed"
