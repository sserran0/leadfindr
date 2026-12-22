"""HTTP API for the leadfindr web UI.

A thin layer over the same functions the CLI uses (db, outreach, export),
so the CLI and the UI always agree on the rules: stages only move forward
on their own, do-not-contact is enforced, and so on.

Run it with:  python -m leadfinder serve
Interactive docs: http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db, outreach
from .export import readable_category

# Columns the leads table can sort by. Sorting goes through this whitelist,
# never straight from the query string, so it can't be used for SQL injection.
SORTS = {
    "name": "l.name COLLATE NOCASE",
    "city": "l.city COLLATE NOCASE",
    "category": "l.category",
    "stage": "l.stage",
    "formed_on": "l.formed_on",
    "updated_at": "l.updated_at",
    "last_contacted": "last_contacted",
}

# Shorthand website filters the UI offers, mapped to stored statuses.
WEBSITE_FILTERS = {
    "no_site": ("none", "social_only"),
    "none": ("none",),
    "social_only": ("social_only",),
    "platform_only": ("platform_only",),
    "listed": ("listed",),
    "live": ("live",),
    "broken": ("broken",),
}

# Board columns. "new" has thousands of leads, so the board shows only its count.
PIPELINE_STAGES = ("qualified", "contacted", "replied", "meeting", "won", "lost")

DNC_SQL = """EXISTS (SELECT 1 FROM do_not_contact d
                     WHERE d.lead_id = l.id
                        OR (d.phone IS NOT NULL AND d.phone = l.phone)
                        OR (d.email IS NOT NULL AND lower(d.email) = lower(l.email)))"""

SUMMARY_SELECT = f"""
SELECT l.id, l.source, l.name, l.category, l.address, l.city, l.zip, l.phone, l.email,
       l.website, l.social_url, l.website_status, l.website_check, l.possible_website,
       l.formed_on, l.stage, l.is_chain, l.updated_at,
       (SELECT COUNT(*) FROM outreach_log o WHERE o.lead_id = l.id) AS times_contacted,
       (SELECT datetime(MAX(o.created_at), 'localtime') FROM outreach_log o
        WHERE o.lead_id = l.id) AS last_contacted,
       {DNC_SQL} AS dnc
FROM leads l
"""


# ---------- request bodies ----------

class LogRequest(BaseModel):
    channel: Literal["phone", "email", "in_person"]
    outcome: str
    notes: str | None = Field(default=None, max_length=2000)


class StageRequest(BaseModel):
    stage: Literal["new", "qualified", "contacted", "replied", "meeting", "won", "lost", "skip"]


class DncRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


# ---------- helpers ----------

def _summary(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["category_label"] = readable_category(d.get("category"))
    d["dnc"] = bool(d.get("dnc"))
    d["is_chain"] = bool(d.get("is_chain"))
    return d


def _phone_digits_sql(column: str) -> str:
    """SQL that strips common phone formatting so '970-555' matches '+1 (970) 555...'."""
    expr = column
    for ch in ("-", " ", "(", ")", "+", "."):
        expr = f"replace({expr}, '{ch}', '')"
    return expr


def _detail(conn: sqlite3.Connection, lead_id: int) -> dict:
    row = conn.execute(f"{SUMMARY_SELECT} WHERE l.id = ?", (lead_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"No lead with id {lead_id}.")
    lead = _summary(row)
    lead["history"] = [dict(h) for h in outreach.history(conn, lead_id)]
    # Records from the other source that matching linked to this one
    lead["links"] = [dict(r) for r in conn.execute(
        """SELECT k.id, k.score, k.status, o.id AS lead_id, o.source, o.name, o.formed_on
           FROM lead_links k
           JOIN leads o ON o.id = CASE WHEN k.sos_lead_id = ? THEN k.osm_lead_id
                                       ELSE k.sos_lead_id END
           WHERE (k.sos_lead_id = ? OR k.osm_lead_id = ?) AND k.status != 'rejected'
           ORDER BY k.score DESC""",
        (lead_id, lead_id, lead_id))]
    return lead


def _require_lead(conn: sqlite3.Connection, lead_id: int) -> None:
    if conn.execute("SELECT 1 FROM leads WHERE id = ?", (lead_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail=f"No lead with id {lead_id}.")


# ---------- app ----------

def create_app(db_path: str | Path | None = None, static_dir: str | Path | None = None) -> FastAPI:
    app = FastAPI(title="leadfindr", version="0.1.0",
                  description="Leads, outreach logging and pipeline for leadfindr.")
    path = db_path or config.db_path()

    def get_conn() -> Iterator[sqlite3.Connection]:
        # One connection per request: SQLite connections shouldn't be shared across threads.
        conn = db.connect(path)
        try:
            yield conn
        finally:
            conn.close()

    @app.get("/api/meta")
    def meta(conn: sqlite3.Connection = Depends(get_conn)) -> dict:
        """Everything the UI needs to build its filter dropdowns and forms."""
        cities = [dict(r) for r in conn.execute(
            """SELECT city, COUNT(*) AS count FROM leads
               WHERE city IS NOT NULL AND city != ''
               GROUP BY lower(city) ORDER BY count DESC LIMIT 50""")]
        categories = [
            {"value": r["category"], "label": readable_category(r["category"]), "count": r["count"]}
            for r in conn.execute(
                """SELECT category, COUNT(*) AS count FROM leads
                   WHERE category IS NOT NULL AND is_chain = 0
                   GROUP BY category ORDER BY count DESC LIMIT 150""")]
        return {
            "stages": list(outreach.STAGES),
            "pipeline_stages": list(PIPELINE_STAGES),
            "outcomes": {k: list(v) for k, v in outreach.OUTCOMES.items()},
            "website_filters": list(WEBSITE_FILTERS),
            "cities": cities,
            "categories": categories,
        }

    @app.get("/api/leads")
    def list_leads(
        conn: sqlite3.Connection = Depends(get_conn),
        q: str | None = Query(None, description="Search name, email or phone"),
        city: str | None = None,
        stage: list[str] | None = Query(None, description="Repeat for several: ?stage=new&stage=qualified"),
        category: str | None = None,
        website: str | None = Query(None, description="no_site, none, social_only, listed, live, broken, ..."),
        has_phone: bool = False,
        has_email: bool = False,
        include_chains: bool = False,
        include_dnc: bool = False,
        source: Literal["osm", "colorado_sos"] | None = None,
        sort: str = "name",
        order: Literal["asc", "desc"] = "asc",
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict:
        where, params = ["1 = 1"], []
        if q:
            like = f"%{q}%"
            clause = "(l.name LIKE ? OR l.email LIKE ?"
            params += [like, like]
            digits = "".join(ch for ch in q if ch.isdigit())
            if len(digits) >= 4:
                clause += f" OR {_phone_digits_sql('l.phone')} LIKE ?"
                params.append(f"%{digits}%")
            where.append(clause + ")")
        if city:
            where.append("upper(l.city) = upper(?)")
            params.append(city)
        if stage:
            bad = set(stage) - set(outreach.STAGES)
            if bad:
                raise HTTPException(400, f"Unknown stage: {', '.join(sorted(bad))}")
            where.append(f"l.stage IN ({', '.join('?' * len(stage))})")
            params += stage
        if category:
            where.append("l.category = ?")
            params.append(category)
        if website:
            if website not in WEBSITE_FILTERS:
                raise HTTPException(400, f"Unknown website filter: {website}")
            statuses = WEBSITE_FILTERS[website]
            where.append(f"l.website_status IN ({', '.join('?' * len(statuses))})")
            params += statuses
        if has_phone:
            where.append("l.phone IS NOT NULL AND l.phone != ''")
        if has_email:
            where.append("l.email IS NOT NULL AND l.email != ''")
        if not include_chains:
            where.append("l.is_chain = 0")
        if not include_dnc:
            where.append(f"NOT {DNC_SQL}")
        if source:
            where.append("l.source = ?")
            params.append(source)
        if sort not in SORTS:
            raise HTTPException(400, f"Can't sort by {sort}. Options: {', '.join(SORTS)}")

        where_sql = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) FROM leads l WHERE {where_sql}", params).fetchone()[0]
        # NULLs last in either direction, then id as a stable tiebreaker for paging
        sort_sql = SORTS[sort]
        rows = conn.execute(
            f"{SUMMARY_SELECT} WHERE {where_sql} "
            f"ORDER BY {sort_sql} IS NULL, {sort_sql} {order.upper()}, l.id LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        return {"total": total, "limit": limit, "offset": offset,
                "items": [_summary(r) for r in rows]}

    @app.get("/api/leads/{lead_id}")
    def get_lead(lead_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
        return _detail(conn, lead_id)

    @app.post("/api/leads/{lead_id}/log")
    def log_outreach(lead_id: int, body: LogRequest,
                     conn: sqlite3.Connection = Depends(get_conn)) -> dict:
        _require_lead(conn, lead_id)
        try:
            outreach.log_attempt(conn, lead_id, body.channel, body.outcome, body.notes)
        except outreach.OutreachError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return _detail(conn, lead_id)

    @app.patch("/api/leads/{lead_id}")
    def update_stage(lead_id: int, body: StageRequest,
                     conn: sqlite3.Connection = Depends(get_conn)) -> dict:
        _require_lead(conn, lead_id)
        outreach.set_stage(conn, lead_id, body.stage)
        return _detail(conn, lead_id)

    @app.post("/api/leads/{lead_id}/dnc")
    def do_not_contact(lead_id: int, body: DncRequest,
                       conn: sqlite3.Connection = Depends(get_conn)) -> dict:
        _require_lead(conn, lead_id)
        outreach.add_do_not_contact(conn, lead_id, reason=body.reason)
        return _detail(conn, lead_id)

    @app.get("/api/pipeline")
    def pipeline(conn: sqlite3.Connection = Depends(get_conn), city: str | None = None,
                 per_stage: int = Query(100, ge=1, le=500)) -> dict:
        """Leads grouped by stage for the board. 'new' is summarized as a count only."""
        city_sql, params = "", []
        if city:
            city_sql, params = " AND upper(l.city) = upper(?)", [city]
        counts = {r["stage"]: r["n"] for r in conn.execute(
            f"SELECT l.stage, COUNT(*) AS n FROM leads l WHERE l.is_chain = 0{city_sql} "
            "GROUP BY l.stage", params)}
        columns = []
        for st in PIPELINE_STAGES:
            rows = conn.execute(
                f"{SUMMARY_SELECT} WHERE l.stage = ? AND l.is_chain = 0{city_sql} "
                "ORDER BY l.updated_at DESC, l.id LIMIT ?",
                [st, *params, per_stage]).fetchall()
            columns.append({"stage": st, "count": counts.get(st, 0),
                            "items": [_summary(r) for r in rows]})
        return {"new_count": counts.get("new", 0), "columns": columns}

    # Serve the built React app (web/dist) when it exists, so one command runs everything.
    static = Path(static_dir) if static_dir else Path(__file__).resolve().parents[2] / "web" / "dist"
    if static.is_dir() and (static / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            # Any non-API route returns index.html so React can handle it
            if path.startswith("api/"):
                raise HTTPException(status_code=404)
            file = static / path
            if path and file.is_file():
                return FileResponse(file)
            return FileResponse(static / "index.html")

    return app
