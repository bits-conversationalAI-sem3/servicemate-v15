"""ServiceMate CLI.

    python -m servicemate.cli --resident R-101 --date 2026-11-05

The session date is an argument, never the system clock. That is what lets a
returning-resident scenario be replayed across three different dates, and it
is the backbone of the V15 changing-rules challenge.
"""

from __future__ import annotations

import argparse
import uuid
from datetime import date, datetime

from rich.console import Console
from rich.panel import Panel

import servicemate.tools.clubhouse  # noqa: F401  registers tools
import servicemate.tools.service  # noqa: F401
from servicemate.conversation import ConversationManager
from servicemate.data.db import DEFAULT_DB, init_db
from servicemate.data.seed_data import seed
from servicemate.llm.client import LLMClient
from servicemate.obs.logger import RunLogger
from servicemate.rules.engine import RuleTimelineError

console = Console()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="ServiceMate V15 - society helpdesk")
    p.add_argument("--resident", default="R-101")
    p.add_argument("--date", default=date.today().isoformat(),
                   help="session date, YYYY-MM-DD")
    p.add_argument("--session", default=None, help="resume an existing session id")
    p.add_argument("--db", default=str(DEFAULT_DB))
    p.add_argument("--reset-db", action="store_true", help="recreate and reseed")
    p.add_argument("--model", default=None)
    p.add_argument("--provider", default="stub",
                   choices=["ollama", "openai", "stub"])
    p.add_argument("--prompt", default="v2", choices=["v1", "v2"])
    p.add_argument("--short-term", default="window", choices=["window", "summary"])
    p.add_argument("--budget", type=int, default=3000)
    p.add_argument("--budget-policy", default="priority",
                   choices=["priority", "proportional"])
    p.add_argument("--planner", default="scripted", choices=["llm", "scripted"])
    p.add_argument("--baseline", action="store_true",
                   help="use the single-shot baseline instead of ReAct")
    p.add_argument("--log", default=None)
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--retriever", choices=["tfidf","recency"], default="tfidf")
    p.add_argument("--no-confirmation-optimization", action="store_true")
    return p


def main(argv=None) -> int:
    from dotenv import load_dotenv
    load_dotenv()
    args = build_parser().parse_args(argv)
    args.model = args.model or ("stub" if args.provider == "stub" else "llama3.2:3b")
    try:
        session_date = date.fromisoformat(args.date)
    except ValueError:
        console.print("Invalid date; use YYYY-MM-DD.")
        return 2

    conn = init_db(args.db, fresh=args.reset_db)
    if args.reset_db:
        seed(conn)
    if conn.execute("SELECT COUNT(*) AS n FROM resident").fetchone()["n"] == 0:
        seed(conn)

    client = LLMClient(model=args.model, provider=args.provider)
    if not client.available():
        console.print(Panel(
            f"[yellow]{args.provider} is not reachable.[/yellow]\n"
            f"Start it with  [bold]ollama serve[/bold]  and  "
            f"[bold]ollama pull {args.model}[/bold],\n"
            f"or run with  [bold]--provider stub[/bold]  for an offline smoke test.",
            title="No model"))
        if args.provider != "stub":
            conn.close()
            return 1

    session_id = args.session or f"S-{uuid.uuid4().hex[:6]}"
    logger = RunLogger(args.log or None, session_id=session_id,
                       run_id=uuid.uuid4().hex[:8]) if args.log else \
        RunLogger(session_id=session_id, run_id=uuid.uuid4().hex[:8])
    logger.session_start(args.resident, args.date, args.model, args.short_term)

    from servicemate.memory.long_term import RecencyRetriever
    try:
        manager = ConversationManager(
        conn, args.resident, session_date, client=client, logger=logger,
        session_id=session_id, prompt_version=args.prompt,
        short_term=args.short_term, budget_limit=args.budget,
        budget_policy=args.budget_policy, planner_kind=args.planner,
        use_react=not args.baseline, temperature=args.temperature,
        retriever=RecencyRetriever() if args.retriever == "recency" else None,
        optimize_confirmation=not args.no_confirmation_optimization)
    except (ValueError, RuleTimelineError) as exc:
        console.print(str(exc), markup=False)
        conn.close()
        return 2

    resident = conn.execute("SELECT name FROM resident WHERE resident_id=?",
                            (args.resident,)).fetchone()
    console.print(Panel(
        f"[bold]ServiceMate[/bold] - society helpdesk\n"
        f"Resident: {resident['name'] if resident else args.resident} "
        f"({args.resident})\n"
        f"Session date: [cyan]{args.date}[/cyan]   session: {session_id}\n"
        f"Model: {args.model} via {args.provider}   "
        f"{'baseline' if args.baseline else 'ReAct'}\n"
        f"Type 'exit' to leave.",
        title="V15 - changing rules"))

    while True:
        try:
            text = console.input("\n[bold green]you[/bold green] > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text.lower() in {"exit", "quit", "bye"}:
            break
        result = manager.handle(text)
        console.print("ServiceMate > " + result.reply, markup=False)
        console.print(f"[dim]route={result.route.value} "
                      f"committed={result.committed}[/dim]")

    console.print(f"\n[dim]Session {session_id} saved. Log: {logger.path}[/dim]")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
