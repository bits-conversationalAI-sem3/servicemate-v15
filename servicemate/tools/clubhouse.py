"""Clubhouse tools - availability, booking, cancellation, fee quoting.

V15: resolve policies on the explicit session date. The booking row keeps
historical price/deposit/version information for audit; a new cancellation
uses the policy effective on the cancellation session date, as required by
Section 5.2. Never reprice an already paid deposit.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field

from servicemate.tools.registry import SessionContext, ToolResult, tool

FEE_RULE = "clubhouse.cancellation_fee"
DEPOSIT_RULE = "clubhouse.security_deposit"
ADVANCE_RULE = "clubhouse.max_advance_days"
RENT_RULE = "clubhouse.base_rent"


def _iso(raw: str) -> date:
    return datetime.strptime(raw, "%Y-%m-%d").date()


# ------------------------------------------------------------------ schemas
class AvailabilityArgs(BaseModel):
    date: str = Field(description="ISO date YYYY-MM-DD")


class BookArgs(BaseModel):
    date: str
    time: str = Field(default="17:00", description="slot start, HH:MM")


class BookingIdArgs(BaseModel):
    booking_id: str = Field(pattern=r"^BK-\d+$")


class NoArgs(BaseModel):
    """Explicit empty model. Pydantic refuses to validate against BaseModel itself."""


# ------------------------------------------------------------------- tools
@tool("check_clubhouse_availability", mutating=False, args_model=AvailabilityArgs,
      description="List free clubhouse slots on a date.")
def check_availability(args: AvailabilityArgs, ctx: SessionContext) -> ToolResult:
    try:
        wanted = _iso(args.date)
    except ValueError:
        return ToolResult.fail(f"{args.date!r} is not a valid ISO date")

    advance = ctx.resolver.resolve(ADVANCE_RULE, ctx.session_date)
    horizon = ctx.session_date + timedelta(days=advance.payload["days"])

    if wanted < ctx.session_date:
        return ToolResult.fail(f"{args.date} is in the past")
    if wanted > horizon:
        return ToolResult.fail(
            f"bookings are only open {advance.payload['days']} days ahead "
            f"(until {horizon.isoformat()}) under rule v{advance.version}"
        )

    rows = ctx.conn.execute(
        """SELECT s.slot_id, s.start_time, s.end_time
           FROM clubhouse_slot s
           WHERE s.slot_date = ?
             AND NOT EXISTS (SELECT 1 FROM booking b
                             WHERE b.slot_id = s.slot_id AND b.status = 'CONFIRMED')
           ORDER BY s.start_time""",
        (args.date,),
    ).fetchall()

    return ToolResult.success(
        {"date": args.date, "free_slots": [dict(r) for r in rows],
         "horizon": horizon.isoformat()},
        rules={ADVANCE_RULE: advance.version},
    )


@tool("book_clubhouse", mutating=True, args_model=BookArgs,
      description="Book a clubhouse slot. Records fee and deposit versions at purchase.")
def book_clubhouse(args: BookArgs, ctx: SessionContext) -> ToolResult:
    try:
        wanted = _iso(args.date)
    except ValueError:
        return ToolResult.fail(f"{args.date!r} is not a valid ISO date")

    advance = ctx.resolver.resolve(ADVANCE_RULE, ctx.session_date)
    horizon = ctx.session_date + timedelta(days=advance.payload["days"])
    if wanted > horizon:
        return ToolResult.fail(
            f"cannot book beyond {horizon.isoformat()} "
            f"({advance.payload['days']} days ahead, rule v{advance.version})"
        )
    if wanted < ctx.session_date:
        return ToolResult.fail(f"{args.date} is in the past")

    slot = ctx.conn.execute(
        "SELECT slot_id FROM clubhouse_slot WHERE slot_date = ? AND start_time = ?",
        (args.date, args.time),
    ).fetchone()
    if slot is None:
        return ToolResult.fail(f"no slot at {args.time} on {args.date}")

    taken = ctx.conn.execute(
        "SELECT 1 FROM booking WHERE slot_id = ? AND status = 'CONFIRMED'",
        (slot["slot_id"],),
    ).fetchone()
    if taken:
        return ToolResult.fail(f"the {args.time} slot on {args.date} is already booked")

    # CHALLENGE 5: record the versions in force at purchase for audit.
    fee = ctx.resolver.resolve(FEE_RULE, ctx.session_date)
    deposit = ctx.resolver.resolve(DEPOSIT_RULE, ctx.session_date)
    rent = ctx.resolver.resolve(RENT_RULE, ctx.session_date)
    amount = rent.payload["amount"] + deposit.payload["amount"]

    seq = ctx.conn.execute("SELECT COUNT(*) AS n FROM booking").fetchone()["n"] + 1
    booking_id = f"BK-{400 + seq}"

    ctx.conn.execute(
        """INSERT INTO booking (booking_id, resident_id, slot_id, status, booked_on,
                                amount_paid, fee_rule_version, deposit_rule_version)
           VALUES (?,?,?,'CONFIRMED',?,?,?,?)""",
        (booking_id, ctx.resident_id, slot["slot_id"], ctx.session_date.isoformat(),
         amount, fee.version, deposit.version),
    )
    ctx.conn.commit()

    return ToolResult.success(
        {"booking_id": booking_id, "date": args.date, "time": args.time,
         "amount_paid": amount, "deposit": deposit.payload["amount"],
         "rent": rent.payload["amount"],
         "cancellation_terms": ctx.resolver.explain(FEE_RULE, ctx.session_date)},
        committed=True,
        rules={FEE_RULE: fee.version, DEPOSIT_RULE: deposit.version,
               RENT_RULE: rent.version, ADVANCE_RULE: advance.version},
    )


@tool("quote_cancellation_fee", mutating=False, args_model=BookingIdArgs,
      description="Quote the cancellation fee using the rule in force on the session date.")
def quote_cancellation_fee(args: BookingIdArgs, ctx: SessionContext) -> ToolResult:
    row = _owned_booking(args.booking_id, ctx)
    if row is None:
        return ToolResult.fail(f"booking {args.booking_id} not found for this resident")
    if row["status"] != "CONFIRMED":
        return ToolResult.fail(f"booking {args.booking_id} is already {row['status'].lower()}")

    governing = ctx.session_date
    fee_rule = ctx.resolver.resolve(FEE_RULE, governing)
    fee = round(row["amount_paid"] * fee_rule.payload["pct"] / 100, 2)
    note = ""
    if row["fee_rule_version"] != fee_rule.version:
        note = (f"Your booking recorded rule v{row['fee_rule_version']}; "
                f"the current session uses rule v{fee_rule.version} ({fee_rule.payload['pct']}%).")

    return ToolResult.success(
        {"booking_id": args.booking_id, "fee": fee,
         "pct": fee_rule.payload["pct"], "governing_date": governing.isoformat(),
         "rule_version": fee_rule.version, "note": note,
         "terms": ctx.resolver.explain(FEE_RULE, governing)},
        rules={FEE_RULE: fee_rule.version},
    )


@tool("cancel_booking", mutating=True, args_model=BookingIdArgs,
      description="Cancel a booking and charge the quoted fee.")
def cancel_booking(args: BookingIdArgs, ctx: SessionContext) -> ToolResult:
    row = _owned_booking(args.booking_id, ctx)
    if row is None:
        return ToolResult.fail(f"booking {args.booking_id} not found for this resident")
    if row["status"] != "CONFIRMED":
        return ToolResult.fail(f"booking {args.booking_id} is already {row['status'].lower()}")

    governing = ctx.session_date
    fee_rule = ctx.resolver.resolve(FEE_RULE, governing)

    fee = round(row["amount_paid"] * fee_rule.payload["pct"] / 100, 2)
    cursor = ctx.conn.execute(
        "UPDATE booking SET status='CANCELLED', cancelled_on=?, cancellation_fee=? "
        "WHERE booking_id=? AND resident_id=? AND status='CONFIRMED'",
        (ctx.session_date.isoformat(), fee, args.booking_id, ctx.resident_id),
    )
    changed = cursor.rowcount
    ctx.conn.commit()
    if changed == 0:
        return ToolResult.fail("cancellation did not apply; nothing was changed")

    return ToolResult.success(
        {"booking_id": args.booking_id, "cancellation_fee": fee,
         "pct": fee_rule.payload["pct"], "rule_version": fee_rule.version,
         "governing_date": governing.isoformat()},
        committed=True,
        rules={FEE_RULE: fee_rule.version},
    )


@tool("find_my_bookings", mutating=False, args_model=NoArgs,
      description="List this resident's confirmed bookings.")
def find_my_bookings(_args, ctx: SessionContext) -> ToolResult:
    rows = ctx.conn.execute(
        """SELECT b.booking_id, s.slot_date, s.start_time, b.booked_on, b.amount_paid
           FROM booking b JOIN clubhouse_slot s ON s.slot_id = b.slot_id
           WHERE b.resident_id = ? AND b.status = 'CONFIRMED'
           ORDER BY s.slot_date""",
        (ctx.resident_id,),
    ).fetchall()
    return ToolResult.success({"bookings": [dict(r) for r in rows]})


def _owned_booking(booking_id: str, ctx: SessionContext):
    """Ownership is a WHERE clause, not a convention."""
    return ctx.conn.execute(
        "SELECT * FROM booking WHERE booking_id = ? AND resident_id = ?",
        (booking_id, ctx.resident_id),
    ).fetchone()
