"""Command line entry point: python -m leadfinder <command>"""

from __future__ import annotations

import argparse
import csv
import sys

from . import config, db
from .sources import colorado_sos


def cmd_fetch_sos(args) -> int:
    token = config.get("SOCRATA_APP_TOKEN")
    print(f"Fetching {args.city} businesses formed in the last {args.days} days...")
    records = colorado_sos.fetch(
        args.city,
        days=args.days,
        app_token=token,
        max_records=args.max,
        good_standing_only=not args.include_inactive,
    )
    conn = db.connect(config.db_path())
    new, updated = db.upsert_leads(conn, colorado_sos.SOURCE_NAME, records)
    print(f"Done: {len(records)} records ({new} new, {updated} updated) -> {config.db_path()}")
    return 0


def cmd_list(args) -> int:
    conn = db.connect(config.db_path())
    rows = db.list_leads(conn, city=args.city, stage=args.stage, limit=args.limit)
    cols = ["id", "name", "address", "city", "entity_type", "formed_on", "stage"]
    if args.csv:
        writer = csv.writer(sys.stdout)
        writer.writerow(cols)
        for r in rows:
            writer.writerow([r[c] for c in cols])
        return 0
    if not rows:
        print("No leads yet. Try: python -m leadfinder fetch-sos --city 'Fort Collins'")
        return 0
    for r in rows:
        print(f"{r['id']:>5}  {r['formed_on'] or '':10}  {r['stage']:9}  "
              f"{r['name'][:40]:40}  {r['address'] or ''}")
    print(f"\n{len(rows)} shown")
    return 0


def main(argv: list[str] | None = None) -> int:
    config.load_dotenv()
    parser = argparse.ArgumentParser(prog="leadfinder", description="Find local businesses to pitch websites to.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch-sos", help="Pull recent registrations from the Colorado SOS registry")
    p.add_argument("--city", default="Fort Collins")
    p.add_argument("--days", type=int, default=90, help="Formed within this many days (default 90)")
    p.add_argument("--max", type=int, default=5000, help="Max records to fetch")
    p.add_argument("--include-inactive", action="store_true", help="Include entities not in good standing")
    p.set_defaults(func=cmd_fetch_sos)

    p = sub.add_parser("list", help="Show leads in the local database")
    p.add_argument("--city")
    p.add_argument("--stage")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--csv", action="store_true", help="Print as CSV")
    p.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
