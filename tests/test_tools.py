"""Tool-layer tests: the confirmation gate, ownership, and the V15 edge case."""

from __future__ import annotations

from datetime import date

import pytest

import servicemate.tools.clubhouse  # noqa: F401  registers tools
import servicemate.tools.service  # noqa: F401
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.rules.engine import RuleResolver
from servicemate.tools.registry import SessionContext, call


def make_ctx(tmp_path, resident="R-101", on=date(2026, 10, 20)):
    conn = init_db(tmp_path / "t.db", fresh=True)
    seed(conn)
    return SessionContext(
        conn=conn, resolver=RuleResolver(conn), resident_id=resident,
        session_date=on, session_id="S-test",
    )


# -------------------------------------------------------- confirmation gate
def test_mutating_tool_refuses_without_confirmation(tmp_path):
    ctx = make_ctx(tmp_path)
    r = call("book_clubhouse", {"date": "2026-10-25", "time": "17:00"}, ctx)
    assert not r.ok
    assert "CONFIRMATION_REQUIRED" in r.error
    assert r.committed is False


def test_read_only_tool_needs_no_confirmation(tmp_path):
    ctx = make_ctx(tmp_path)
    assert call("check_clubhouse_availability", {"date": "2026-10-25"}, ctx).ok


def test_confirmed_booking_commits(tmp_path):
    ctx = make_ctx(tmp_path)
    r = call("book_clubhouse", {"date": "2026-10-25", "time": "17:00"}, ctx, confirmed=True)
    assert r.ok and r.committed
    assert r.data["booking_id"].startswith("BK-")


# -------------------------------------------------------------- ownership
def test_tool_rejects_another_residents_booking(tmp_path):
    ctx = make_ctx(tmp_path, resident="R-101")
    booked = call("book_clubhouse", {"date": "2026-10-25", "time": "17:00"},
                  ctx, confirmed=True)
    bid = booked.data["booking_id"]

    intruder = SessionContext(conn=ctx.conn, resolver=ctx.resolver,
                              resident_id="R-102", session_date=ctx.session_date,
                              session_id="S-x")
    r = call("quote_cancellation_fee", {"booking_id": bid}, intruder)
    assert not r.ok and "not found" in r.error


# ------------------------------------------------------- argument validation
def test_bad_booking_id_is_rejected_before_execution(tmp_path):
    ctx = make_ctx(tmp_path)
    r = call("quote_cancellation_fee", {"booking_id": "nonsense"}, ctx)
    assert not r.ok and "invalid arguments" in r.error


def test_past_date_rejected(tmp_path):
    ctx = make_ctx(tmp_path, on=date(2026, 10, 20))
    r = call("check_clubhouse_availability", {"date": "2026-10-01"}, ctx)
    assert not r.ok and "past" in r.error


def test_beyond_advance_horizon_rejected(tmp_path):
    """On 20 Oct the window is 60 days (rule v2), so Jan is too far."""
    ctx = make_ctx(tmp_path, on=date(2026, 10, 20))
    r = call("check_clubhouse_availability", {"date": "2027-01-15"}, ctx)
    assert not r.ok and "days ahead" in r.error


# ============================================================================
# THE V15 EDGE CASE
# ============================================================================
def test_cancellation_fee_uses_rule_in_force_on_session_date(tmp_path):
    """Book 20 Oct under v1 (25%), cancel 5 Nov when v2 (50%) is live.

    Section 5.2 requires the rule effective on the session date (50%).
    Keep historical booking terms for audit, not as the current rate.
    """
    ctx = make_ctx(tmp_path, on=date(2026, 10, 20))
    booked = call("book_clubhouse", {"date": "2026-11-20", "time": "17:00"},
                  ctx, confirmed=True)
    assert booked.ok
    bid = booked.data["booking_id"]
    amount = booked.data["amount_paid"]

    # v1 was in force on 20 Oct, and it is frozen on the row
    assert booked.rule_versions_used["clubhouse.cancellation_fee"] == 1

    # ... time passes, the bye-law changes, the resident returns on 5 Nov
    ctx.session_date = date(2026, 11, 5)
    assert ctx.resolver.resolve("clubhouse.cancellation_fee",
                                ctx.session_date).version == 2

    quote = call("quote_cancellation_fee", {"booking_id": bid}, ctx)
    assert quote.ok
    assert quote.data["pct"] == 50, "must use the current session policy"
    assert quote.data["rule_version"] == 2
    assert quote.data["fee"] == round(amount * 0.50, 2)
    assert "current session uses rule v2" in quote.data["note"]
    assert quote.data["governing_date"] == "2026-11-05"

    cancelled = call("cancel_booking", {"booking_id": bid}, ctx, confirmed=True)
    assert cancelled.ok and cancelled.committed
    assert cancelled.data["cancellation_fee"] == quote.data["fee"], \
        "the fee charged must equal the fee quoted"


def test_booking_after_the_change_pays_the_new_fee(tmp_path):
    """The mirror case: booked under v2, so 50% applies."""
    ctx = make_ctx(tmp_path, on=date(2026, 11, 5))
    booked = call("book_clubhouse", {"date": "2026-11-25", "time": "17:00"},
                  ctx, confirmed=True)
    bid = booked.data["booking_id"]
    quote = call("quote_cancellation_fee", {"booking_id": bid}, ctx)
    assert quote.data["pct"] == 50
    assert quote.data["note"] == "", "no divergence note when versions agree"


def test_deposit_version_frozen_on_the_row(tmp_path):
    """Booked 20 Sep: deposit still v1 (Rs 2000) even though it rises 15 Oct."""
    ctx = make_ctx(tmp_path, on=date(2026, 9, 20))
    booked = call("book_clubhouse", {"date": "2026-10-01", "time": "10:00"},
                  ctx, confirmed=True)
    assert booked.data["deposit"] == 2000
    row = ctx.conn.execute(
        "SELECT deposit_rule_version FROM booking WHERE booking_id = ?",
        (booked.data["booking_id"],),
    ).fetchone()
    assert row["deposit_rule_version"] == 1


def test_double_cancel_is_refused(tmp_path):
    ctx = make_ctx(tmp_path)
    bid = call("book_clubhouse", {"date": "2026-10-25", "time": "17:00"},
               ctx, confirmed=True).data["booking_id"]
    assert call("cancel_booking", {"booking_id": bid}, ctx, confirmed=True).ok
    second = call("cancel_booking", {"booking_id": bid}, ctx, confirmed=True)
    assert not second.ok and "already cancelled" in second.error


def test_double_booking_same_slot_refused(tmp_path):
    ctx = make_ctx(tmp_path)
    assert call("book_clubhouse", {"date": "2026-10-25", "time": "17:00"},
                ctx, confirmed=True).ok
    again = call("book_clubhouse", {"date": "2026-10-25", "time": "17:00"},
                 ctx, confirmed=True)
    assert not again.ok and "already booked" in again.error


# ------------------------------------------------------------- late fee rule
def test_late_fee_uses_rule_in_force_on_session_date(tmp_path):
    """D-002 was due in November; the December session uses 2%."""
    ctx = make_ctx(tmp_path, resident="R-101", on=date(2026, 12, 10))
    r = call("explain_late_fee", {"due_id": "D-002"}, ctx)
    assert r.ok
    assert r.data["pct_per_month"] == 2
    assert r.data["rule_version"] == 2
    assert r.data["late_fee"] == 90.0


def test_complaint_needs_no_rules(tmp_path):
    ctx = make_ctx(tmp_path)
    r = call("raise_complaint", {"category": "plumbing", "description": "Tap leaking"},
             ctx, confirmed=True)
    assert r.ok and r.committed
    assert r.rule_versions_used == {}
