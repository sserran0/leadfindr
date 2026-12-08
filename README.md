# lead-finder

A tool for finding local Colorado businesses that don't have a website and tracking email and phone outreach to them. It only uses free, open data sources.

## Status

Early. Right now it pulls recent business registrations from the Colorado Secretary of State registry into a local SQLite database and lists them.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env              # optional settings
```

## Usage

```bash
# Businesses registered in Fort Collins in the last 90 days
python -m leadfinder fetch-sos --city "Fort Collins" --days 90

# See what's in the database
python -m leadfinder list --limit 25
python -m leadfinder list --csv > data/leads.csv
```

Running `fetch-sos` again is safe. Registry fields get refreshed, while your pipeline stage and any enriched contact info stay the same.

## Data sources

| Source | Cost | Gives us | Status |
|---|---|---|---|
| Colorado SOS business entities ([4ykn-tg5h](https://data.colorado.gov/Business/Business-Entities-in-Colorado/4ykn-tg5h)) | Free, public domain | Name, address, type, formation date | Done |
| OpenStreetMap (Overpass API) | Free | Phone, website, email tags (patchy) | Planned |
| Google Places API | Free tier, needs a billing account | Website, phone, reviews | Optional, later |

Note: many SOS entries are home-based LLCs or holding companies, so the principal address is often a residence. Filtering those out is part of the enrichment work.

## Roadmap

- [x] Colorado SOS fetch → SQLite
- [ ] OpenStreetMap source + fuzzy matching against SOS records (name + address)
- [ ] Website check: guess likely domains, classify as none / social-only / platform-only / live / broken
- [ ] Lead scoring
- [ ] Outreach: email drafts, call scripts, outreach log, follow-up reminders
- [ ] Do-not-contact list checked before any lead is shown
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
