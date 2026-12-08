"""SQLite storage: leads, links between sources, outreach history and a do-not-contact list."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id              INTEGER PRIMARY KEY,
    source          TEXT NOT NULL,          -- colorado_sos | osm
    source_id       TEXT NOT NULL,
    name            TEXT NOT NULL,
    address         TEXT,
    city            TEXT,
    state           TEXT,
    zip             TEXT,
    entity_type     TEXT,
    status          TEXT,
    formed_on       TEXT,
    agent_org       TEXT,
    category        TEXT,                   -- e.g. shop=bakery (OSM)
    lat             REAL,
    lon             REAL,
    is_chain        INTEGER NOT NULL DEFAULT 0,
    -- contact info: from a source or added by you
    phone           TEXT,
    email           TEXT,
    website         TEXT,
    social_url      TEXT,
    website_status  TEXT,   -- none | social_only | platform_only | listed | live | broken
    website_check   TEXT,   -- found | maybe | not_found | live | broken (check-websites)
    possible_website TEXT,  -- a "maybe" site to confirm by hand
    website_checked_at TEXT,
    score           REAL,
    -- your pipeline
    stage           TEXT NOT NULL DEFAULT 'new'
                    CHECK (stage IN ('new','qualified','contacted','replied',
                                     'meeting','won','lost','skip')),
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, source_id)
);

CREATE TABLE IF NOT EXISTS lead_links (
    id           INTEGER PRIMARY KEY,
    sos_lead_id  INTEGER NOT NULL REFERENCES leads(id),
    osm_lead_id  INTEGER NOT NULL REFERENCES leads(id),
    score        REAL NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('auto','review','confirmed','rejected')),
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (sos_lead_id, osm_lead_id)
);

CREATE TABLE IF NOT EXISTS outreach_log (
    id          INTEGER PRIMARY KEY,
    lead_id     INTEGER NOT NULL REFERENCES leads(id),
    channel     TEXT NOT NULL CHECK (channel IN ('email','phone','in_person')),
    outcome     TEXT,   -- e.g. no_answer, voicemail, callback, not_interested, interested
    notes       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS do_not_contact (
    id          INTEGER PRIMARY KEY,
    lead_id     INTEGER REFERENCES leads(id),
    phone       TEXT,
    email       TEXT,
    reason      TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# Columns added after v0.1; added to existing databases on connect.
MIGRATIONS = {
    "category": "TEXT",
    "lat": "REAL",
    "lon": "REAL",
    "is_chain": "INTEGER NOT NULL DEFAULT 0",
    "social_url": "TEXT",
    "website_check": "TEXT",
    "possible_website": "TEXT",
    "website_checked_at": "TEXT",
}

# Contact fields keep what's already stored (yours or an earlier fetch) and only fill blanks.
KEEP_EXISTING = {"phone", "email", "website", "social_url"}


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _migrate(conn)
    conn.executescript(SCHEMA)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(leads)")}
    if not cols:
        return  # fresh database, SCHEMA creates everything
    for name, decl in MIGRATIONS.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {name} {decl}")
    conn.commit()


def _upsert_sql(columns: list[str]) -> str:
    cols = ["source", *columns]
    updates = []
    for c in columns:
        if c == "source_id":
            continue
        if c in KEEP_EXISTING:
            updates.append(f"{c} = COALESCE(leads.{c}, excluded.{c})")
        elif c == "website_status":
            # don't downgrade a status you've verified (live/broken) back to a guess
            updates.append(
                "website_status = CASE WHEN leads.website_status IN ('live','broken') "
                "THEN leads.website_status ELSE excluded.website_status END")
        else:
            updates.append(f"{c} = excluded.{c}")
    updates.append("updated_at = datetime('now')")
    return (
        f"INSERT INTO leads ({', '.join(cols)}) "
        f"VALUES ({', '.join(':' + c for c in cols)}) "
        f"ON CONFLICT (source, source_id) DO UPDATE SET {', '.join(updates)}"
    )


def upsert_leads(conn: sqlite3.Connection, source: str, records) -> tuple[int, int]:
    """Insert or refresh records from one source. Returns (new, updated).

    Source fields refresh on every fetch. Your pipeline stage is never touched,
    and contact info you already have is never overwritten.
    """
    records = list(records)
    if not records:
        return 0, 0
    columns = list(vars(records[0]).keys())
    sql = _upsert_sql(columns)
    new = updated = 0
    with conn:
        for r in records:
            exists = conn.execute(
                "SELECT 1 FROM leads WHERE source = ? AND source_id = ?",
                (source, r.source_id),
            ).fetchone()
            conn.execute(sql, {"source": source, **vars(r)})
            if exists:
                updated += 1
            else:
                new += 1
    return new, updated


def list_leads(conn, city: str | None = None, stage: str | None = None,
               source: str | None = None, has_phone: bool = False,
               no_website: bool = False, include_chains: bool = False,
               limit: int = 50):
    sql = "SELECT * FROM leads WHERE 1=1"
    params: list = []
    if city:
        sql += " AND upper(city) = upper(?)"
        params.append(city)
    if stage:
        sql += " AND stage = ?"
        params.append(stage)
    if source:
        sql += " AND source = ?"
        params.append(source)
    if has_phone:
        sql += " AND phone IS NOT NULL AND phone != ''"
    if no_website:
        sql += " AND website_status IN ('none', 'social_only')"
    if not include_chains:
        sql += " AND is_chain = 0"
    sql += " ORDER BY formed_on DESC, name LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def list_links(conn, status: str | None = None, limit: int = 50):
    sql = """
        SELECT l.id, l.score, l.status,
               s.name AS sos_name, s.address AS sos_address, s.formed_on,
               o.name AS osm_name, o.address AS osm_address, o.phone, o.website_status
        FROM lead_links l
        JOIN leads s ON s.id = l.sos_lead_id
        JOIN leads o ON o.id = l.osm_lead_id
        WHERE 1=1"""
    params: list = []
    if status:
        sql += " AND l.status = ?"
        params.append(status)
    sql += " ORDER BY l.score DESC LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def set_link_status(conn, link_id: int, status: str) -> bool:
    with conn:
        cur = conn.execute("UPDATE lead_links SET status = ? WHERE id = ?", (status, link_id))
    return cur.rowcount == 1
