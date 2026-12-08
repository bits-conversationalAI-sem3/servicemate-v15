"""Seed the versioned bye-laws and synthetic society data.

All residents, dues and complaints are invented. No real personal data, as the
brief requires.

The rule boundary dates are staggered on purpose. If every rule changed on the
same day, one test date would exercise all of them identically and an
off-by-one in a single rule could hide behind the others.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date

# rule_id -> list of (version, effective_from, effective_to, payload, note)
RULES: dict[str, list[tuple]] = {
    "clubhouse.cancellation_fee": [
        (1, "2026-01-01", "2026-11-01", {"pct": 25},
         "a 25% cancellation fee"),
        (2, "2026-11-01", None, {"pct": 50},
         "a 50% cancellation fee"),
    ],
    "clubhouse.security_deposit": [
        (1, "2026-01-01", "2026-10-15", {"amount": 2000},
         "a security deposit of Rs 2000"),
        (2, "2026-10-15", None, {"amount": 3000},
         "a security deposit of Rs 3000"),
    ],
    "clubhouse.max_advance_days": [
        (1, "2026-01-01", "2026-09-01", {"days": 30},
         "bookings allowed up to 30 days ahead"),
        (2, "2026-09-01", None, {"days": 60},
         "bookings allowed up to 60 days ahead"),
    ],
    "dues.late_fee_pct": [
        (1, "2026-01-01", "2026-12-01", {"pct": 1},
         "a late fee of 1% per month"),
        (2, "2026-12-01", None, {"pct": 2},
         "a late fee of 2% per month"),
    ],
    "clubhouse.base_rent": [
        (1, "2026-01-01", None, {"amount": 1000},
         "clubhouse rent of Rs 1000 per slot"),
    ],
}

RESIDENTS = [
    ("R-101", "Asha Mehta",    "A-402", "+91-90000-10001"),
    ("R-102", "Vikram Nair",   "B-105", "+91-90000-10002"),
    ("R-103", "Priya Raman",   "C-701", "+91-90000-10003"),
]

COMPLAINT_CATEGORIES = ["plumbing", "electrical", "lift", "security", "housekeeping"]


def seed(conn: sqlite3.Connection) -> None:
    _seed_rules(conn)
    _seed_residents(conn)
    _seed_slots(conn)
    _seed_dues(conn)
    conn.commit()


def _seed_rules(conn: sqlite3.Connection) -> None:
    for rule_id, versions in RULES.items():
        for version, start, end, payload, note in versions:
            conn.execute(
                "INSERT OR REPLACE INTO rule_version "
                "(rule_id, version, effective_from, effective_to, payload, note) "
                "VALUES (?,?,?,?,?,?)",
                (rule_id, version, start, end, json.dumps(payload), note),
            )


def _seed_residents(conn: sqlite3.Connection) -> None:
    for rid, name, flat, phone in RESIDENTS:
        conn.execute(
            "INSERT OR REPLACE INTO resident "
            "(resident_id, name, flat_no, phone, created_at) VALUES (?,?,?,?,?)",
            (rid, name, flat, phone, "2026-01-01"),
        )


def _seed_slots(conn: sqlite3.Connection) -> None:
    """Clubhouse slots for Sep 2026 to Feb 2027, two per day."""
    from datetime import timedelta

    day = date(2026, 9, 1)
    last = date(2027, 2, 28)
    while day <= last:
        for start, end in (("10:00", "13:00"), ("17:00", "20:00")):
            slot_id = f"S-{day.isoformat()}-{start.replace(':', '')}"
            conn.execute(
                "INSERT OR IGNORE INTO clubhouse_slot "
                "(slot_id, slot_date, start_time, end_time, capacity) "
                "VALUES (?,?,?,?,1)",
                (slot_id, day.isoformat(), start, end),
            )
        day += timedelta(days=1)


def _seed_dues(conn: sqlite3.Connection) -> None:
    rows = [
        ("D-001", "R-101", "2026-10", 4500.0, "2026-10-10", "2026-10-08"),
        ("D-002", "R-101", "2026-11", 4500.0, "2026-11-10", None),
        ("D-003", "R-102", "2026-11", 3800.0, "2026-11-10", None),
        ("D-004", "R-103", "2026-11", 5200.0, "2026-11-10", "2026-11-09"),
    ]
    for due_id, rid, period, amount, due_date, paid_on in rows:
        conn.execute(
            "INSERT OR REPLACE INTO due "
            "(due_id, resident_id, period, amount, due_date, paid_on) "
            "VALUES (?,?,?,?,?,?)",
            (due_id, rid, period, amount, due_date, paid_on),
        )
