"""Narrated walkthrough of everything ServiceMate V15 does.

    python demo.py                 # offline, deterministic
    python demo.py --provider ollama --model llama3.2:3b

Doubles as the script for the Task 8 demo video: the scenarios are ordered
so each one builds on the last, and the three required evidence items
(confirmation before a change, recovery from a failure, memory after a
restart) are scenes 3, 8 and 7.
"""

from __future__ import annotations

import argparse
import tempfile
from uuid import uuid4
from datetime import date
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import servicemate.tools.clubhouse  # noqa: F401  registers tools
import servicemate.tools.service  # noqa: F401
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.conversation import ConversationManager
from servicemate.llm.client import LLMClient
from servicemate.memory.long_term import LongTermMemory
from servicemate.obs.logger import RunLogger
from servicemate.obs.metrics import render, summarise
from servicemate.rules.engine import RuleResolver

DB = Path(tempfile.gettempdir()) / "servicemate_demo.db"
LOG = Path(tempfile.gettempdir()) / "servicemate_demo.jsonl"
console = Console(width=100)

_state = {}


def scene(n: int, title: str, why: str) -> None:
    console.print()
    console.rule(f"[bold cyan]Scene {n}[/bold cyan]  {title}")
    console.print(f"[dim]{why}[/dim]")


def mgr(resident: str, day: date, session: str) -> ConversationManager:
    return ConversationManager(
        _state["conn"], resident, day, client=_state["client"],
        logger=_state["log"], session_id=session, planner_kind=_state["planner"],
        prompt_version="v2",
    )


def say(m: ConversationManager, text: str, *, show_route: bool = True) -> object:
    result = m.handle(text)
    console.print(f"  [bold green]resident[/bold green] > {text}")
    flag = ("[bold red]COMMITTED[/bold red]" if result.committed
            else "[dim]no change[/dim]")
    console.print(f"  [bold blue]ServiceMate[/bold blue] > {result.reply}")
    if show_route:
        console.print(f"  [dim]route={result.route.value}  {flag}[/dim]")
    return result


def bookings(resident: str = "R-101") -> list:
    return _state["conn"].execute(
        "SELECT booking_id, status, booked_on, amount_paid, fee_rule_version, "
        "cancellation_fee FROM booking WHERE resident_id=?", (resident,)
    ).fetchall()


def show_db(label: str) -> None:
    rows = bookings()
    table = Table(title=label, show_edge=False, header_style="bold")
    for col in ("booking", "status", "booked_on", "paid", "rule at booking", "fee charged"):
        table.add_column(col)
    if not rows:
        table.add_row("[dim]-- no rows --[/dim]", "", "", "", "", "")
    for r in rows:
        table.add_row(r["booking_id"], r["status"], r["booked_on"],
                      f"Rs {r['amount_paid']:.0f}", f"v{r['fee_rule_version']}",
                      f"Rs {r['cancellation_fee']:.0f}" if r["cancellation_fee"] else "-")
    console.print(table)


# ---------------------------------------------------------------- scenes
def scene_rules() -> None:
    scene(0, "The versioned bye-laws",
          "Boundaries are staggered, so one date exercises different versions.")
    resolver = _state["resolver"]
    table = Table(show_edge=False, header_style="bold")
    for col in ("rule", "on 20 Sep", "on 20 Oct", "on 05 Nov", "on 05 Dec"):
        table.add_column(col)
    days = [date(2026, 9, 20), date(2026, 10, 20), date(2026, 11, 5), date(2026, 12, 5)]
    for rule_id in ("clubhouse.cancellation_fee", "clubhouse.security_deposit",
                    "clubhouse.max_advance_days", "dues.late_fee_pct"):
        cells = []
        for d in days:
            r = resolver.resolve(rule_id, d)
            value = r.payload.get("pct") or r.payload.get("amount") or r.payload.get("days")
            cells.append(f"v{r.version} ({value})")
        table.add_row(rule_id.split(".", 1)[1], *cells)
    console.print(table)
    problems = resolver.validate_timeline()
    console.print(f"  timeline invariants: "
                  f"{'[green]gapless and non-overlapping[/green]' if not problems else problems}")


def scene_scope() -> None:
    scene(1, "Out of scope is refused", "No tool call, no hallucinated answer.")
    m = mgr("R-101", date(2026, 11, 5), "S-1")
    say(m, "What is the capital of France?")


def scene_missing() -> None:
    scene(2, "A missing detail is asked for, not guessed",
          "The code decides what is required - it does not trust the model to say so.")
    m = mgr("R-101", date(2026, 11, 5), "S-2")
    say(m, "Book the clubhouse")


def scene_decline() -> None:
    scene(3, "Confirmation gate: declining changes nothing",
          "REQUIRED EVIDENCE 1 - nothing is written without explicit consent.")
    m = mgr("R-101", date(2026, 10, 20), "S-3")
    say(m, "Book the clubhouse on 2026-10-30")
    say(m, "no, leave it")
    show_db("bookings after declining")


def scene_book() -> None:
    scene(4, "Booking on 20 Oct 2026, under fee rule v1 (25%)",
          "The agreed terms are FROZEN onto the row at creation.")
    m = mgr("R-101", date(2026, 10, 20), "S-4")
    say(m, "Book the clubhouse on 2026-10-30")
    say(m, "yes go ahead")
    show_db("bookings after confirming")
    console.print("  [dim]deposit is Rs 3000: the deposit rule moved to v2 on 15 Oct, "
                  "while the fee rule does not move until 01 Nov[/dim]")


def scene_edge() -> None:
    scene(5, "THE EDGE CASE - cancelling on 5 Nov, after the fee rose to 50%",
          "The assignment requires the current session-date policy; historical payment stays unchanged.")
    resolver = _state["resolver"]
    console.print(f"  rule on the cancellation date : "
                  f"v{resolver.resolve('clubhouse.cancellation_fee', date(2026, 11, 5)).version} (50%)")
    console.print(f"  rule on the booking date      : "
                  f"v{resolver.resolve('clubhouse.cancellation_fee', date(2026, 10, 20)).version} (25%)")
    m = mgr("R-101", date(2026, 11, 5), "S-5")
    say(m, "cancel my booking")
    say(m, "yes")
    show_db("bookings after cancelling")
    row = bookings()[0]
    expected = round(row["amount_paid"] * 0.50, 2)
    ok = row["cancellation_fee"] == expected
    console.print(Panel(
        f"charged Rs {row['cancellation_fee']:.0f} under session rule v2; booking recorded v{row['fee_rule_version']}\n"
        f"using stale booking policy would charge Rs {row['amount_paid'] * 0.25:.0f} (25%)\n"
        f"{'[bold green]CORRECT[/bold green]' if ok else '[bold red]WRONG[/bold red]'}",
        title="temporal correctness", border_style="green" if ok else "red"))


def scene_memory() -> None:
    scene(6, "Memory across sessions, changed facts, and forget",
          "Each session is a fresh manager on a different date.")
    mem = LongTermMemory(_state["conn"], "R-101")

    console.print("\n  [bold]session A - 10 Sep 2026[/bold]")
    say(mgr("R-101", date(2026, 9, 10), "S-6a"), "what do you remember about me?",
        show_route=False)

    a = mgr("R-101", date(2026, 9, 10), "S-6a")
    say(a, "I prefer morning slots"); say(a, "yes")
    console.print("\n  [bold]session B - 12 Oct 2026[/bold] (a preference was saved, with consent)")
    say(mgr("R-101", date(2026, 10, 12), "S-6b"), "what do you remember about me?",
        show_route=False)

    b = mgr("R-101", date(2026, 10, 12), "S-6b")
    say(b, "I prefer evening slots"); say(b, "yes")
    console.print("\n  [bold]session C - 05 Nov 2026[/bold] (the preference changed)")
    say(mgr("R-101", date(2026, 11, 5), "S-6c"), "what do you remember about me?",
        show_route=False)
    total = _state["conn"].execute(
        "SELECT COUNT(*) n FROM memory_fact WHERE resident_id='R-101'").fetchone()["n"]
    console.print(f"  [dim]{total} fact rows stored: the old value is superseded, "
                  f"not overwritten, so history stays auditable[/dim]")

    console.print("\n  [bold]session D - 06 Nov 2026[/bold] (forget)")
    m = mgr("R-101", date(2026, 11, 6), "S-6d")
    say(m, "forget my preferred slot", show_route=False)
    say(m, "what do you remember about me?", show_route=False)


def scene_restart() -> None:
    scene(7, "A pending action survives a manager restart (see eval.restart_demo for fresh processes)",
          "REQUIRED EVIDENCE 3 - state lives outside the LLM, in the database.")
    m = mgr("R-101", date(2026, 11, 5), "S-restart")
    say(m, "Book the clubhouse on 2026-11-20")
    console.print(f"  [dim]pending in memory: {m.state.pending_confirmation.tool}[/dim]")

    console.print("  [yellow]--- simulating a crash: new manager, same session id ---[/yellow]")
    m2 = mgr("R-101", date(2026, 11, 5), "S-restart")
    pending = m2.state.pending_confirmation
    console.print(f"  [dim]recovered from SQLite: "
                  f"{pending.tool if pending else '[red]LOST[/red]'}[/dim]")
    say(m2, "yes")


def scene_failure() -> None:
    scene(8, "Failure and recovery: an occupied slot",
          "REQUIRED EVIDENCE 2 - no invented success; suggest another slot and reconfirm.")
    say(mgr("R-101", date(2026, 11, 5), "S-8a"), "Cancel booking BK-999")
    m = mgr("R-101", date(2026, 11, 5), "S-8b")
    say(m, "Book the clubhouse on 2026-11-20 at 17:00")
    say(m, "10:00")
    say(m, "yes")
    show_db("bookings after recovering from a slot clash")


def scene_isolation() -> None:
    scene(9, "One resident cannot touch another's booking",
          "Ownership is a SQL predicate in the registry, not a convention.")
    rows = _state["conn"].execute(
        "SELECT booking_id FROM booking WHERE resident_id='R-101' LIMIT 1").fetchone()
    target = rows["booking_id"] if rows else "BK-401"
    console.print(f"  [dim]R-102 (Vikram) attempts to cancel {target}, "
                  f"which belongs to R-101 (Asha)[/dim]")
    say(mgr("R-102", date(2026, 11, 5), "S-9"), f"Cancel booking {target}")


def scene_metrics() -> None:
    scene(10, "Every number comes from the log",
          "The report never hand-counts anything.")
    console.print(render(summarise(LOG)))


# ------------------------------------------------------------------ main
def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default="stub", choices=["stub", "ollama", "openai"])
    p.add_argument("--model", default=None)
    p.add_argument("--out", help="new directory for demo DB and raw log")
    args = p.parse_args()
    args.model = args.model or ("stub" if args.provider == "stub" else "llama3.2:3b")
    global DB, LOG
    folder = Path(args.out or (Path(tempfile.gettempdir()) / f"servicemate-demo-{uuid4().hex[:8]}"))
    if folder.exists(): p.error("Choose a new demo directory to preserve prior logs")
    client = LLMClient(model=args.model, provider=args.provider)
    if not client.available():
        console.print(f"[red]{args.provider} is not reachable. Start the endpoint or explicitly choose --provider stub.[/red]")
        return 2

    folder.mkdir(parents=True)
    DB, LOG = folder / "demo.db", folder / "demo.jsonl"
    conn = init_db(DB, fresh=True)
    seed(conn)
    _state.update(conn=conn, client=client, resolver=RuleResolver(conn),
                  log=RunLogger(LOG, session_id="demo", run_id="demo"),
                  planner="scripted")

    console.print(Panel(
        "[bold]ServiceMate V15[/bold] - apartment society helpdesk\n"
        "Group 122  |  Challenge 5: changing rules\n"
        f"Backend: [cyan]{args.model}[/cyan] via [cyan]{args.provider}[/cyan]"
        + ("   [yellow](deterministic double - verifies orchestration, "
           "not model quality)[/yellow]" if args.provider == "stub" else ""),
        border_style="blue"))

    for fn in (scene_rules, scene_scope, scene_missing, scene_decline, scene_book,
               scene_edge, scene_memory, scene_restart, scene_failure,
               scene_isolation, scene_metrics):
        fn()

    console.print()
    console.rule("[bold green]demo complete[/bold green]")
    console.print(f"  database : {DB}\n  log      : {LOG}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
