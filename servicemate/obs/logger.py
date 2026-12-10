"""Structured JSONL logging - the single evidence base for the report.

Every number in the report is derived from this file by `obs/metrics.py`.
Nothing is counted by hand.

Privacy (Task 4d): personal details never reach the log. `redact` is applied
to tool arguments and to any free text before writing.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LOG = Path(__file__).resolve().parents[2] / "logs" / "run.jsonl"

_PHONE = re.compile(r"\+?\d[\d\-\s]{7,}\d")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_FLAT = re.compile(r"\b[A-D]-\d{3}\b")


def redact(value):
    """Strip personal details. Applied before anything is written."""
    if isinstance(value, str):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}|(?:sha256:)?[a-fA-F0-9]{64}", value):
            return value
        value = _PHONE.sub("[PHONE]", value)
        value = _EMAIL.sub("[EMAIL]", value)
        value = _FLAT.sub("[FLAT]", value)
        return value
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


class RunLogger:
    def __init__(self, path: Path | str = DEFAULT_LOG, *, session_id: str = "",
                 run_id: str = ""):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.run_id = run_id
        self.turn = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------- writing
    def _write(self, event: str, **fields) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "session_id": self.session_id,
            "turn": self.turn,
            "event": event,
            **redact(fields),
        }
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    # -------------------------------------------------------------- events
    def session_start(self, resident_id: str, session_date: str, model: str,
                      strategy: str) -> None:
        self._write("session_start", resident_id="[REDACTED]",
                    session_date=session_date, model=model, strategy=strategy)

    def user_turn(self, turn: int, text_len: int) -> None:
        self.turn = turn
        self._write("user_turn", text_len=text_len)

    def llm_call(self, *, model: str, step: str, prompt_tokens: int,
                 completion_tokens: int, latency_ms: int, cost_inr: float,
                 temperature: float, is_real: bool, token_source: str = "unspecified", ok: bool = True) -> None:
        self._write("llm_call", model=model, step=step,
                    prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                    latency_ms=latency_ms, cost_inr=cost_inr,
                    temperature=temperature, is_real=is_real, token_source=token_source, ok=ok)

    def tool_call(self, *, tool: str, args: dict, ok: bool, committed: bool,
                  rule_versions_used: dict, error: str | None = None,
                  confirmed: bool = False, mutating: bool = False, latency_ms: float = 0) -> None:
        # Free-text arguments, values, identifiers and model-generated strings
        # never enter evidence logs. Keep only structural diagnostics.
        safe_args = {k: (v if k in {"date", "time"} and isinstance(v, str) and re.fullmatch(r"[0-9:-]+",v) else "[REDACTED]") for k,v in args.items()}
        error_code = ("CONFIRMATION_REQUIRED" if error and "CONFIRMATION_REQUIRED" in error else "tool_failed" if error else None)
        self._write("tool_call", tool=tool, args=safe_args, ok=ok, committed=committed,
                    rule_versions_used=rule_versions_used, error=error_code, confirmed=confirmed,
                    mutating=mutating, latency_ms=latency_ms)

    def validation(self, *, stage: str, ok: bool, error: str | None,
                   repaired: bool) -> None:
        self._write("validation", stage=stage, ok=ok, error="validation_failed" if error else None, repaired=repaired)

    def budget(self, *, total_tokens: int, limit: int, cut: list[str],
               blocks: dict) -> None:
        self._write("budget", total_tokens=total_tokens, limit=limit,
                    cut=cut, blocks=blocks)

    def react_step(self, *, step: int, thought: str, action: str | None,
                   observation_ok: bool | None) -> None:
        self._write("react_step", step=step, thought="proposed_action",
                    action=action, observation_ok=observation_ok)

    def memory_op(self, *, op: str, key: str | None, count: int = 0) -> None:
        self._write("memory_op", op=op, key=key if key == "preferred_slot" else None, count=count)

    def assistant_turn(self, *, text_len: int, confirmed_required: bool,
                       claimed_success: bool, any_commit: bool) -> None:
        """claimed_success vs any_commit is how false-success rate is measured."""
        self._write("assistant_turn", text_len=text_len,
                    confirmation_required=confirmed_required,
                    claimed_success=claimed_success, any_commit=any_commit)

    def eval_case(self, *, case_id: str, category: str, passed: bool,
                  detail: str = "") -> None:
        self._write("eval_case", case_id=case_id, category=category,
                    passed=passed, detail=detail)


def read_log(path: Path | str = DEFAULT_LOG) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
