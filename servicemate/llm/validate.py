"""Parse, validate and repair model output.

Three layers, cheapest first:

  1. extract   pull JSON out of prose or code fences
  2. schema    Pydantic - shape, types, enum membership
  3. business  domain rules Pydantic cannot express (dates parse, IDs exist)

Anything that fails produces a machine-readable reason, which is fed back to
the model in a repair prompt. We retry once, then fall back to a safe
clarifying question rather than guessing - guessing is how a helpdesk bot
ends up claiming a booking it never made.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime

from pydantic import ValidationError

from servicemate.llm.schemas import Intent, TurnUnderstanding

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_OBJECT = re.compile(r"\{.*\}", re.S)


@dataclass
class ParseOutcome:
    ok: bool
    understanding: TurnUnderstanding | None
    error: str | None
    stage: str  # extract | schema | business | ok
    repaired: bool = False


def extract_json(raw: str) -> str | None:
    """Models wrap JSON in prose or fences despite instructions. Dig it out."""
    if not raw:
        return None
    if m := _FENCE.search(raw):
        return m.group(1).strip()
    if m := _OBJECT.search(raw):
        return m.group(0).strip()
    return None


def _business_checks(u: TurnUnderstanding, session_date: date) -> list[str]:
    """Domain rules the schema cannot express."""
    problems: list[str] = []

    if raw := u.slots.get("date"):
        try:
            datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            problems.append(f"slots.date {raw!r} is not an ISO date (YYYY-MM-DD)")
        # A past date is NOT rejected here. Asking about a past date is a
        # perfectly normal thing to say, and the tool refuses it with a
        # specific, quotable reason. Enforcing it at both layers would mean
        # the resident gets "I did not follow that" instead of "that date has
        # passed". Understanding extracts; tools enforce business rules.

    if raw := u.slots.get("booking_id"):
        if not re.fullmatch(r"BK-\d+", raw):
            problems.append(f"slots.booking_id {raw!r} must look like 'BK-123'")


    if u.is_mutating and u.confidence < 0.3:
        problems.append(
            f"confidence {u.confidence} is too low to attempt a data change"
        )
    return problems


def parse_turn(raw: str, session_date: date) -> ParseOutcome:
    blob = extract_json(raw)
    if blob is None:
        return ParseOutcome(False, None, "no JSON object found in the reply", "extract")

    try:
        data = json.loads(blob)
    except json.JSONDecodeError as exc:
        return ParseOutcome(False, None, f"invalid JSON: {exc}", "extract")

    try:
        understanding = TurnUnderstanding.model_validate(data)
    except ValidationError as exc:
        reasons = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        return ParseOutcome(False, None, reasons, "schema")

    if problems := _business_checks(understanding, session_date):
        return ParseOutcome(False, None, "; ".join(problems), "business")

    return ParseOutcome(True, understanding, None, "ok")


def repair_prompt(original_user: str, bad_output: str, error: str) -> str:
    """Tell the model exactly what was wrong. Vague retries waste tokens."""
    return (
        f"Your previous reply was rejected.\n"
        f"Reason: {error}\n\n"
        f"Your reply was:\n{bad_output[:500]}\n\n"
        f"The user said: {original_user}\n\n"
        f"Reply again with ONLY a valid JSON object that fixes the problem. "
        f"No prose, no code fences."
    )
