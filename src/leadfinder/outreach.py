"""Recording outreach: log calls and emails, move leads through stages,
and keep the do-not-contact list.

Logging an attempt moves the lead's stage forward automatically:
  any attempt                         -> contacted
  callback / replied / interested     -> replied
  not_interested                      -> lost
Stages never move backward on their own (a voicemail after a reply doesn't
undo the reply); use set_stage() to move one by hand.
"""

from __future__ import annotations

import sqlite3

CHANNELS = ("phone", "email", "in_person")

OUTCOMES = {
    "phone": ("no_answer", "voicemail", "callback", "interested", "not_interested", "wrong_number"),
    "email": ("sent", "replied", "interested", "not_interested", "bounced"),
    "in_person": ("visited", "callback", "interested", "not_interested"),
}

STAGES = ("new", "qualified", "contacted", "replied", "meeting", "won", "lost", "skip")
PROGRESSION = ("new", "qualified", "contacted", "replied", "meeting", "won")
CLOSED = ("won", "lost", "skip")

OUTCOME_STAGE = {
    "callback": "replied",
    "replied": "replied",
    "interested": "replied",
    "not_interested": "lost",
}


class OutreachError(ValueError):
    pass


def get_lead(conn: sqlite3.Connection, lead_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        raise OutreachError(f"No lead with id {lead_id}.")
    return row


def is_do_not_contact(conn: sqlite3.Connection, lead: sqlite3.Row) -> bool:
    return conn.execute(
        """SELECT 1 FROM do_not_contact d
           WHERE d.lead_id = ?
              OR (d.phone IS NOT NULL AND d.phone = ?)
              OR (d.email IS NOT NULL AND lower(d.email) = lower(?))""",
        (lead["id"], lead["phone"], lead["email"]),
    ).fetchone() is not None


def next_stage(current: str, outcome: str) -> str:
    """Stage after logging `outcome`. Closed stages stay put; others only move forward."""
    if current in CLOSED:
        return current
    target = OUTCOME_STAGE.get(outcome, "contacted")
    if target == "lost":
        return "lost"
    if PROGRESSION.index(target) > PROGRESSION.index(current):
        return target
    return current


def log_attempt(conn: sqlite3.Connection, lead_id: int, channel: str, outcome: str,
                notes: str | None = None) -> tuple[str, str]:
    """Record one call/email/visit. Returns (old_stage, new_stage)."""
    if channel not in CHANNELS:
        raise OutreachError(f"Channel must be one of: {', '.join(CHANNELS)}.")
    if outcome not in OUTCOMES[channel]:
        raise OutreachError(
            f"Outcome for {channel} must be one of: {', '.join(OUTCOMES[channel])}.")
    lead = get_lead(conn, lead_id)
    if is_do_not_contact(conn, lead):
        raise OutreachError(f"{lead['name']} is on the do-not-contact list.")

    old = lead["stage"]
    new = next_stage(old, outcome)
    with conn:
        conn.execute(
            "INSERT INTO outreach_log (lead_id, channel, outcome, notes) VALUES (?, ?, ?, ?)",
            (lead_id, channel, outcome, notes),
        )
        conn.execute(
            "UPDATE leads SET stage = ?, updated_at = datetime('now') WHERE id = ?",
            (new, lead_id),
        )
    return old, new


def set_stage(conn: sqlite3.Connection, lead_id: int, stage: str) -> tuple[str, str]:
    if stage not in STAGES:
        raise OutreachError(f"Stage must be one of: {', '.join(STAGES)}.")
    old = get_lead(conn, lead_id)["stage"]
    with conn:
        conn.execute("UPDATE leads SET stage = ?, updated_at = datetime('now') WHERE id = ?",
                     (stage, lead_id))
    return old, stage


def add_do_not_contact(conn: sqlite3.Connection, lead_id: int | None = None,
                       phone: str | None = None, email: str | None = None,
                       reason: str | None = None) -> str:
    """Block a lead (and its phone/email) or a bare phone/email. Returns a description."""
    if lead_id is not None:
        lead = get_lead(conn, lead_id)
        phone = phone or lead["phone"]
        email = email or lead["email"]
        label = lead["name"]
    elif phone or email:
        label = phone or email
    else:
        raise OutreachError("Give a lead id, --phone or --email.")
    with conn:
        conn.execute(
            "INSERT INTO do_not_contact (lead_id, phone, email, reason) VALUES (?, ?, ?, ?)",
            (lead_id, phone, email, reason),
        )
        if lead_id is not None:
            conn.execute("UPDATE leads SET stage = 'skip', updated_at = datetime('now') "
                         "WHERE id = ?", (lead_id,))
    return label


def find(conn: sqlite3.Connection, text: str, limit: int = 20) -> list[sqlite3.Row]:
    """Search leads by name, phone or email (case-insensitive substring)."""
    like = f"%{text}%"
    digits = "".join(ch for ch in text if ch.isdigit())
    params: list = [like, like]
    phone_sql = ""
    if len(digits) >= 4:
        # match phone numbers regardless of formatting: "970-555" finds "+1-970-555-..."
        phone_sql = (" OR replace(replace(replace(replace(replace(phone,'-',''),' ',''),"
                     "'(',''),')',''),'+','') LIKE ?")
        params.append(f"%{digits}%")
    params.append(limit)
    return conn.execute(
        f"""SELECT * FROM leads
            WHERE name LIKE ? OR email LIKE ?{phone_sql}
            ORDER BY source = 'osm' DESC, name LIMIT ?""",
        params,
    ).fetchall()


def history(conn: sqlite3.Connection, lead_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        # stored in UTC; shown in your local time
        "SELECT id, lead_id, channel, outcome, notes, "
        "datetime(created_at, 'localtime') AS created_at "
        "FROM outreach_log WHERE lead_id = ? ORDER BY outreach_log.created_at, id", (lead_id,)
    ).fetchall()
