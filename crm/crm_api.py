"""
crm_api.py — единый контур CRM (crm.db): persons/deals/inquiries/touches/merge_candidates.

Портировано из /root/house_bot/crm_api.py (только схема и API, без прод-данных).
Дедупликация persons по приоритету: phone_e164 -> tg_chat_id -> email -> tg_username.
Совпадение ТОЛЬКО по username не сливается автоматически — уходит в merge_candidates
на ручное решение.
"""
import os
import sqlite3
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CRM_DB_PATH = os.environ.get("CRM_DB_PATH", os.path.join(BASE_DIR, "crm.db"))

VALID_ROLES = {"client", "partner", "staff"}
VALID_STAGES = {"new", "qualified", "viewing", "offer", "won", "lost"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS persons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_chat_id INTEGER,
    tg_username TEXT,
    phone_e164 TEXT,
    email TEXT,
    first_seen TEXT,
    source TEXT,
    role TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_persons_phone ON persons(phone_e164);
CREATE INDEX IF NOT EXISTS idx_persons_chat ON persons(tg_chat_id);
CREATE INDEX IF NOT EXISTS idx_persons_email ON persons(email);
CREATE INDEX IF NOT EXISTS idx_persons_username ON persons(tg_username);

CREATE TABLE IF NOT EXISTS deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES persons(id),
    service TEXT,
    stage TEXT,       -- new/qualified/viewing/offer/won/lost (не CHECK-constraint)
    amount REAL,
    object_id TEXT,
    owner TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_deals_person ON deals(person_id);
CREATE INDEX IF NOT EXISTS idx_deals_stage ON deals(stage);

CREATE TABLE IF NOT EXISTS inquiries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL,
    type TEXT NOT NULL DEFAULT 'GENERAL',
    message TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    qualification TEXT,
    close_reason TEXT,
    consultation_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (person_id) REFERENCES persons(id)
);
CREATE INDEX IF NOT EXISTS idx_inquiries_person ON inquiries(person_id);
CREATE INDEX IF NOT EXISTS idx_inquiries_status ON inquiries(status);

CREATE TABLE IF NOT EXISTS touches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES persons(id),
    channel TEXT,
    direction TEXT,   -- in/out
    ts TEXT,
    payload_ref TEXT
);
CREATE INDEX IF NOT EXISTS idx_touches_person ON touches(person_id);
CREATE INDEX IF NOT EXISTS idx_touches_ts ON touches(ts);

CREATE TABLE IF NOT EXISTS merge_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id_a INTEGER NOT NULL REFERENCES persons(id),
    person_id_b INTEGER NOT NULL REFERENCES persons(id),
    reason TEXT,
    created_at TEXT,
    resolved INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_merge_resolved ON merge_candidates(resolved);
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


def get_conn(path=None):
    target = path or os.environ.get("CRM_DB_PATH") or CRM_DB_PATH
    conn = sqlite3.connect(target)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn=None, path=None):
    conn = conn or get_conn(path=path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def normalize_username(u):
    if not u:
        return None
    u = u.strip().lstrip("@").lower()
    return u or None


def normalize_phone(p):
    """Best-effort E.164-ish normalization. Returns None if it doesn't look like a phone."""
    if not p:
        return None
    digits = "".join(ch for ch in str(p) if ch.isdigit())
    if len(digits) < 8:
        return None
    return "+" + digits


def upsert_person(conn, tg_chat_id=None, tg_username=None, phone_e164=None,
                  email=None, source=None, role=None, first_seen=None):
    """
    Finds an existing person by priority phone -> chat_id -> email -> username,
    or creates a new one. Username-only matches do NOT merge — they create a new
    person and log a merge_candidate for manual review.
    Returns person_id.
    """
    if role is not None and role not in VALID_ROLES:
        role = None  # unknown role tag from source data, don't force a bad enum value

    tg_username = normalize_username(tg_username)
    cur = conn.cursor()
    match_id = None

    if phone_e164:
        row = cur.execute("SELECT id FROM persons WHERE phone_e164=?", (phone_e164,)).fetchone()
        if row:
            match_id = row[0]
    if not match_id and tg_chat_id:
        row = cur.execute("SELECT id FROM persons WHERE tg_chat_id=?", (tg_chat_id,)).fetchone()
        if row:
            match_id = row[0]
    if not match_id and email:
        row = cur.execute("SELECT id FROM persons WHERE email=?", (email,)).fetchone()
        if row:
            match_id = row[0]

    username_only_match = None
    if not match_id and tg_username:
        row = cur.execute("SELECT id FROM persons WHERE tg_username=?", (tg_username,)).fetchone()
        if row:
            username_only_match = row[0]

    now = _now()

    if match_id:
        cur.execute(
            """UPDATE persons SET
                 tg_chat_id = COALESCE(tg_chat_id, ?),
                 tg_username = COALESCE(tg_username, ?),
                 phone_e164 = COALESCE(phone_e164, ?),
                 email = COALESCE(email, ?),
                 updated_at = ?
               WHERE id=?""",
            (tg_chat_id, tg_username, phone_e164, email, now, match_id),
        )
        return match_id

    cur.execute(
        """INSERT INTO persons
             (tg_chat_id, tg_username, phone_e164, email, first_seen, source, role, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (tg_chat_id, tg_username, phone_e164, email, first_seen or now, source, role, now, now),
    )
    new_id = cur.lastrowid

    if username_only_match:
        cur.execute(
            """INSERT INTO merge_candidates (person_id_a, person_id_b, reason, created_at, resolved)
               VALUES (?,?,?,?,0)""",
            (username_only_match, new_id, "username_only_match", now),
        )

    return new_id


def add_touch(conn, person_id, channel, direction, ts=None, payload_ref=None):
    conn.execute(
        "INSERT INTO touches (person_id, channel, direction, ts, payload_ref) VALUES (?,?,?,?,?)",
        (person_id, channel, direction, ts or _now(), payload_ref),
    )


def add_deal(conn, person_id, service, stage="new", amount=None, object_id=None,
             owner=None, created_at=None):
    now = _now()
    if stage not in VALID_STAGES:
        stage = stage or "new"  # keep raw non-standard stage rather than lose information
    conn.execute(
        """INSERT INTO deals (person_id, service, stage, amount, object_id, owner, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (person_id, service, stage, amount, object_id, owner, created_at or now, now),
    )


def add_inquiry(conn, person_id, inq_type="GENERAL", message=None, status="new"):
    """
    Updates the person's currently open (non-closed) inquiry if one exists,
    otherwise starts a new inquiry row. Keeps closed inquiries' history intact.
    """
    now = _now()
    cur = conn.cursor()
    row = cur.execute(
        "SELECT id FROM inquiries WHERE person_id=? AND status != 'closed' "
        "ORDER BY id DESC LIMIT 1",
        (person_id,),
    ).fetchone()
    if row:
        inquiry_id = row[0]
        cur.execute(
            "UPDATE inquiries SET type=?, message=?, status=?, updated_at=? WHERE id=?",
            (inq_type, message, status, now, inquiry_id),
        )
        return inquiry_id

    cur.execute(
        """INSERT INTO inquiries (person_id, type, message, status, created_at, updated_at)
           VALUES (?,?,?,?,?,?)""",
        (person_id, inq_type, message, status, now, now),
    )
    return cur.lastrowid


def _latest_open_inquiry_id(conn, person_id):
    row = conn.execute(
        "SELECT id FROM inquiries WHERE person_id=? AND status != 'closed' "
        "ORDER BY id DESC LIMIT 1",
        (person_id,),
    ).fetchone()
    if row:
        return row[0]
    row = conn.execute(
        "SELECT id FROM inquiries WHERE person_id=? ORDER BY id DESC LIMIT 1",
        (person_id,),
    ).fetchone()
    return row[0] if row else None


def update_inquiry_qualification(conn, person_id, qualification):
    inquiry_id = _latest_open_inquiry_id(conn, person_id)
    conn.execute("UPDATE inquiries SET qualification=?, updated_at=? WHERE id=?",
                 (qualification, _now(), inquiry_id))


def close_inquiry(conn, person_id, close_reason):
    inquiry_id = _latest_open_inquiry_id(conn, person_id)
    conn.execute("UPDATE inquiries SET status=?, close_reason=?, updated_at=? WHERE id=?",
                 ("closed", close_reason, _now(), inquiry_id))


def book_inquiry_consultation(conn, person_id, consultation_at):
    inquiry_id = _latest_open_inquiry_id(conn, person_id)
    conn.execute("UPDATE inquiries SET consultation_at=?, updated_at=? WHERE id=?",
                 (consultation_at, _now(), inquiry_id))


if __name__ == "__main__":
    _c = init_db()
    _c.close()
    print(f"crm.db ready at {os.environ.get('CRM_DB_PATH') or CRM_DB_PATH}")
