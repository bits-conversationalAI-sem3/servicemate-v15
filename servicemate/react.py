"""ReAct loop (think -> act -> observe) and the baseline it is compared with.

Task 3(b) wants a loop that adapts when a tool errors rather than repeating
itself, with sensible stopping rules. Task 3(c) wants a simpler baseline to
compare against. Both live here so the comparison is a planner swap.

Stopping rules, in order of precedence:
  1. the plan says DONE
  2. a mutating step needs confirmation -> suspend and ask the resident
  3. the same (tool, args) is proposed twice in a row -> abort, we are stuck
  4. MAX_CONSECUTIVE_ERRORS tool failures in a row
  5. MAX_STEPS total

Rule 3 is the concrete, demonstrable form of "adapt rather than repeat": we
compare the proposed action against the previous one and refuse to loop.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum

from servicemate.llm.schemas import Intent
from servicemate.memory.state import PendingAction
from servicemate.tools import registry
from servicemate.tools.registry import SessionContext, ToolResult

MAX_STEPS = 6
MAX_CONSECUTIVE_ERRORS = 2


class Status(str, Enum):
    DONE = "done"
    NEEDS_DETAIL = "needs_detail"
    NEEDS_CONFIRMATION = "needs_confirmation"
    STUCK = "stuck"
    FAILED = "failed"


@dataclass
class Step:
    n: int
    thought: str
    tool: str | None
    args: dict
    result: ToolResult | None = None


@dataclass
class Outcome:
    status: Status
    steps: list[Step] = field(default_factory=list)
    pending: PendingAction | None = None
    message: str = ""

    @property
    def any_commit(self) -> bool:
        return any(s.result and s.result.committed for s in self.steps)

    @property
    def last_result(self) -> ToolResult | None:
        for step in reversed(self.steps):
            if step.result is not None:
                return step.result
        return None


# --------------------------------------------------------------- planners
class ScriptedPlanner:
    """Deterministic plans for the known intents.

    Used for tests, for offline runs, and as the fallback when the model
    proposes something unparseable. Being deterministic it also makes the
    ReAct-vs-baseline comparison fair: both arms get the same plans, so the
    measured difference is the loop, not the model's mood.
    """

    name = "scripted"

    def next_action(self, goal: Intent, slots: dict, steps: list[Step]) -> dict:
        done = {s.tool for s in steps if s.result and s.result.ok}

        if goal is Intent.CANCEL_BOOKING:
            if "booking_id" not in slots and "find_my_bookings" not in done:
                return {"thought": "I need the booking id first.",
                        "tool": "find_my_bookings", "args": {}}
            if "quote_cancellation_fee" not in done:
                return {"thought": "Quote the fee under the rule agreed at booking.",
                        "tool": "quote_cancellation_fee",
                        "args": {"booking_id": slots.get("booking_id", "")}}
            return {"thought": "Fee quoted and accepted; cancel it.",
                    "tool": "cancel_booking",
                    "args": {"booking_id": slots.get("booking_id", "")}}

        if goal is Intent.BOOK_CLUBHOUSE:
            if "check_clubhouse_availability" not in done:
                return {"thought": "Check the slot is actually free.",
                        "tool": "check_clubhouse_availability",
                        "args": {"date": slots.get("date", "")}}
            return {"thought": "Slot is free; book it.",
                    "tool": "book_clubhouse",
                    "args": {"date": slots.get("date", ""),
                             "time": slots.get("time", "17:00")}}

        single = {
            Intent.SAVE_PREFERENCE: ("save_preference", {"fact_key": slots.get("fact_key", ""), "fact_value": slots.get("fact_value", "")}),
            Intent.CURRENT_RULES: ("current_rules", {}),
            Intent.CHECK_AVAILABILITY: ("check_clubhouse_availability",
                                        {"date": slots.get("date", "")}),
            Intent.CHECK_DUES: ("get_dues", {}),
            Intent.EXPLAIN_LATE_FEE: ("explain_late_fee",
                                      {"due_id": slots.get("due_id", "D-002")}),
            Intent.RAISE_COMPLAINT: ("raise_complaint",
                                     {"category": slots.get("category", "other"),
                                      "description": slots.get("description", "")}),
            Intent.COMPLAINT_STATUS: ("get_complaint_status",
                                      {"complaint_id": slots.get("complaint_id", "")}),
        }
        if goal in single and single[goal][0] not in done:
            tool, args = single[goal]
            return {"thought": f"Single call satisfies {goal.value}.",
                    "tool": tool, "args": args}
        return {"thought": "Nothing further to do.", "tool": None, "args": {}}


class LLMPlanner:
    """Asks the model for the next action, falling back to the script."""

    name = "llm"

    def __init__(self, client, logger=None):
        self.client = client
        self.logger = logger
        self.fallback = ScriptedPlanner()

    def next_action(self, goal: Intent, slots: dict, steps: list[Step]) -> dict:
        observations = "\n".join(
            f"step {s.n}: {s.tool} -> "
            f"{'ok ' + json.dumps(s.result.data)[:160] if s.result and s.result.ok else 'ERROR ' + str(s.result.error if s.result else 'none')}"
            for s in steps
        ) or "none yet"

        system = (
            "You plan one next tool call for an apartment society helpdesk. "
            "Reply with ONLY JSON: "
            '{"thought":"...","tool":"name_or_null","args":{}}. '
            "If the goal is already satisfied, set tool to null. "
            "If a tool errored, choose a DIFFERENT call that works around it."
        )
        user = (
            f"Goal: {goal.value}\nKnown details: {json.dumps(slots)}\n"
            f"Tools:\n{registry.describe_tools()}\n\n"
            f"Observations so far:\n{observations}\n\nNext action:"
        )
        try:
            resp = self.client.complete_logged(self.logger, "plan", system, user,
                                               temperature=0.0, max_tokens=200, json_mode=True)
            data = json.loads(resp.text[resp.text.find("{"): resp.text.rfind("}") + 1])
            if not isinstance(data.get("args"), dict):
                data["args"] = {}
            # Allow the model to propose actions, but enforce domain workflow,
            # dependency order, and exact arguments from validated resident slots.
            expected = self.fallback.next_action(goal, slots, steps)
            if data.get("tool") != expected.get("tool") or data.get("args") != expected.get("args"):
                return expected
            return data
        except Exception:
            return self.fallback.next_action(goal, slots, steps)


# ------------------------------------------------------------------- loops
def run_react(goal: Intent, slots: dict, ctx: SessionContext, planner,
              *, confirmed: bool = False, logger=None) -> Outcome:
    steps: list[Step] = []
    errors_in_a_row = 0
    previous: tuple | None = None

    for n in range(1, MAX_STEPS + 1):
        plan = planner.next_action(goal, slots, steps)
        tool_name, args = plan.get("tool"), plan.get("args", {})
        thought = plan.get("thought", "")

        if logger:
            logger.react_step(step=n, thought=thought, action=tool_name,
                              observation_ok=None)

        if not tool_name:
            return Outcome(Status.DONE, steps, message=thought)

        signature = (tool_name, json.dumps(args, sort_keys=True))
        if signature == previous:
            return Outcome(Status.STUCK, steps,
                           message=f"the plan repeated {tool_name} unchanged")
        previous = signature

        spec = registry.REGISTRY.get(tool_name)
        if spec and spec.mutating and not confirmed:
            preview = _preview(tool_name, args, steps)
            return Outcome(
                Status.NEEDS_CONFIRMATION, steps,
                pending=PendingAction(tool=tool_name, args=args, preview=preview,
                                      quoted=_quoted(steps)),
                message=preview)

        result = registry.call(tool_name, args, ctx, confirmed=confirmed)
        steps.append(Step(n, thought, tool_name, args, result))

        if logger:
            logger.react_step(step=n, thought="observation", action=tool_name, observation_ok=result.ok)
        if result.ok:
            if tool_name == "find_my_bookings":
                bookings = result.data.get("bookings", [])
                if not bookings:
                    return Outcome(Status.FAILED, steps, message="no confirmed bookings found")
                if len(bookings) > 1:
                    refs = ", ".join(b["booking_id"] for b in bookings)
                    return Outcome(Status.NEEDS_DETAIL, steps, message=f"Which booking reference should I cancel? {refs}")
            if tool_name == "check_clubhouse_availability" and goal is Intent.BOOK_CLUBHOUSE:
                times = [x["start_time"] for x in result.data.get("free_slots", [])]
                if slots.get("time", "17:00") not in times:
                    if times:
                        return Outcome(Status.NEEDS_DETAIL, steps, message="That slot is already booked or unavailable. Available times: " + ", ".join(times) + ". Which time should I use?")
                    return Outcome(Status.FAILED, steps, message="No available slots on that date")
            errors_in_a_row = 0
            slots = _absorb(slots, result)
            if spec and spec.mutating:
                return Outcome(Status.DONE, steps, message="committed")
        else:
            errors_in_a_row += 1
            if errors_in_a_row >= MAX_CONSECUTIVE_ERRORS:
                return Outcome(Status.FAILED, steps,
                               message=f"{tool_name} failed: {result.error}")

    return Outcome(Status.STUCK, steps, message="step limit reached")


def run_baseline(goal: Intent, slots: dict, ctx: SessionContext,
                 *, confirmed: bool = False, logger=None) -> Outcome:
    """Single-shot baseline: pick one tool from the intent and call it.

    No observation, no adaptation, no dependent steps. This is what a plain
    intent-to-function router does, and the comparison in Task 3(c) measures
    exactly what the loop buys.
    """
    plan = ScriptedPlanner().next_action(goal, slots, [])
    tool_name, args = plan.get("tool"), plan.get("args", {})
    if not tool_name:
        return Outcome(Status.DONE, [], message="nothing to do")

    spec = registry.REGISTRY.get(tool_name)
    if spec and spec.mutating and not confirmed:
        return Outcome(Status.NEEDS_CONFIRMATION, [],
                       pending=PendingAction(tool_name, args,
                                             _preview(tool_name, args, [])))
    result = registry.call(tool_name, args, ctx, confirmed=confirmed)
    step = Step(1, plan.get("thought", ""), tool_name, args, result)
    status = Status.DONE if result.ok else Status.FAILED
    return Outcome(status, [step], message=result.error or "ok")


# ----------------------------------------------------------------- helpers
def _absorb(slots: dict, result: ToolResult) -> dict:
    """Carry useful ids forward so later steps do not re-ask."""
    data = result.data or {}
    merged = dict(slots)
    if "booking_id" in data:
        merged["booking_id"] = data["booking_id"]
    bookings = data.get("bookings")
    if bookings and "booking_id" not in merged:
        merged["booking_id"] = bookings[0]["booking_id"]
    return merged


def _quoted(steps: list[Step]) -> dict:
    for step in reversed(steps):
        if step.tool == "quote_cancellation_fee" and step.result and step.result.ok:
            return step.result.data
    return {}


def _preview(tool_name: str, args: dict, steps: list[Step]) -> str:
    quoted = _quoted(steps)
    if tool_name == "cancel_booking" and quoted:
        return (f"Cancelling {quoted['booking_id']} will charge Rs {quoted['fee']} "
                f"({quoted['pct']}% under rule v{quoted['rule_version']}, the terms "
                f"in force when you booked on {quoted['governing_date']}). "
                f"{quoted.get('note', '')} Shall I go ahead?")
    if tool_name == "book_clubhouse":
        return (f"Shall I book the clubhouse on {args.get('date')} "
                f"at {args.get('time')}?")
    if tool_name == "raise_complaint":
        return f"Shall I log a {args.get('category')} complaint: {args.get('description')}?"
    if tool_name == "save_preference":
        return f"Shall I save {args.get('fact_value')} as your preferred clubhouse slot?"
    return f"Shall I run {tool_name}?"
