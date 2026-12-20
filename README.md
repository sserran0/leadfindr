# lead-finder

A tool for finding local Colorado businesses that don't have a website and tracking email and phone outreach to them. It only uses free, open data sources.

## Status

Early. It pulls recent business registrations from the Colorado Secretary of State registry and storefront businesses from OpenStreetMap into a local SQLite database, links records that are the same business, and lists leads with a phone number and no known website.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"          # includes the web UI packages
cp .env.example .env              # optional settings
```

## Usage

```bash
# Businesses registered in Fort Collins in the last 90 days
python -m leadfinder fetch-sos --city "Fort Collins" --days 90

# Storefront businesses from OpenStreetMap
python -m leadfinder fetch-osm --city "Fort Collins"

# Link registrations to storefronts, then review the uncertain ones
python -m leadfinder match
python -m leadfinder links --status review
python -m leadfinder link 12 confirm      # or: link 12 reject

# The call list in the terminal: has a phone, no website (or social media only), no chains
python -m leadfinder list --has-phone --no-website

# Outreach spreadsheets, written to data/<preset>-<date>.csv
python -m leadfinder export                # call-list: phone, no website
python -m leadfinder export email-list     # email listed, no website
python -m leadfinder export lookup         # no website, no contact info: find a number by hand
python -m leadfinder export all --all-stages
```

Every command takes `--city`, so you can work one area at a time (e.g. `fetch-osm --city Denver`, `export --city Denver`).

### Checking for existing websites

OpenStreetMap often just doesn't list a business's website. Before calling, check:

```bash
python -m leadfinder check-websites --city Denver --callable   # leads with a phone/email first
python -m leadfinder check-websites --city Denver              # everything else (slower)
python -m leadfinder export broken-sites                       # listed sites that are down or parked
```

For each lead with no website listed, it tries the domain from a business email (`info@joesbakery.com`) and then guesses from the name (`joesbakery.com`, `joes-bakery.com`, `joesbakerydenver.com`, ...). Guesses that don't exist are skipped. Live pages are loaded and checked for the business name:

| Result | Meaning | What happens |
|---|---|---|
| found | live page with the business name on it | marked as having a website, dropped from call/email lists |
| maybe | live page, name not confirmed | stays a lead; URL in the `possible_website` export column, check by hand |
| not_found | nothing live at any guess | stays a lead |
| live / broken | a listed website loads, or is down/parked | broken ones show up in `export broken-sites` |

Parked or for-sale domains never count as a website. Checked leads are skipped for 30 days (`--recheck` to redo). It refuses to run while offline, so a dropped connection can't mark every site as broken. Stopping with Ctrl+C keeps finished checks.

### Logging outreach

```bash
python -m leadfinder find "casey"                      # look up a lead's id by name, phone or email
python -m leadfinder log 881 phone voicemail -n "left msg, ask for Dave"
python -m leadfinder log 881 phone callback -n "call back Thu after 2pm"
python -m leadfinder log 33 email sent
python -m leadfinder show 881                          # details + full history
python -m leadfinder stage 881 meeting                 # move a stage by hand
python -m leadfinder dnc 881 --reason "asked not to be contacted"
```

| Channel | Outcomes |
|---|---|
| phone | no_answer, voicemail, callback, interested, not_interested, wrong_number |
| email | sent, replied, interested, not_interested, bounced |
| in_person | visited, callback, interested, not_interested |

Logging moves the stage forward on its own: any attempt → `contacted`; callback, replied or interested → `replied`; not_interested → `lost`. Stages never move backward automatically, and you can't log outreach to anyone on the do-not-contact list.

Exports only include leads in the `new` or `qualified` stage, so businesses you've already contacted drop off (`--all-stages` brings them back). Anyone on the do-not-contact list is always left out. The `notes` column is for your own use in the spreadsheet. It isn't read back into the database.

Running fetches again is safe. Source fields get refreshed, while your pipeline stage, contact info you added, and link decisions stay the same.

### How matching works

Each SOS–OSM pair that shares a word in its name gets a score from name similarity and address agreement. At 0.85 or above with a strong name match, the pair links automatically. Between 0.70 and 0.85 it waits for your review. SOS addresses are often the owner's home, so a different address sends a pair to review instead of ruling it out, and neighbors with the same address can't auto-link on the address alone.

## Web UI (in progress)

```bash
pip install -e ".[ui]"
python -m leadfinder serve        # http://127.0.0.1:8000  (API docs at /docs)
```

The UI is being built in small PRs: API first, then the leads table, lead detail, and pipeline board. See [docs/ui-walkthrough.md](docs/ui-walkthrough.md) for how it works and why.

## Data sources

| Source | Cost | Gives us | Status |
|---|---|---|---|
| Colorado SOS business entities ([4ykn-tg5h](https://data.colorado.gov/Business/Business-Entities-in-Colorado/4ykn-tg5h)) | Free, public domain | Name, address, type, formation date | Done |
| OpenStreetMap (Overpass API) | Free | Storefronts, phone, website, email tags (patchy) | Done |
| Google Places API | Free tier, needs a billing account | Website, phone, reviews | Optional, later |

Note: many SOS entries are home-based LLCs or holding companies, so the principal address is often a residence. Filtering those out is part of the enrichment work.

## Roadmap

- [x] Colorado SOS fetch → SQLite
- [x] OpenStreetMap source + fuzzy matching against SOS records (name + address)
- [x] Website check: email domain + name-based guesses, live/broken check for listed sites
- [ ] Lead scoring
- [x] CSV exports for outreach
- [x] Outreach log, stages, do-not-contact list
- [ ] Email drafts, call scripts, follow-up reminders
- [ ] Demo-site generator (one-page mockup per lead)

## Data and privacy

Lead data (`data/`, `*.db`, `*.csv`) and `.env` are gitignored. Only code goes in this repo, never business contact details.

## Outreach rules followed

- Cold email follows CAN-SPAM: honest subject line, a physical mailing address, a working opt-out, and opt-outs honored within 10 business days.
- Calls are made by hand to business lines. No autodialers or mass texting.

## Tests

```bash
pytest
```
