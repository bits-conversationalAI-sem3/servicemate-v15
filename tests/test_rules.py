"""Boundary-date tests for the temporal rule engine.

These are the tests a prompt-only solution cannot pass. Each boundary is
probed on three days: the day before, the day of, and the day after. The
interval is half-open [from, to), so the boundary day itself belongs to the
NEW version - the classic off-by-one.
"""

from __future__ import annotations

from datetime import date

import pytest

from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.rules.engine import (
    RuleNotEffective,
    RuleResolver,
    RuleTimelineError,
)


@pytest.fixture
def resolver(tmp_path):
    conn = init_db(tmp_path / "t.db", fresh=True)
    seed(conn)
    return RuleResolver(conn)


# ----------------------------------------------------- cancellation fee 01-Nov
def test_resolve_day_before_boundary(resolver):
    rule = resolver.resolve("clubhouse.cancellation_fee", date(2026, 10, 31))
    assert rule.version == 1
    assert rule.payload["pct"] == 25


def test_resolve_on_boundary_is_the_new_version(resolver):
    """effective_from is inclusive, so 01-Nov is already v2."""
    rule = resolver.resolve("clubhouse.cancellation_fee", date(2026, 11, 1))
    assert rule.version == 2
    assert rule.payload["pct"] == 50


def test_resolve_day_after_boundary(resolver):
    rule = resolver.resolve("clubhouse.cancellation_fee", date(2026, 11, 2))
    assert rule.version == 2


# ------------------------------------------------------- staggered boundaries
@pytest.mark.parametrize(
    "rule_id,day,expected_version",
    [
        ("clubhouse.security_deposit", date(2026, 10, 14), 1),
        ("clubhouse.security_deposit", date(2026, 10, 15), 2),
        ("clubhouse.max_advance_days", date(2026, 8, 31), 1),
        ("clubhouse.max_advance_days", date(2026, 9, 1), 2),
        ("dues.late_fee_pct", date(2026, 11, 30), 1),
        ("dues.late_fee_pct", date(2026, 12, 1), 2),
    ],
)
def test_each_rule_flips_on_its_own_date(resolver, rule_id, day, expected_version):
    """Boundaries are staggered, so one date cannot mask an off-by-one."""
    assert resolver.resolve(rule_id, day).version == expected_version


def test_one_date_resolves_a_mix_of_versions(resolver):
    """20 Sep 2026 sits between two different boundaries: advance-days has
    already flipped to v2 (01 Sep) but the deposit has not (15 Oct). A single
    date therefore exercises different versions of different rules, which is
    the whole point of staggering them."""
    day = date(2026, 9, 20)
    assert resolver.resolve("clubhouse.max_advance_days", day).version == 2
    assert resolver.resolve("clubhouse.security_deposit", day).version == 1
    assert resolver.resolve("clubhouse.cancellation_fee", day).version == 1
    assert resolver.resolve("dues.late_fee_pct", day).version == 1


# ------------------------------------------------------------- failure modes
def test_date_before_any_version_raises_not_defaults(resolver):
    """Silently falling back to the newest rule is the bug we are preventing."""
    with pytest.raises(RuleNotEffective):
        resolver.resolve("clubhouse.cancellation_fee", date(2025, 6, 1))


def test_unknown_rule_raises(resolver):
    with pytest.raises(RuleNotEffective):
        resolver.resolve("clubhouse.nonexistent", date(2026, 11, 1))


def test_passing_a_string_instead_of_a_date_is_rejected(resolver):
    with pytest.raises(TypeError):
        resolver.resolve("clubhouse.cancellation_fee", "2026-11-01")


# ------------------------------------------------------------ the invariants
def test_seeded_timeline_is_healthy(resolver):
    assert resolver.validate_timeline() == []


def test_overlap_is_detected(resolver):
    resolver.conn.execute(
        "UPDATE rule_version SET effective_to = '2026-12-01' "
        "WHERE rule_id = 'clubhouse.cancellation_fee' AND version = 1"
    )
    problems = resolver.validate_timeline()
    assert any("overlaps" in p for p in problems)
    with pytest.raises(RuleTimelineError):
        resolver.assert_healthy()


def test_gap_is_detected(resolver):
    resolver.conn.execute(
        "UPDATE rule_version SET effective_to = '2026-10-01' "
        "WHERE rule_id = 'clubhouse.cancellation_fee' AND version = 1"
    )
    assert any("gap" in p for p in resolver.validate_timeline())


def test_non_open_ended_newest_version_is_detected(resolver):
    resolver.conn.execute(
        "UPDATE rule_version SET effective_to = '2027-01-01' "
        "WHERE rule_id = 'clubhouse.cancellation_fee' AND version = 2"
    )
    assert any("open-ended" in p for p in resolver.validate_timeline())


# -------------------------------------------------------------- user-facing
def test_explain_names_the_version_and_date(resolver):
    text = resolver.explain("clubhouse.cancellation_fee", date(2026, 11, 5))
    assert "50%" in text and "v2" in text and "01 Nov 2026" in text


def test_runtime_overlap_refuses_resolution(resolver):
    # A policy administrator can edit the timeline after a session started.
    resolver.conn.execute("UPDATE rule_version SET effective_to='2026-12-01' WHERE rule_id='clubhouse.cancellation_fee' AND version=1")
    with pytest.raises(RuleTimelineError):
        resolver.resolve('clubhouse.cancellation_fee', date(2026,11,5))
