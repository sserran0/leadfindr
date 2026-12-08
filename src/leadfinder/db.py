"""SQLite storage: leads, outreach history and a do-not-contact list."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id              INTEGER PRIMARY KEY,
    source          TEXT NOT NULL,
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
    -- filled in by enrichment later
    phone           TEXT,
    email           TEXT,
    website         TEXT,
    website_status  TEXT,   -- none | social_only | platform_only | live | broken
    score           REAL,
    -- your pipeline
    stage           TEXT NOT NULL DEFAULT 'new'
                    CHECK (stage IN ('new','qualified','contacted','replied',
                                     'meeting','won','lost','skip')),
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, source_id)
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

# Registry fields refresh on every fetch; enrichment and pipeline fields never get overwritten.
UPSERT = """
INSERT INTO leads (source, source_id, name, address, city, state, zip,
                   entity_type, status, formed_on, agent_org)
VALUES (:source, :source_id, :name, :address, :city, :state, :zip,
        :entity_type, :status, :formed_on, :agent_org)
ON CONFLICT (source, source_id) DO UPDATE SET
    name = excluded.name,
    address = excluded.address,
    city = excluded.city,
    state = excluded.state,
    zip = excluded.zip,
    entity_type = excluded.entity_type,
    status = excluded.status,
    formed_on = excluded.formed_on,
    agent_org = excluded.agent_org,
    updated_at = datetime('now')
"""


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def upsert_leads(conn: sqlite3.Connection, source: str, records) -> tuple[int, int]:
    """Insert or refresh records. Returns (new, updated)."""
    new = updated = 0
    with conn:
        for r in records:
            row = {"source": source, **vars(r)}
            exists = conn.execute(
                "SELECT 1 FROM leads WHERE source = ? AND source_id = ?",
                (source, r.source_id),
            ).fetchone()
            conn.execute(UPSERT, row)
            if exists:
                updated += 1
            else:
                new += 1
    return new, updated


def list_leads(conn, city: str | None = None, stage: str | None = None, limit: int = 50):
    sql = "SELECT * FROM leads WHERE 1=1"
    params: list = []
    if city:
        sql += " AND upper(city) = upper(?)"
        params.append(city)
    if stage:
        sql += " AND stage = ?"
        params.append(stage)
    sql += " ORDER BY formed_on DESC, name LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()
