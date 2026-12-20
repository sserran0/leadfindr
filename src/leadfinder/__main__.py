"""Command line entry point: python -m leadfinder <command>"""

from __future__ import annotations

import argparse
import csv
import sys

from . import config, db, export, outreach
from .enrich import match, website
from .sources import colorado_sos, osm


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


def cmd_fetch_osm(args) -> int:
    print(f"Querying OpenStreetMap for businesses in {args.city}, {args.state}...")

    def progress(group, count, error):
        if error:
            print(f"  {group:20} failed: servers busy ({error})")
        else:
            print(f"  {group:20} {count}")

    try:
        result = osm.fetch(args.city, args.state, on_progress=progress)
    except osm.OverpassError as e:
        print(f"OpenStreetMap error: {e}", file=sys.stderr)
        return 1
    if result.failed and not result.records:
        print("\nAll OpenStreetMap servers are busy right now. Nothing was changed. "
              "Try again in a few minutes.", file=sys.stderr)
        return 1

    records = result.records
    conn = db.connect(config.db_path())
    new, updated = db.upsert_leads(conn, osm.SOURCE_NAME, records)
    by_status: dict[str, int] = {}
    for r in records:
        if not r.is_chain:
            by_status[r.website_status] = by_status.get(r.website_status, 0) + 1
    chains = sum(r.is_chain for r in records)
    print(f"Done: {len(records)} businesses ({new} new, {updated} updated), {chains} chains")
    for status in ("none", "social_only", "platform_only", "listed"):
        print(f"  {status:14} {by_status.get(status, 0)}")
    if result.failed:
        print(f"\nMissing: {', '.join(result.failed)}. Run the same command again later "
              "to fill them in (re-running is safe).")
    if not records:
        print("No results. Check the city name matches OpenStreetMap's boundary name.")
    return 0


def cmd_match(args) -> int:
    conn = db.connect(config.db_path())
    counts = match.run(conn, city=args.city, auto=args.auto, review=args.review)
    print(f"Compared {counts['compared']} candidate pairs: "
          f"{counts['auto']} auto-linked, {counts['review']} need review")
    if counts["review"]:
        print("Review them with: python -m leadfinder links --status review")
    return 0


def cmd_links(args) -> int:
    conn = db.connect(config.db_path())
    rows = db.list_links(conn, status=args.status, limit=args.limit)
    if not rows:
        print("No links. Run fetch-sos, fetch-osm, then match.")
        return 0
    for r in rows:
        print(f"[{r['id']}] {r['score']:.2f} {r['status']}")
        print(f"    SOS: {r['sos_name']}  |  {r['sos_address'] or '-'}  |  formed {r['formed_on'] or '-'}")
        print(f"    OSM: {r['osm_name']}  |  {r['osm_address'] or '-'}  |  {r['phone'] or 'no phone'}"
              f"  |  website: {r['website_status']}")
    return 0


def cmd_link(args) -> int:
    conn = db.connect(config.db_path())
    status = {"confirm": "confirmed", "reject": "rejected"}[args.action]
    if db.set_link_status(conn, args.link_id, status):
        print(f"Link {args.link_id} {status}.")
        return 0
    print(f"No link with id {args.link_id}.", file=sys.stderr)
    return 1


def cmd_check_websites(args) -> int:
    conn = db.connect(config.db_path())
    leads = website.select_leads(conn, city=args.city, callable_only=args.callable,
                                 recheck=args.recheck, limit=args.limit)
    if not leads:
        print("Nothing to check. Leads checked in the last 30 days are skipped (--recheck to redo).")
        return 0
    if not website.online():
        print("Can't reach the internet right now, so nothing was checked "
              "(otherwise every site would look broken).", file=sys.stderr)
        return 1
    print(f"Checking {len(leads)} leads ({args.workers} at a time). "
          "Safe to stop with Ctrl+C; finished checks are saved.")

    def progress(done, total, c):
        if done % 25 == 0 or done == total:
            print(f"  {done}/{total}  found {c['found']}  maybe {c['maybe']}  "
                  f"none {c['not_found']}  |  listed: live {c['live']}  broken {c['broken']}")

    try:
        c = website.run(conn, leads, workers=args.workers, on_progress=progress)
    except KeyboardInterrupt:
        print("\nStopped. Checks finished so far are saved; run again to continue.")
        return 130
    print(f"\nDone. {c['found']} already have a website (dropped from your call/email lists).")
    if c["maybe"]:
        print(f"{c['maybe']} might have one; see the possible_website column in your export.")
    if c["broken"]:
        print(f"{c['broken']} listed websites are down or parked: "
              "python -m leadfinder export broken-sites")
    return 0


def cmd_export(args) -> int:
    conn = db.connect(config.db_path())
    stages = None if args.all_stages else ["new", "qualified"]
    data = export.rows(conn, args.preset, city=args.city, stages=stages)
    path = export.write_csv(args.out or export.default_path(args.preset, args.city), data)
    print(f"Wrote {len(data)} leads to {path}")
    if not data:
        print("Nothing matched. Have you run fetch-osm?")
    return 0


def _fail(err: Exception) -> int:
    print(err, file=sys.stderr)
    return 1


def cmd_log(args) -> int:
    conn = db.connect(config.db_path())
    try:
        old, new = outreach.log_attempt(conn, args.lead_id, args.channel, args.outcome, args.notes)
    except outreach.OutreachError as e:
        return _fail(e)
    name = outreach.get_lead(conn, args.lead_id)["name"]
    change = f"{old} -> {new}" if old != new else f"stays {new}"
    print(f"Logged {args.channel} {args.outcome} for {name} (stage {change}).")
    return 0


def cmd_stage(args) -> int:
    conn = db.connect(config.db_path())
    try:
        old, new = outreach.set_stage(conn, args.lead_id, args.stage)
    except outreach.OutreachError as e:
        return _fail(e)
    print(f"{outreach.get_lead(conn, args.lead_id)['name']}: {old} -> {new}")
    return 0


def cmd_dnc(args) -> int:
    conn = db.connect(config.db_path())
    try:
        label = outreach.add_do_not_contact(conn, args.lead_id, args.phone, args.email, args.reason)
    except outreach.OutreachError as e:
        return _fail(e)
    print(f"Added {label} to do-not-contact. They won't appear in exports again.")
    return 0


def cmd_find(args) -> int:
    conn = db.connect(config.db_path())
    rows = outreach.find(conn, args.text)
    if not rows:
        print("No matches.")
        return 0
    for r in rows:
        print(f"{r['id']:>6}  {r['stage']:9}  {r['name'][:38]:38}  {(r['phone'] or '-'):16}  "
              f"{r['city'] or ''}")
    return 0


def cmd_show(args) -> int:
    conn = db.connect(config.db_path())
    try:
        lead = outreach.get_lead(conn, args.lead_id)
    except outreach.OutreachError as e:
        return _fail(e)
    print(f"{lead['name']}  (id {lead['id']}, {lead['source']})")
    for label, key in [("Category", "category"), ("Address", "address"), ("City", "city"),
                       ("Phone", "phone"), ("Email", "email"), ("Website", "website"),
                       ("Social", "social_url"), ("Website status", "website_status"),
                       ("Registered", "formed_on"), ("Stage", "stage")]:
        if lead[key]:
            print(f"  {label + ':':16}{lead[key]}")
    if outreach.is_do_not_contact(conn, lead):
        print("  ** On the do-not-contact list **")
    log = outreach.history(conn, args.lead_id)
    print(f"  History:        {'none yet' if not log else ''}")
    for h in log:
        note = f" - {h['notes']}" if h["notes"] else ""
        print(f"    {h['created_at']}  {h['channel']:9} {h['outcome']}{note}")
    return 0


def cmd_serve(args) -> int:
    try:
        import uvicorn
        from .api import create_app
    except ImportError:
        print('The web UI needs extra packages. Install them with:  pip install -e ".[ui]"',
              file=sys.stderr)
        return 1
    print(f"leadfindr running at http://{args.host}:{args.port}  (API docs: /docs)")
    print("Press Ctrl+C to stop.")
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_list(args) -> int:
    conn = db.connect(config.db_path())
    rows = db.list_leads(
        conn, city=args.city, stage=args.stage, source=args.source,
        has_phone=args.has_phone, no_website=args.no_website,
        include_chains=args.include_chains, limit=args.limit,
    )
    cols = ["id", "source", "name", "address", "city", "category", "phone",
            "email", "website_status", "formed_on", "stage"]
    if args.csv:
        writer = csv.writer(sys.stdout)
        writer.writerow(cols)
        for r in rows:
            writer.writerow([r[c] for c in cols])
        return 0
    if not rows:
        print("No leads match. Try: python -m leadfinder fetch-osm --city 'Fort Collins'")
        return 0
    for r in rows:
        print(f"{r['id']:>5}  {r['source']:12}  {r['name'][:36]:36}  "
              f"{(r['phone'] or '-'):16}  {(r['website_status'] or '?'):13}  {r['address'] or ''}")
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

    p = sub.add_parser("fetch-osm", help="Pull businesses from OpenStreetMap")
    p.add_argument("--city", default="Fort Collins")
    p.add_argument("--state", default="Colorado")
    p.set_defaults(func=cmd_fetch_osm)

    p = sub.add_parser("match", help="Link SOS registrations to OSM businesses")
    p.add_argument("--city")
    p.add_argument("--auto", type=float, default=match.AUTO_THRESHOLD,
                   help=f"Auto-link at or above this score (default {match.AUTO_THRESHOLD})")
    p.add_argument("--review", type=float, default=match.REVIEW_THRESHOLD,
                   help=f"Flag for review at or above this score (default {match.REVIEW_THRESHOLD})")
    p.set_defaults(func=cmd_match)

    p = sub.add_parser("links", help="Show SOS-OSM links")
    p.add_argument("--status", choices=["auto", "review", "confirmed", "rejected"])
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_links)

    p = sub.add_parser("link", help="Confirm or reject a link")
    p.add_argument("link_id", type=int)
    p.add_argument("action", choices=["confirm", "reject"])
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("check-websites", help="Find out which leads already have a website")
    p.add_argument("--city")
    p.add_argument("--callable", action="store_true",
                   help="Only leads with a phone or email (fastest way to clean your lists)")
    p.add_argument("--limit", type=int, help="Check at most this many leads")
    p.add_argument("--recheck", action="store_true", help="Include leads checked in the last 30 days")
    p.add_argument("--workers", type=int, default=16, help="Parallel checks (default 16)")
    p.set_defaults(func=cmd_check_websites)

    p = sub.add_parser("export", help="Write an outreach CSV to data/")
    p.add_argument("preset", nargs="?", default="call-list", choices=list(export.PRESETS),
                   help="call-list (default), email-list, lookup, broken-sites, or all")
    p.add_argument("--city")
    p.add_argument("--out", help="Output path (default: data/<preset>-<date>.csv)")
    p.add_argument("--all-stages", action="store_true",
                   help="Include leads already contacted, won, lost or skipped")
    p.set_defaults(func=cmd_export)

    all_outcomes = sorted({o for v in outreach.OUTCOMES.values() for o in v})
    p = sub.add_parser("log", help="Record a call, email or visit",
                       description="Outcomes: " + "; ".join(
                           f"{c}: {', '.join(o)}" for c, o in outreach.OUTCOMES.items()))
    p.add_argument("lead_id", type=int)
    p.add_argument("channel", choices=outreach.CHANNELS)
    p.add_argument("outcome", choices=all_outcomes)
    p.add_argument("--notes", "-n", help='e.g. "owner is Maria, call back after 2pm"')
    p.set_defaults(func=cmd_log)

    p = sub.add_parser("stage", help="Set a lead's stage by hand (e.g. meeting, won)")
    p.add_argument("lead_id", type=int)
    p.add_argument("stage", choices=outreach.STAGES)
    p.set_defaults(func=cmd_stage)

    p = sub.add_parser("dnc", help="Add a lead, phone or email to do-not-contact")
    p.add_argument("lead_id", type=int, nargs="?")
    p.add_argument("--phone")
    p.add_argument("--email")
    p.add_argument("--reason")
    p.set_defaults(func=cmd_dnc)

    p = sub.add_parser("find", help="Search leads by name, phone or email")
    p.add_argument("text")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("show", help="Show one lead with its outreach history")
    p.add_argument("lead_id", type=int)
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("serve", help="Run the web UI and API locally")
    p.add_argument("--host", default="127.0.0.1",
                   help="Default 127.0.0.1 keeps it on your machine only")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("list", help="Show leads in the local database")
    p.add_argument("--city")
    p.add_argument("--stage")
    p.add_argument("--source", choices=["colorado_sos", "osm"])
    p.add_argument("--has-phone", action="store_true", help="Only leads with a phone number")
    p.add_argument("--no-website", action="store_true", help="Only leads with no website or social-only")
    p.add_argument("--include-chains", action="store_true", help="Include chain/brand locations")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--csv", action="store_true", help="Print as CSV")
    p.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
