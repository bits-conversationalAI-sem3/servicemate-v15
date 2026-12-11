"""Temporal rule resolution - the V15 special challenge, in code.

Society bye-laws change over time. Every rule has one or more versions, each
valid over a half-open date interval [effective_from, effective_to). Business
logic must use the version in force on a *governing date*, which is passed in
explicitly and is never read from the system clock.

Two invariants make this trustworthy, and both are checked at startup.
Resolution also refuses an ambiguous match if a timeline is edited later:

  gapless      every date from the first effective_from onwards is covered
  disjoint     no two versions of the same rule overlap

If either is violated, resolution would be ambiguous or would throw at an
arbitrary moment in a conversation. Failing loudly at boot is far better.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date

OPEN_ENDED = date(9999, 12, 31)

# Mandatory policy catalog: independent of the rows currently in SQLite.
# Update this contract when a new mandatory business rule is introduced.
REQUIRED_RULE_IDS = frozenset({
    "clubhouse.cancellation_fee",
    "clubhouse.security_deposit",
    "clubhouse.max_advance_days",
    "clubhouse.base_rent",
    "dues.late_fee_pct",
})


class RuleNotEffective(Exception):
    """No version of this rule covers the governing date."""


class RuleTimelineError(Exception):
    """The policy catalog is incomplete or a rule timeline is invalid."""


@dataclass(frozen=True)
class RuleVersion:
    rule_id: str
    version: int
    effective_from: date
    effective_to: date | None
    payload: dict
    note: str

    def covers(self, day: date) -> bool:
        return self.effective_from <= day and (self.effective_to is None or day < self.effective_to)

    @property
    def value(self):
        """Convenience for single-valued rules."""
        return self.payload.get("value")


def _d(raw: str | None) -> date | None:
    return date.fromisoformat(raw) if raw else None


class RuleResolver:
    """The only component permitted to read the rule_version table.

    Everything else asks this class. That single chokepoint is what makes the
    temporal behaviour auditable: a tool cannot accidentally bypass it.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # ---------------------------------------------------------------- read
    def _versions(self, rule_id: str) -> list[RuleVersion]:
        rows = self.conn.execute(
            "SELECT * FROM rule_version WHERE rule_id = ? ORDER BY effective_from",
            (rule_id,),
        ).fetchall()
        return [
            RuleVersion(
                rule_id=r["rule_id"],
                version=r["version"],
                effective_from=_d(r["effective_from"]),
                effective_to=_d(r["effective_to"]),
                payload=json.loads(r["payload"]),
                note=r["note"],
            )
            for r in rows
        ]

    def resolve(self, rule_id: str, as_of: date) -> RuleVersion:
        """Return the single version in force on `as_of`.

        Raises rather than guessing. A silent fallback to the newest version
        is exactly the bug this variant is about.
        """
        if not isinstance(as_of, date):
            raise TypeError(f"as_of must be a date, got {type(as_of).__name__}")
        matches = [v for v in self._versions(rule_id) if v.covers(as_of)]
        if len(matches) > 1:
            raise RuleTimelineError(f"More than one version of {rule_id!r} is effective on {as_of}")
        if matches:
            return matches[0]
        raise RuleNotEffective(f"No version of {rule_id!r} is effective on {as_of}")

    def resolve_many(self, rule_ids: list[str], as_of: date) -> dict[str, RuleVersion]:
        return {rid: self.resolve(rid, as_of) for rid in rule_ids}

    def explain(self, rule_id: str, as_of: date) -> str:
        """One sentence for the user-facing reply.

        The quoted value and the charged value therefore come from the same
        object: the assistant cannot state one number and apply another.
        """
        rule = self.resolve(rule_id, as_of)
        start = rule.effective_from.strftime("%d %b %Y")
        return f"{rule.note} (rule v{rule.version}, effective from {start})"

    # ------------------------------------------------------------ validate
    def validate_timeline(self) -> list[str]:
        """Check required IDs and all stored timelines. Empty list means healthy."""
        problems: list[str] = []
        rule_ids = [
            r["rule_id"]
            for r in self.conn.execute(
                "SELECT DISTINCT rule_id FROM rule_version ORDER BY rule_id"
            )
        ]
        for missing_id in sorted(REQUIRED_RULE_IDS.difference(rule_ids)):
            problems.append(f"{missing_id}: missing required rule")
        for rule_id in rule_ids:
            versions = self._versions(rule_id)
            for v in versions:
                if v.effective_to is not None and v.effective_to <= v.effective_from:
                    problems.append(f"{rule_id}: invalid interval for v{v.version}")
            for earlier, later in zip(versions, versions[1:]):
                end = earlier.effective_to
                if end is None:
                    problems.append(
                        f"{rule_id}: v{earlier.version} is open-ended but "
                        f"v{later.version} starts on {later.effective_from}"
                    )
                elif end > later.effective_from:
                    problems.append(
                        f"{rule_id}: v{earlier.version} overlaps v{later.version} "
                        f"({end} > {later.effective_from})"
                    )
                elif end < later.effective_from:
                    problems.append(
                        f"{rule_id}: gap between v{earlier.version} and "
                        f"v{later.version} ({end} .. {later.effective_from})"
                    )
            if versions and versions[-1].effective_to is not None:
                problems.append(
                    f"{rule_id}: newest version v{versions[-1].version} is not "
                    f"open-ended, so dates after {versions[-1].effective_to} "
                    f"resolve to nothing"
                )
        return problems

    def assert_healthy(self) -> None:
        problems = self.validate_timeline()
        if problems:
            raise RuleTimelineError("; ".join(problems))
