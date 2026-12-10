"""Turn the run log into the numbers that go in the report.

Nothing here recomputes anything from the system under test. It only reads
`logs/run.jsonl`, which is what makes the report reproducible and auditable:
if a figure is not derivable from the log, it does not belong in the report.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from pathlib import Path

from servicemate.obs.logger import DEFAULT_LOG, read_log


def summarise(path: Path | str = DEFAULT_LOG) -> dict:
    events = read_log(path)
    llm = [e for e in events if e["event"] == "llm_call"]
    tools = [e for e in events if e["event"] == "tool_call"]
    turns = [e for e in events if e["event"] == "assistant_turn"]
    budgets = [e for e in events if e["event"] == "budget"]
    cases = [e for e in events if e["event"] == "eval_case"]

    prompt_tokens = sum(e["prompt_tokens"] for e in llm)
    completion_tokens = sum(e["completion_tokens"] for e in llm)
    latencies = [e["latency_ms"] for e in llm]
    turn_latencies = [e["latency_ms"] for e in events if e["event"] == "turn_timing"]

    # A reply that claims success while nothing committed is a defect.
    false_success = [t for t in turns if t["claimed_success"] and not t["any_commit"]]

    # Every write must have been preceded by a confirmation in the same session.
    commits = [t for t in tools if t["committed"]]

    rule_usage: Counter = Counter()
    for t in tools:
        for rule_id, version in (t.get("rule_versions_used") or {}).items():
            rule_usage[f"{rule_id}=v{version}"] += 1

    by_model: dict[str, dict] = defaultdict(
        lambda: {"calls": 0, "tokens": 0, "cost_inr": 0.0, "latency": []}
    )
    for e in llm:
        row = by_model[e["model"]]
        row["calls"] += 1
        row["tokens"] += e["total_tokens"]
        row["cost_inr"] += e["cost_inr"]
        row["latency"].append(e["latency_ms"])
    for row in by_model.values():
        row["p50_latency_ms"] = int(statistics.median(row["latency"])) if row["latency"] else 0
        row["p95_latency_ms"] = (
            int(sorted(row["latency"])[int(len(row["latency"]) * 0.95)])
            if len(row["latency"]) > 1 else row["p50_latency_ms"]
        )
        row.pop("latency")

    validations = [e for e in events if e["event"] == "validation"]
    first_pass = [v for v in validations if not v["repaired"]]
    repairs = [v for v in validations if v["repaired"]]

    passed = [c for c in cases if c["passed"]]
    by_category: dict[str, dict] = defaultdict(lambda: {"total": 0, "passed": 0})
    for c in cases:
        by_category[c["category"]]["total"] += 1
        by_category[c["category"]]["passed"] += int(c["passed"])

    return {
        "events": len(events),
        "llm_calls": len(llm),
        "real_llm_calls": sum(bool(e.get("is_real")) for e in llm),
        "failed_llm_calls": sum(not e.get("ok",True) for e in llm),
        "token_sources": dict(Counter(e.get("token_source","unspecified") for e in llm)),
        "tool_calls": len(tools),
        "assistant_turns": len(turns),
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": prompt_tokens + completion_tokens,
            "per_turn": round((prompt_tokens + completion_tokens) / max(1, len(turns)), 1),
        },
        "latency_ms": {
            "p50": int(statistics.median(latencies)) if latencies else 0,
            "max": max(latencies) if latencies else 0,
        },
        "turn_latency_ms": {"samples":len(turn_latencies), "p50":round(statistics.median(turn_latencies),3) if turn_latencies else None, "p95":sorted(turn_latencies)[min(len(turn_latencies)-1,int(0.95*len(turn_latencies)))] if turn_latencies else None},
        "cost_inr_total": round(sum(e["cost_inr"] for e in llm), 4),
        "by_model": dict(by_model),
        "safety": {
            "commits": len(commits),
            "unconfirmed_commits": sum(t.get("mutating",True) and not t.get("confirmed",False) for t in commits),
            "false_success_count": len(false_success),
            "false_success_rate": round(len(false_success) / max(1, len(turns)), 4),
            "tool_errors": sum(1 for t in tools if not t["ok"]),
            "confirmation_blocks": sum(
                1 for t in tools
                if t.get("error") and "CONFIRMATION_REQUIRED" in str(t["error"])
            ),
        },
        "validation": {
            "first_pass_ok": sum(1 for v in first_pass if v["ok"]),
            "first_pass_total": len(first_pass),
            "repairs_attempted": len(repairs),
            "repairs_succeeded": sum(1 for v in repairs if v["ok"]),
            "failure_stages": Counter(
                v["stage"] for v in validations if not v["ok"]
            ),
        },
        "budget": {
            "samples": len(budgets),
            "avg_tokens": round(
                sum(b["total_tokens"] for b in budgets) / max(1, len(budgets)), 1),
            "turns_that_cut": sum(1 for b in budgets if b["cut"]),
            "most_cut": Counter(
                name for b in budgets for name in b["cut"]
            ).most_common(5),
        },
        "rule_versions_applied": dict(rule_usage),
        "eval": {
            "total": len(cases),
            "passed": len(passed),
            "pass_rate": round(len(passed) / max(1, len(cases)), 4),
            "by_category": {k: v for k, v in sorted(by_category.items())},
        },
    }


def monthly_cost(path: Path | str = DEFAULT_LOG, turns_per_day: int = 200) -> dict:
    """Task 5(c): projected monthly cost from measured tokens."""
    s = summarise(path)
    turns = max(1, s["assistant_turns"])
    per_turn_cost = s["cost_inr_total"] / turns
    per_turn_tokens = s["tokens"]["total"] / turns
    return {
        "measured_turns": turns,
        "cost_per_turn_inr": round(per_turn_cost, 6),
        "tokens_per_turn": round(per_turn_tokens, 1),
        "assumed_turns_per_day": turns_per_day,
        "monthly_turns": turns_per_day * 30,
        "monthly_cost_inr": round(per_turn_cost * turns_per_day * 30, 2),
        "monthly_tokens": int(per_turn_tokens * turns_per_day * 30),
    }


def render(summary: dict) -> str:
    lines = ["ServiceMate run summary", "=" * 60]

    def row(label, value):
        lines.append(f"  {label:<34} {value}")

    row("events", summary["events"])
    row("LLM calls", summary["llm_calls"])
    row("real LLM calls", summary["real_llm_calls"])
    row("token sources", summary["token_sources"])
    row("tool calls", summary["tool_calls"])
    row("assistant turns", summary["assistant_turns"])
    lines.append("-- tokens")
    row("total", summary["tokens"]["total"])
    row("per turn", summary["tokens"]["per_turn"])
    lines.append("-- safety (zero tolerance)")
    row("commits", summary["safety"]["commits"])
    row("unconfirmed commits", summary["safety"]["unconfirmed_commits"])
    row("FALSE SUCCESS rate", summary["safety"]["false_success_rate"])
    row("confirmation gate blocks", summary["safety"]["confirmation_blocks"])
    lines.append("-- validation")
    row("first pass ok",
        f"{summary['validation']['first_pass_ok']}/{summary['validation']['first_pass_total']}")
    row("repairs succeeded",
        f"{summary['validation']['repairs_succeeded']}/{summary['validation']['repairs_attempted']}")
    lines.append("-- budget")
    row("avg prompt tokens", summary["budget"]["avg_tokens"])
    row("turns that cut a block", summary["budget"]["turns_that_cut"])
    lines.append("-- rule versions applied")
    for key, count in summary["rule_versions_applied"].items():
        row(key, count)
    if summary["eval"]["total"]:
        lines.append("-- evaluation")
        row("pass rate",
            f"{summary['eval']['passed']}/{summary['eval']['total']} "
            f"({summary['eval']['pass_rate']:.0%})")
        for cat, v in summary["eval"]["by_category"].items():
            row(f"  {cat}", f"{v['passed']}/{v['total']}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys

    print(render(summarise(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_LOG)))
