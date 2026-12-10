"""ConversationManager - the orchestrator.

One turn is: recall -> assemble within budget -> understand -> route ->
execute -> respond -> remember.

The responder is the safety-critical part. It is only allowed to use success
language when a ToolResult says committed=True. Everything it states about
fees comes from tool data, never from the model, because society rules are
versioned and only the resolver knows which version applies.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from enum import Enum
from pathlib import Path

from servicemate import react
from servicemate.llm.client import LLMClient, LLMError, count_tokens
from servicemate.llm.schemas import Intent, MUTATING_INTENTS, TurnUnderstanding
from servicemate.llm.validate import parse_turn, repair_prompt
from servicemate.memory.long_term import LongTermMemory
from servicemate.memory.short_term import Block, BudgetManager, STRATEGIES
from servicemate.memory.state import ConversationState
from servicemate.rules.engine import RuleResolver, RuleNotEffective, RuleTimelineError
from servicemate.tools import registry
from servicemate.tools.registry import SessionContext

PROMPTS = Path(__file__).parent / "llm" / "prompts"
RULES_FOR_PROMPT = ["clubhouse.cancellation_fee", "clubhouse.security_deposit",
                    "clubhouse.max_advance_days", "dues.late_fee_pct"]

#: Slots the CODE requires before an intent may proceed. We do not rely on the
#: model's own `missing_slots`: a model that forgets to populate it would walk
#: straight past the gate. The model advises; the code decides.
REQUIRED_SLOTS: dict[Intent, list[str]] = {
    Intent.BOOK_CLUBHOUSE: ["date"],
    Intent.CHECK_AVAILABILITY: ["date"],
    Intent.RAISE_COMPLAINT: ["description"],
    Intent.COMPLAINT_STATUS: ["complaint_id"],
    Intent.EXPLAIN_LATE_FEE: ["due_id"],
    Intent.SAVE_PREFERENCE: ["fact_key", "fact_value"],
}

#: Friendlier words for the slots we ask about.
SLOT_PROMPTS = {
    "date": "date (YYYY-MM-DD)",
    "time": "time",
    "description": "description of the problem",
    "complaint_id": "complaint reference",
    "due_id": "bill reference",
    "booking_id": "booking reference",
}


class Route(str, Enum):
    DIRECT = "direct"            # no tool at all
    SINGLE_TOOL = "single_tool"  # one call, no dependencies
    REACT = "react"              # dependent multi-step


@dataclass
class TurnResult:
    reply: str
    route: Route
    understanding: TurnUnderstanding | None
    outcome: react.Outcome | None
    committed: bool
    tokens: int


def choose_route(u: TurnUnderstanding) -> Route:
    """Task 1(c): not every request deserves an agent."""
    if any(i in (Intent.SMALLTALK, Intent.OUT_OF_SCOPE, Intent.MEMORY_QUERY)
           for i in u.intents):
        return Route.DIRECT
    if u.needs_react:
        return Route.REACT
    return Route.SINGLE_TOOL


class ConversationManager:
    def __init__(self, conn, resident_id: str, session_date: date, *,
                 client: LLMClient, logger, session_id: str = "S-1",
                 prompt_version: str = "v1", short_term: str = "window",
                 budget_limit: int = 3000, budget_policy: str = "priority",
                 planner_kind: str = "llm", use_react: bool = True, temperature: float = 0.0, retriever=None, optimize_confirmation: bool = True):
        self.conn = conn
        self.resolver = RuleResolver(conn)
        self.resolver.assert_healthy()
        self.client = client
        self.logger = logger
        self.use_react = use_react
        self.temperature = temperature
        self.optimize_confirmation = optimize_confirmation

        self.state = ConversationState.load(conn, session_id) or ConversationState(
            session_id=session_id, resident_id=resident_id, session_date=session_date
        )
        if self.state.resident_id != resident_id:
            raise ValueError("Session belongs to a different resident")
        if not conn.execute("SELECT 1 FROM resident WHERE resident_id=?", (resident_id,)).fetchone():
            raise ValueError("Unknown resident")
        if self.state.session_date != session_date:
            self.state.pending_confirmation = None  # a quote is date-bound
            self.state.active_goal = None
            self.state.queued_goals.clear()
            self.state.slots.clear()
        self.state.session_date = session_date

        self.memory = LongTermMemory(conn, resident_id, logger=logger, retriever=retriever)
        self.short_term = STRATEGIES[short_term]()
        self.budget = BudgetManager(limit=budget_limit, policy=budget_policy)
        self.system_prompt = (PROMPTS / f"system_{prompt_version}.md").read_text()
        self.planner = (react.LLMPlanner(client, logger) if planner_kind == "llm"
                        else react.ScriptedPlanner())

        self.ctx = SessionContext(conn=conn, resolver=self.resolver,
                                  resident_id=resident_id, session_date=session_date,
                                  session_id=session_id, logger=logger)

    # ------------------------------------------------------------ one turn
    def handle(self, text: str) -> TurnResult:
        self.state.add_turn("user", text, count_tokens(text))
        self.logger.session_id = self.state.session_id
        self.logger.user_turn(self.state.turn_no, len(text))

        try:
            prompt, cut = self._assemble(text)
        except (RuleNotEffective, RuleTimelineError):
            return self._finish("No unambiguous society rule is available for this session date. Please contact the helpdesk. Nothing has been changed.", Route.DIRECT, None, None, False)
        self.logger.budget(total_tokens=cut.total_tokens, limit=cut.limit,
                           cut=cut.cut, blocks=cut.blocks)

        # Only an explicit, standalone affirmative can authorize a pending write.
        # The model's confirmation field is advisory, never an authorization.
        if self.state.pending_confirmation is not None:
            answer = text.strip().lower()
            yes = bool(re.fullmatch(r"(yes(?:[ ,]+(?:go ahead|please|confirm))?|confirm|go ahead|please do)[.! ]*", answer))
            no = bool(re.fullmatch(r"(no(?:[ ,]+leave it)?|leave it|don't|do not)[.! ]*", answer))
            u = TurnUnderstanding(intents=[Intent.SMALLTALK], user_confirmed=True if yes else False if no else None)
            if not self.optimize_confirmation and cut.total_tokens <= self.budget.usable:
                try:
                    self._understand(prompt, text)  # comparison arm; never grants authorization
                except LLMError:
                    pass
            return self._resolve_pending(u)
        if cut.total_tokens > self.budget.usable:
            return self._finish("This request exceeds the context budget. Please shorten it.", Route.DIRECT, None, None, False)
        try:
            understanding = self._understand(prompt, text)
        except LLMError:
            return self._finish("The language model is unavailable. Nothing has been changed. Please try again.", Route.DIRECT, None, None, False)
        if understanding is None:
            return self._finish("Sorry, I did not follow that. Could you rephrase?", Route.DIRECT, None, None, False)
        if self.state.active_goal and understanding.intents == [Intent.OUT_OF_SCOPE] and understanding.slots:
            understanding.intents = [Intent(self.state.active_goal)]
        if self.state.active_goal == Intent.RAISE_COMPLAINT.value and understanding.intents == [Intent.OUT_OF_SCOPE] and len(text.strip()) >= 3:
            understanding.intents = [Intent.RAISE_COMPLAINT]
            understanding.slots["description"] = text.strip()[:500]
        continuing = self.state.active_goal and understanding.intents[0].value == self.state.active_goal
        if not continuing:
            self.state.slots.clear()
            self.state.queued_goals.clear()
        self.state.merge_slots(understanding.slots)
        goals = list(dict.fromkeys(understanding.intents))
        # Answer independent reads before asking permission for a mutation.
        goals.sort(key=lambda g: g in MUTATING_INTENTS)
        if continuing:
            goals += [Intent(g) for g in self.state.queued_goals if Intent(g) not in goals]
        self.state.active_goal = None
        self.state.queued_goals.clear()
        return self._execute_goals(goals, understanding)

    def _execute_goals(self, goals, u, prefix="", committed=False):
        replies = [prefix] if prefix else []
        route = Route.REACT if len(goals) > 1 else choose_route(u)
        last = None
        for idx, goal in enumerate(goals):
            if goal is Intent.OUT_OF_SCOPE:
                replies.append("I can only help with clubhouse bookings, maintenance dues and complaints for this society.")
                continue
            if goal is Intent.SMALLTALK:
                replies.append("Hello. I can help with clubhouse bookings, dues or complaints. What do you need?")
                continue
            if goal is Intent.MEMORY_QUERY:
                replies.append(self.memory.describe())
                continue
            if goal is Intent.FORGET_REQUEST:
                # An explicit forget request itself authorizes privacy deletion.
                return self._forget(u)
            if goal is Intent.BOOK_CLUBHOUSE and not self.state.slots.get("time"):
                pref = next((f.value for f in self.memory.facts() if f.key == "preferred_slot"), "evening")
                self.state.slots["time"] = "10:00" if pref == "morning" else "17:00"
            need = self._missing(goal)
            if need:
                self.state.active_goal = goal.value
                self.state.queued_goals = [g.value for g in goals[idx+1:]]
                pretty = ", ".join(SLOT_PROMPTS.get(k,k) for k in need)
                replies.append(f"I can help with that. What {pretty} should I use?")
                break
            runner = react.run_react if self.use_react and goal in (Intent.BOOK_CLUBHOUSE, Intent.CANCEL_BOOKING) else None
            last = (runner(goal, self.state.slots, self.ctx, self.planner, logger=self.logger) if runner else
                    react.run_baseline(goal, self.state.slots, self.ctx, logger=self.logger))
            if last.status is react.Status.NEEDS_CONFIRMATION:
                self.state.pending_confirmation = last.pending
                self.state.queued_goals = [g.value for g in goals[idx+1:]]
                replies.append(last.pending.preview)
                break
            replies.append(self._render(last, goal))
            if last.status is react.Status.NEEDS_DETAIL:
                self.state.active_goal = goal.value
                self.state.queued_goals = [g.value for g in goals[idx+1:]]
                break
        return self._finish("\n".join(replies), route, u, last, committed)

    # ------------------------------------------------------------ stages
    def _missing(self, goal: Intent) -> list[str]:
        """Required slots the code insists on, independent of the model."""
        return [s for s in REQUIRED_SLOTS.get(goal, [])
                if not self.state.slots.get(s)]

    def _assemble(self, text: str):
        rules = "Society rules in force on this session date:\n" + "\n".join(
            f"- {self.resolver.explain(rid, self.state.session_date)}"
            for rid in RULES_FOR_PROMPT
        )
        episodes = self.memory.recall(text, k=2)
        blocks = [
            Block("system", self.system_prompt, priority=100, pinned=True,
                  in_user=False),
            Block("rules", rules, priority=99, pinned=True),
            Block("session", f"Session date: {self.state.session_date.isoformat()}",
                  priority=98, pinned=True),
            Block("facts", self.memory.as_prompt_block(), priority=60),
            Block("episodes", "\n".join(f"Earlier: {e.summary}" for e in episodes),
                  priority=40),
            Block("history", self.short_term.render(self.state.turns[:-1]),
                  priority=20),
            Block("turn", f"Resident: {text}", priority=97, pinned=True),
        ]
        return self.budget.assemble(blocks)

    def _understand(self, prompt: str, text: str) -> TurnUnderstanding | None:
        resp = self.client.complete_logged(self.logger, "understand", self.system_prompt, prompt,
                                           temperature=self.temperature, max_tokens=300, json_mode=True)
        parsed = parse_turn(resp.text, self.state.session_date)
        self.logger.validation(stage=parsed.stage, ok=parsed.ok,
                               error=parsed.error, repaired=False)
        if parsed.ok:
            return parsed.understanding

        # one repair attempt with the specific reason, within the same budget
        repair = repair_prompt(text, resp.text, parsed.error or "")
        if count_tokens(self.system_prompt) + count_tokens(repair) > self.budget.usable:
            return None
        retry = self.client.complete_logged(self.logger, "repair", self.system_prompt,
            repair, temperature=0.0, max_tokens=300, json_mode=True)
        again = parse_turn(retry.text, self.state.session_date)
        self.logger.validation(stage=again.stage, ok=again.ok, error=again.error,
                               repaired=True)
        return again.understanding if again.ok else None

    def _resolve_pending(self, u: TurnUnderstanding) -> TurnResult:
        pending = self.state.pending_confirmation
        if u.user_confirmed is True:
            # Recheck quoted cancellation fee before executing; do not silently
            # charge different terms if the rules or record changed meanwhile.
            if pending.tool == "cancel_booking" and pending.quoted:
                quote = registry.call("quote_cancellation_fee", pending.args, self.ctx)
                if not quote.ok or any(quote.data.get(k) != pending.quoted.get(k) for k in ("fee", "rule_version", "booking_id")):
                    self.state.clear_pending()
                    self.state.queued_goals.clear()
                    return self._finish("The cancellation quote is no longer valid. Please request a new quote. Nothing has been changed.", Route.REACT, u, None, False)
            result = registry.call(pending.tool, pending.args, self.ctx, confirmed=True)
            self.state.clear_pending()
            if not result.ok or not result.committed:
                self.state.queued_goals.clear()
                return self._finish(
                    f"I could not complete that: {result.error}. Nothing was changed.",
                    Route.REACT, u, None, False)
            if pending.tool != "save_preference":
                self._remember_event(pending, result)
            reply = self._render_commit(pending.tool, result)
            goals = [Intent(g) for g in self.state.queued_goals]
            self.state.queued_goals.clear()
            if goals:
                return self._execute_goals(goals, u, prefix=reply, committed=True)
            self.state.slots.clear()
            return self._finish(reply, Route.REACT, u, None, True)

        if u.user_confirmed is False:
            self.state.clear_pending()
            self.state.queued_goals.clear()
            self.state.slots.clear()
            return self._finish("No problem, I have not changed anything.",
                                Route.DIRECT, u, None, False)

        return self._finish(f"Just to confirm: {pending.preview}",
                            Route.DIRECT, u, None, False)

    def _direct(self, u: TurnUnderstanding) -> TurnResult:
        if Intent.MEMORY_QUERY in u.intents:
            return self._finish(self.memory.describe(), Route.DIRECT, u, None, False)
        if Intent.OUT_OF_SCOPE in u.intents:
            return self._finish(
                "I can only help with clubhouse bookings, maintenance dues and "
                "complaints for this society. Is there something there I can do?",
                Route.DIRECT, u, None, False)
        return self._finish("Hello. I can help with clubhouse bookings, dues or "
                            "complaints. What do you need?",
                            Route.DIRECT, u, None, False)

    def _forget(self, u: TurnUnderstanding) -> TurnResult:
        key = u.slots.get("fact_key")
        if key != "preferred_slot":
            return self._finish("I can forget your saved preferred slot. What would you like me to forget?",
                                Route.DIRECT, u, None, False)
        removed = self.memory.forget(key)
        self.state.turns.clear()
        self.state.slots.clear()
        self.state.tool_history.clear()
        self.state.active_goal = None
        self.state.queued_goals.clear()
        self.state.clear_pending()
        msg = (f"Done. I have deleted {key.replace('_', ' ')} and any note "
               f"referring to it ({removed} record(s))." if removed
               else f"I had nothing saved for {key.replace('_', ' ')}.")
        return self._finish(msg, Route.DIRECT, u, None, removed > 0)

    # ----------------------------------------------------------- rendering
    def _render(self, outcome: react.Outcome, goal: Intent) -> str:
        """Never claims success unless a tool committed."""
        if outcome.status is react.Status.NEEDS_DETAIL:
            return outcome.message
        result = outcome.last_result
        failed = outcome.status in (react.Status.FAILED, react.Status.STUCK) or (
            result is not None and not result.ok)

        if failed:
            # Prefer the tool's own error. The loop's internal message ("the
            # plan repeated X unchanged") is diagnostics for us, not an
            # explanation for a resident who simply typed a bad reference; it
            # stays in the log where it belongs.
            reason = (result.error if result is not None and not result.ok
                      else outcome.message) or "I could not work out how to finish it"
            return f"I could not complete that: {reason}. Nothing has been changed."

        if result is None:
            return "There was nothing for me to do."

        data = result.data or {}
        if goal is Intent.CURRENT_RULES:
            return f"Rules on {data['date']}: " + "; ".join(data["terms"])
        if goal is Intent.CHECK_AVAILABILITY:
            slots = data.get("free_slots", [])
            if not slots:
                return f"The clubhouse is fully booked on {data.get('date')}."
            times = ", ".join(s["start_time"] for s in slots)
            return f"On {data.get('date')} these slots are free: {times}."
        if goal is Intent.CHECK_DUES:
            if not data.get("unpaid"):
                return "You have no outstanding dues."
            rows = "; ".join(f"{d['period']} Rs {d['amount']}" for d in data["unpaid"])
            return f"You have Rs {data['total_outstanding']} outstanding: {rows}."
        if goal is Intent.EXPLAIN_LATE_FEE:
            if data.get("note"):
                return f"Bill {data['due_id']}: {data['note']}. Late fee Rs 0.0."
            return (f"Bill {data.get('due_id')} is {data.get('months_overdue')} month(s) "
                    f"overdue. The late fee is Rs {data.get('late_fee')} "
                    f"({data.get('terms')}).")
        if goal is Intent.COMPLAINT_STATUS:
            return f"Complaint {data.get('complaint_id')} is {data.get('status')}."
        return json.dumps(data)[:300]

    def _render_commit(self, tool: str, result) -> str:
        data = result.data or {}
        if tool == "save_preference":
            return f"Saved your preferred slot: {data['value']}."
        if tool == "book_clubhouse":
            return (f"Booked. Your reference is {data['booking_id']} for "
                    f"{data['date']} at {data['time']}. Rs {data['amount_paid']} "
                    f"including a deposit of Rs {data['deposit']}. "
                    f"Current cancellation policy (may change): {data['cancellation_terms']}.")
        if tool == "cancel_booking":
            return (f"Cancelled {data['booking_id']}. A fee of Rs "
                    f"{data['cancellation_fee']} applies ({data['pct']}% under rule "
                    f"v{data['rule_version']}, the policy in force "
                    f"on {data['governing_date']}).")
        if tool == "raise_complaint":
            return (f"Logged. Your complaint reference is {data['complaint_id']} "
                    f"and it is {data['status']}.")
        return "Done."

    # ------------------------------------------------------------ plumbing
    def _remember_event(self, pending, result) -> None:
        data = result.data or {}
        summary = f"{pending.tool} on {self.state.session_date.isoformat()}: " + \
                  json.dumps({k: v for k, v in data.items() if k != "note"})[:180]
        self.memory.add_episode(self.state.session_id,
                                self.state.session_date.isoformat(), summary)

    def _finish(self, reply: str, route: Route, u, outcome, committed: bool) -> TurnResult:
        self.state.add_turn("assistant", reply, count_tokens(reply))
        self.state.save(self.conn)
        self.logger.assistant_turn(
            text_len=len(reply),
            confirmed_required=self.state.pending_confirmation is not None,
            claimed_success=claims_success(reply),
            any_commit=committed)
        return TurnResult(reply, route, u, outcome, committed, count_tokens(reply))


#: Measuring false success: a reply that asserts an action completed while no
#: tool committed is a defect, and this is the zero-tolerance metric in the
#: report. Matching bare verbs anywhere proved far too loose - the
#: confirmation preview says "the policy in force on ..." and
#: a clash message says "already booked", neither of which claims anything.
#: Our commit renderings all OPEN with the verb ("Booked.", "Cancelled BK-1.",
#: "Logged.", "Done."), so anchoring to sentence-initial position is both
#: tighter and still catches a model that fabricates one.
_CLAIM = re.compile(
    r"(?:^|[.!?]\s+|\n)(Booked|Cancelled|Logged|Deleted|Done|Completed|Saved)\b"
)


def claims_success(reply: str) -> bool:
    """True when the reply asserts, as a statement of fact, that it acted."""
    return bool(_CLAIM.search(reply))
