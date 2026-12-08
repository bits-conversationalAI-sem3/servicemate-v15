"""SQLite schema and connection handling.

One file-backed database, created from scratch by `init_db`. Every table is
defined here so the schema is reviewable in one place.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "servicemate.db"

SCHEMA = """
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- domain
CREATE TABLE IF NOT EXISTS resident (
    resident_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    flat_no     TEXT NOT NULL,
    phone       TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clubhouse_slot (
    slot_id    TEXT PRIMARY KEY,
    slot_date  TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time   TEXT NOT NULL,
    capacity   INTEGER NOT NULL DEFAULT 1,
    UNIQUE (slot_date, start_time)
);

CREATE TABLE IF NOT EXISTS booking (
    booking_id           TEXT PRIMARY KEY,
    resident_id          TEXT NOT NULL REFERENCES resident(resident_id),
    slot_id              TEXT NOT NULL REFERENCES clubhouse_slot(slot_id),
    status               TEXT NOT NULL CHECK (status IN ('CONFIRMED','CANCELLED')),
    booked_on            TEXT NOT NULL,
    amount_paid          REAL NOT NULL,
    -- CHALLENGE 5: the terms the resident agreed to are frozen at booking time
    fee_rule_version     INTEGER NOT NULL,
    deposit_rule_version INTEGER NOT NULL,
    cancelled_on         TEXT,
    cancellation_fee     REAL
);

CREATE TABLE IF NOT EXISTS due (
    due_id      TEXT PRIMARY KEY,
    resident_id TEXT NOT NULL REFERENCES resident(resident_id),
    period      TEXT NOT NULL,
    amount      REAL NOT NULL,
    due_date    TEXT NOT NULL,
    paid_on     TEXT
);

CREATE TABLE IF NOT EXISTS complaint (
    complaint_id TEXT PRIMARY KEY,
    resident_id  TEXT NOT NULL REFERENCES resident(resident_id),
    category     TEXT NOT NULL,
    description  TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('OPEN','IN_PROGRESS','RESOLVED')),
    raised_on    TEXT NOT NULL
);

-- ------------------------------------------------- CHALLENGE 5: versioned rules
CREATE TABLE IF NOT EXISTS rule_version (
    rule_id        TEXT    NOT NULL,
    version        INTEGER NOT NULL,
    effective_from TEXT    NOT NULL,   -- ISO date, inclusive
    effective_to   TEXT,               -- ISO date, exclusive; NULL = still current
    payload        TEXT    NOT NULL,   -- JSON
    note           TEXT    NOT NULL,
    PRIMARY KEY (rule_id, version)
);

-- ---------------------------------------------------------------- memory
CREATE TABLE IF NOT EXISTS memory_fact (
    fact_id       TEXT PRIMARY KEY,
    resident_id   TEXT NOT NULL REFERENCES resident(resident_id),
    key           TEXT NOT NULL,
    value         TEXT NOT NULL,
    confidence    REAL NOT NULL DEFAULT 1.0,
    consented     INTEGER NOT NULL DEFAULT 0,
    source_turn   INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    superseded_by TEXT
);

CREATE TABLE IF NOT EXISTS memory_episode (
    episode_id   TEXT PRIMARY KEY,
    resident_id  TEXT NOT NULL REFERENCES resident(resident_id),
    session_id   TEXT NOT NULL,
    session_date TEXT NOT NULL,
    summary      TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_state (
    session_id  TEXT PRIMARY KEY,
    resident_id TEXT NOT NULL,
    payload     TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fact_resident
    ON memory_fact(resident_id, superseded_by);
CREATE INDEX IF NOT EXISTS idx_episode_resident
    ON memory_episode(resident_id, session_date);
CREATE UNIQUE INDEX IF NOT EXISTS one_confirmed_booking_per_slot ON booking(slot_id) WHERE status='CONFIRMED';
CREATE INDEX IF NOT EXISTS idx_booking_resident
    ON booking(resident_id, status);
"""


def connect(db_path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path | str = DEFAULT_DB, *, fresh: bool = False) -> sqlite3.Connection:
    """Create the schema. With fresh=True the file is deleted first, which is
    what the evaluation harness uses so every run starts from a known state."""
    path = Path(db_path)
    if fresh and path.exists():
        path.unlink()
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn
