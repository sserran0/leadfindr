# leadfindr

Finds Colorado businesses with no website and tracks phone/email outreach to them.
Python package `leadfinder` (src layout), SQLite store, argparse CLI, FastAPI API for a
React UI in progress. Usage and data-source details are in `README.md`; UI design notes
are in `docs/ui-walkthrough.md`.

## Commands
- Setup: `python -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"`
- Tests: `python -m pytest -rs` (single file: `python -m pytest tests/test_match.py`)
- CLI: `python -m leadfinder <command> --help`
- API + UI: `python -m leadfinder serve` → http://127.0.0.1:8000 (docs at `/docs`)
- CI runs pytest on Python 3.10 and 3.12; code must work on 3.10

## Layout
- `src/leadfinder/__main__.py`: CLI, one `cmd_*` function per subcommand
- `src/leadfinder/db.py`: schema (`SCHEMA`) and column migrations (`MIGRATIONS`)
- `src/leadfinder/outreach.py`: logging, stages, do-not-contact rules
- `src/leadfinder/export.py`: CSV presets
- `src/leadfinder/api.py`: FastAPI app (`create_app`)
- `src/leadfinder/sources/`: data-source clients (Colorado SOS, OpenStreetMap)
- `src/leadfinder/enrich/`: SOS–OSM matching, website checks
- `web/`: React frontend (planned); `api.py` serves `web/dist` when it exists

## Hard rules
- Free data sources only. No paid APIs, nothing that needs a billing account
  (Google Places stays optional and off by default).
- Core package has zero runtime dependencies: use the stdlib (`urllib`, `sqlite3`,
  `config.load_dotenv`). FastAPI/uvicorn are only in the `ui`/`dev` extras.
  Ask before adding any dependency.
- Never commit or print lead data: `data/`, `*.db`, `*.csv` and `.env` are gitignored.
  Don't read `data/` contents into chat unless I ask; tests use `tmp_path` databases.
- Secrets come from `.env` via `config.get()`; never hardcode keys.
- Be polite to shared services: keep the OSM `USER_AGENT`, backoff and pauses;
  don't raise concurrency or remove rate limiting without asking.

## Conventions
- `from __future__ import annotations` at the top of modules; type hints on functions
- Keep code minimal and readable; match the style of the surrounding module
- Business rules live in one place (`outreach.py`, `db.py`). The CLI and API are thin
  layers that call them; never duplicate logic in `api.py`.
- Schema changes: add the column to `SCHEMA` *and* `MIGRATIONS` so old databases upgrade
- API errors are 4xx with a readable `detail`, never a 500; sort/filter values go
  through whitelists, never string-built SQL
- Tests never hit the network: monkeypatch the `_get`/`_post_once`/`_sleep` helpers

## Outreach rules (don't break these in code)
- Stages only move forward automatically; nobody on do-not-contact can be logged or exported
- Email features must support CAN-SPAM: honest subject, physical address, working opt-out
- No autodialers, mass texting or automated sending without asking first

## Workflow
- Small PRs on a `feat/...` branch, one feature or fix each; keep `main` green
- Propose a plan before editing more than 3 files
- Add or update tests with every behavior change; run pytest before calling it done
- Update `README.md` / `docs/ui-walkthrough.md` when commands or UI PRs change
- After each change, give a short recap of what changed and why, and flag anything
  that isn't industry standard. I'm using this project to learn, so explain trade-offs.
