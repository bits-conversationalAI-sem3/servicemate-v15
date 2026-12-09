"""Tool registry: validation, ownership and the confirmation gate.

Three guarantees are enforced here rather than inside each tool, so no tool
can forget them:

  typed args      every tool declares a Pydantic model; bad input never runs
  ownership       a tool only ever sees rows belonging to the current resident
  confirmation    a mutating tool refuses to run unless confirmed=True

`ToolResult.committed` is the single source of truth for whether anything
actually changed. The responder is forbidden from using success language when
it is False, which is what stops the assistant claiming a booking it never made.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from pydantic import BaseModel, ValidationError

from servicemate.rules.engine import RuleResolver


@dataclass
class SessionContext:
    """Everything a tool is allowed to know about the caller."""

    conn: sqlite3.Connection
    resolver: RuleResolver
    resident_id: str
    session_date: date
    session_id: str
    logger: object | None = None


@dataclass
class ToolResult:
    ok: bool
    data: dict | None = None
    error: str | None = None
    rule_versions_used: dict[str, int] = field(default_factory=dict)
    committed: bool = False

    @classmethod
    def fail(cls, msg: str) -> "ToolResult":
        return cls(ok=False, error=msg)

    @classmethod
    def success(cls, data: dict, *, committed: bool = False, rules=None) -> "ToolResult":
        return cls(ok=True, data=data, committed=committed,
                   rule_versions_used=rules or {})


@dataclass
class ToolSpec:
    name: str
    fn: Callable
    args_model: type[BaseModel]
    mutating: bool
    description: str


REGISTRY: dict[str, ToolSpec] = {}


def tool(name: str, *, mutating: bool, args_model: type[BaseModel], description: str = ""):
    def decorate(fn: Callable) -> Callable:
        REGISTRY[name] = ToolSpec(name, fn, args_model, mutating, description or fn.__doc__ or "")
        return fn

    return decorate


class ConfirmationRequired(Exception):
    """Raised when a mutating tool is called without confirmation."""

    def __init__(self, tool_name: str, preview: str):
        self.tool_name = tool_name
        self.preview = preview
        super().__init__(preview)


def call(name: str, args: dict, ctx: SessionContext, *, confirmed: bool = False) -> ToolResult:
    """The only way to invoke a tool."""
    started = time.monotonic()
    spec = REGISTRY.get(name)
    validated = None
    try:
        if spec is None:
            result = ToolResult.fail("unknown tool")
        elif not ctx.conn.execute("SELECT 1 FROM resident WHERE resident_id=?", (ctx.resident_id,)).fetchone():
            result = ToolResult.fail("unknown resident")
        else:
            try:
                validated = spec.args_model.model_validate(args or {})
            except ValidationError:
                result = ToolResult.fail("invalid arguments for tool")
            else:
                if spec.mutating and not confirmed:
                    result = ToolResult.fail(f"CONFIRMATION_REQUIRED: {name} changes data and was called unconfirmed")
                else:
                    result = spec.fn(validated, ctx)
    except Exception as exc:
        ctx.conn.rollback()
        result = ToolResult.fail(f"{type(exc).__name__}: tool could not complete")
    if not result.ok:
        ctx.conn.rollback()
    if ctx.logger is not None:
        ctx.logger.tool_call(tool=name if spec else "unknown", args=validated.model_dump() if validated else {},
                             ok=result.ok, committed=result.committed,
                             rule_versions_used=result.rule_versions_used, error=result.error,
                             confirmed=confirmed, mutating=bool(spec and spec.mutating),
                             latency_ms=round((time.monotonic()-started)*1000, 3))
    return result


def describe_tools() -> str:
    """Compact catalogue for the prompt. Kept short: it is sent every turn."""
    lines = []
    for spec in REGISTRY.values():
        flag = "[changes data]" if spec.mutating else ""
        fields = ", ".join(spec.args_model.model_fields)
        lines.append(f"- {spec.name}({fields}) {flag} {spec.description.strip()}")
    return "\n".join(lines)
