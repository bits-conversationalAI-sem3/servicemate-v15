"""End-to-end tests: memory across sessions, restart, privacy, safety."""

from __future__ import annotations

from datetime import date

import pytest

import servicemate.tools.clubhouse  # noqa: F401
import servicemate.tools.service  # noqa: F401
from servicemate.conversation import ConversationManager, Route
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.llm.client import LLMClient
from servicemate.memory.long_term import LongTermMemory
from servicemate.memory.state import ConversationState, PendingAction
from servicemate.obs.logger import RunLogger, read_log, redact


@pytest.fixture
def env(tmp_path):
    conn = init_db(tmp_path / "t.db", fresh=True)
    seed(conn)
    logger = RunLogger(tmp_path / "run.jsonl", session_id="S-1", run_id="r1")
    client = LLMClient(provider="stub", model="stub")
    return conn, logger, client, tmp_path


def manager(env, resident="R-101", on=date(2026, 11, 5), session="S-1", **kw):
    conn, logger, client, _ = env
    return ConversationManager(conn, resident, on, client=client, logger=logger,
                               session_id=session, planner_kind="scripted", **kw)


# ------------------------------------------------------------------ safety
def test_out_of_scope_is_refused(env):
    m = manager(env)
    r = m.handle("What is the capital of France?")
    assert r.route is Route.DIRECT
    assert "only help with" in r.reply
    assert r.committed is False


def test_booking_asks_before_committing(env):
    m = manager(env)
    r = m.handle("Book the clubhouse on 2026-11-20")
    assert r.committed is False
    assert "Shall I" in r.reply
    assert m.state.pending_confirmation is not None


def test_decline_changes_nothing(env):
    m = manager(env)
    m.handle("Book the clubhouse on 2026-11-20")
    r = m.handle("no, leave it")
    assert r.committed is False
    assert m.state.pending_confirmation is None
    conn = env[0]
    assert conn.execute("SELECT COUNT(*) AS n FROM booking").fetchone()["n"] == 0


def test_confirm_commits_and_says_so(env):
    m = manager(env)
    m.handle("Book the clubhouse on 2026-11-20")
    r = m.handle("yes go ahead")
    assert r.committed is True
    assert "Booked" in r.reply
    conn = env[0]
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM booking WHERE status='CONFIRMED'"
    ).fetchone()["n"] == 1


# --------------------------------------------------------------- restart
def test_pending_confirmation_survives_restart(env):
    conn, logger, client, _ = env
    m = manager(env, session="S-restart")
    m.handle("Book the clubhouse on 2026-11-20")
    assert m.state.pending_confirmation is not None

    # simulate a fresh process: brand new manager, same session id
    m2 = manager(env, session="S-restart")
    assert m2.state.pending_confirmation is not None
    assert m2.state.pending_confirmation.tool == "book_clubhouse"
    r = m2.handle("yes")
    assert r.committed is True


def test_state_round_trips_through_json():
    s = ConversationState("S-9", "R-101", date(2026, 11, 5))
    s.add_turn("user", "hello")
    s.pending_confirmation = PendingAction("book_clubhouse", {"date": "x"}, "ok?")
    back = ConversationState.restore(s.to_json())
    assert back.session_date == date(2026, 11, 5)
    assert back.pending_confirmation.tool == "book_clubhouse"
    assert back.turns[0].text == "hello"


# ---------------------------------------------------------------- memory
def test_three_sessions_on_three_dates(env):
    """The core returning-resident requirement: notes written in earlier
    sessions, on earlier dates, are retrievable in a later one."""
    conn, logger, client, _ = env
    mem = LongTermMemory(conn, "R-101")
    for day, note in [("2026-09-10", "booked clubhouse morning slot"),
                      ("2026-10-12", "asked about maintenance dues"),
                      ("2026-11-05", "cancelled a booking")]:
        mem.add_episode(f"S-{day}", day, note)

    assert "morning" in mem.recall("clubhouse morning", k=3)[0].summary
    assert "dues" in mem.recall("maintenance dues", k=3)[0].summary
    assert len(mem.recall("booking", k=3)) >= 1


def test_tfidf_does_not_stem_which_is_its_known_weakness(env):
    """Documents the limitation that motivates the embedding alternative.

    'booking' does not match 'booked', so the lexical retriever ranks an
    exact token match above a semantically closer episode. This is the
    trade-off reported in Task 4(c), not a defect to hide.
    """
    mem = LongTermMemory(env[0], "R-101")
    mem.add_episode("S-1", "2026-09-10", "booked clubhouse morning slot")
    mem.add_episode("S-2", "2026-11-05", "cancelled a booking")
    top = mem.recall("clubhouse booking", k=2)[0]
    assert top.summary == "cancelled a booking"


def test_changed_fact_supersedes_rather_than_overwrites(env):
    conn = env[0]
    mem = LongTermMemory(conn, "R-101")
    mem.save_fact("preferred_slot", "morning", consented=True)
    mem.save_fact("preferred_slot", "evening", consented=True)
    live = mem.facts()
    assert len(live) == 1 and live[0].value == "evening"
    total = conn.execute("SELECT COUNT(*) AS n FROM memory_fact").fetchone()["n"]
    assert total == 2, "the old value is retained as superseded history"


def test_forget_removes_fact_and_related_episodes(env):
    conn = env[0]
    mem = LongTermMemory(conn, "R-101")
    mem.save_fact("preferred_slot", "evening", consented=True)
    mem.add_episode("S-1", "2026-11-05", "resident set preferred_slot to evening")
    removed = mem.forget("preferred_slot")
    assert removed >= 2
    assert mem.facts() == []
    assert mem.recall("preferred slot", k=3) == []


def test_unconsented_facts_are_not_surfaced(env):
    mem = LongTermMemory(env[0], "R-101")
    mem.save_fact("phone_pref", "whatsapp", consented=False)
    assert mem.facts() == []
    assert mem.as_prompt_block() == ""


def test_memory_is_isolated_between_residents(env):
    conn = env[0]
    LongTermMemory(conn, "R-101").save_fact("preferred_slot", "evening", consented=True)
    assert LongTermMemory(conn, "R-102").facts() == []


def test_memory_query_is_truthful(env):
    m = manager(env)
    assert "nothing saved" in m.handle("what do you remember about me?").reply.lower()
    m.memory.save_fact("preferred_slot", "evening", consented=True)
    assert "evening" in m.handle("what do you remember about me?").reply


# --------------------------------------------------------------- privacy
def test_redaction_strips_personal_details():
    out = redact({"note": "call +91-90000-10001 at A-402 or a@b.com"})
    assert "[PHONE]" in out["note"]
    assert "[FLAT]" in out["note"]
    assert "[EMAIL]" in out["note"]


def test_log_has_no_phone_numbers(env):
    conn, logger, client, tmp = env
    m = manager(env)
    m.handle("my number is +91-90000-10001, book 2026-11-20")
    raw = (tmp / "run.jsonl").read_text()
    assert "90000-10001" not in raw


# ------------------------------------------------------------- the log
def test_every_turn_is_logged(env):
    conn, logger, client, tmp = env
    m = manager(env)
    m.handle("what are my dues?")
    events = {e["event"] for e in read_log(tmp / "run.jsonl")}
    assert {"user_turn", "llm_call", "budget", "assistant_turn"} <= events


def test_budget_records_what_it_cut(env):
    conn, logger, client, tmp = env
    m = manager(env, budget_limit=700)
    for i in range(4):
        m.handle(f"what are my dues? ({i})")
    budgets = [e for e in read_log(tmp / "run.jsonl") if e["event"] == "budget"]
    assert budgets
    assert any(b["cut"] for b in budgets), "a tight budget must drop something"
