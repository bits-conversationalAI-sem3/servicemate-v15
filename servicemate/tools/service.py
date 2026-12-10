"""Dues and complaint tools.

Dues carry the late-fee rule, which changes on 2026-12-01. Complaints carry no
rules at all, which makes them the natural "this needs no agent" example for
Task 1(c): one intent, one tool call, no dependent steps.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from servicemate.tools.registry import SessionContext, ToolResult, tool

LATE_FEE_RULE = "dues.late_fee_pct"
CATEGORIES = ["plumbing", "electrical", "lift", "security", "housekeeping", "other"]


class NoArgs(BaseModel):
    pass


class DueIdArgs(BaseModel):
    due_id: str = Field(pattern=r"^D-\d+$")


class ComplaintArgs(BaseModel):
    category: str = Field(default="other")
    description: str = Field(min_length=3, max_length=500)


class ComplaintIdArgs(BaseModel):
    complaint_id: str = Field(pattern=r"^C-\d+$")


@tool("get_dues", mutating=False, args_model=NoArgs,
      description="Outstanding maintenance dues for this resident.")
def get_dues(_args, ctx: SessionContext) -> ToolResult:
    rows = ctx.conn.execute(
        "SELECT due_id, period, amount, due_date, paid_on FROM due "
        "WHERE resident_id = ? ORDER BY period",
        (ctx.resident_id,),
    ).fetchall()
    unpaid = [dict(r) for r in rows if r["paid_on"] is None]
    return ToolResult.success(
        {"all": [dict(r) for r in rows], "unpaid": unpaid,
         "total_outstanding": round(sum(d["amount"] for d in unpaid), 2)}
    )


@tool("explain_late_fee", mutating=False, args_model=DueIdArgs,
      description="Late fee on an overdue bill, using the rule in force on the session date.")
def explain_late_fee(args: DueIdArgs, ctx: SessionContext) -> ToolResult:
    row = ctx.conn.execute(
        "SELECT * FROM due WHERE due_id = ? AND resident_id = ?",
        (args.due_id, ctx.resident_id),
    ).fetchone()
    if row is None:
        return ToolResult.fail(f"bill {args.due_id} not found for this resident")
    if row["paid_on"]:
        return ToolResult.success(
            {"due_id": args.due_id, "late_fee": 0.0,
             "note": f"already paid on {row['paid_on']}"}
        )

    # Current session policy governs the estimate. The bill date determines
    # overdue duration (calendar-month difference, not a historical invoice).
    due_date = datetime.strptime(row["due_date"], "%Y-%m-%d").date()
    governing = ctx.session_date
    rule = ctx.resolver.resolve(LATE_FEE_RULE, governing)
    months = max(0, (ctx.session_date.year - due_date.year) * 12
                 + ctx.session_date.month - due_date.month)
    fee = round(row["amount"] * rule.payload["pct"] / 100 * months, 2)

    return ToolResult.success(
        {"due_id": args.due_id, "amount": row["amount"], "months_overdue": months,
         "pct_per_month": rule.payload["pct"], "late_fee": fee,
         "rule_version": rule.version, "governing_date": governing.isoformat(),
         "terms": ctx.resolver.explain(LATE_FEE_RULE, governing)},
        rules={LATE_FEE_RULE: rule.version},
    )


@tool("raise_complaint", mutating=True, args_model=ComplaintArgs,
      description="Log a maintenance complaint. No rules apply.")
def raise_complaint(args: ComplaintArgs, ctx: SessionContext) -> ToolResult:
    category = args.category.lower().strip()
    if category not in CATEGORIES:
        category = "other"
    existing = ctx.conn.execute("SELECT complaint_id FROM complaint WHERE resident_id=? AND category=? AND lower(trim(description))=lower(trim(?)) AND status!='RESOLVED'", (ctx.resident_id, category, args.description)).fetchone()
    if existing:
        return ToolResult.fail(f"matching complaint {existing['complaint_id']} is already open")
    seq = ctx.conn.execute("SELECT COUNT(*) AS n FROM complaint").fetchone()["n"] + 1
    complaint_id = f"C-{100 + seq}"
    ctx.conn.execute(
        "INSERT INTO complaint (complaint_id, resident_id, category, description, "
        "status, raised_on) VALUES (?,?,?,?,'OPEN',?)",
        (complaint_id, ctx.resident_id, category, args.description,
         ctx.session_date.isoformat()),
    )
    ctx.conn.commit()
    return ToolResult.success(
        {"complaint_id": complaint_id, "category": category, "status": "OPEN"},
        committed=True,
    )


@tool("get_complaint_status", mutating=False, args_model=ComplaintIdArgs,
      description="Status of one complaint.")
def get_complaint_status(args: ComplaintIdArgs, ctx: SessionContext) -> ToolResult:
    row = ctx.conn.execute(
        "SELECT * FROM complaint WHERE complaint_id = ? AND resident_id = ?",
        (args.complaint_id, ctx.resident_id),
    ).fetchone()
    if row is None:
        return ToolResult.fail(f"complaint {args.complaint_id} not found for this resident")
    return ToolResult.success(dict(row))


class PreferenceArgs(BaseModel):
    fact_key: str = Field(pattern=r"^preferred_slot$")
    fact_value: str = Field(pattern=r"^(morning|evening)$")

@tool("save_preference", mutating=True, args_model=PreferenceArgs,
      description="Save a consented clubhouse time preference.")
def save_preference(args, ctx):
    from servicemate.memory.long_term import LongTermMemory
    mem = LongTermMemory(ctx.conn, ctx.resident_id, logger=ctx.logger)
    if any(f.key == args.fact_key and f.value == args.fact_value for f in mem.facts()):
        return ToolResult.fail("that preference is already saved")
    mem.save_fact(args.fact_key, args.fact_value, consented=True)
    return ToolResult.success({"key": args.fact_key, "value": args.fact_value}, committed=True)

@tool("current_rules", mutating=False, args_model=NoArgs,
      description="Current society policy as of the session date.")
def current_rules(args, ctx):
    ids = ("clubhouse.cancellation_fee", "clubhouse.security_deposit", "clubhouse.max_advance_days", "dues.late_fee_pct", "clubhouse.base_rent")
    rules = ctx.resolver.resolve_many(ids, ctx.session_date)
    return ToolResult.success({"date":ctx.session_date.isoformat(), "terms":[ctx.resolver.explain(k, ctx.session_date) for k in ids]}, rules={k:v.version for k,v in rules.items()})
