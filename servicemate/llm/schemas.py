"""Structured output contract between the LLM and the rest of the system.

Everything the model is allowed to tell us arrives through TurnUnderstanding.
If it does not parse and validate, it is rejected and repaired - the model
never reaches a tool with unvalidated input.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field, field_validator


class Intent(str, Enum):
    CHECK_AVAILABILITY = "check_availability"
    BOOK_CLUBHOUSE = "book_clubhouse"
    CANCEL_BOOKING = "cancel_booking"
    CHECK_DUES = "check_dues"
    EXPLAIN_LATE_FEE = "explain_late_fee"
    RAISE_COMPLAINT = "raise_complaint"
    COMPLAINT_STATUS = "complaint_status"
    SAVE_PREFERENCE = "save_preference"
    CURRENT_RULES = "current_rules"
    MEMORY_QUERY = "memory_query"
    FORGET_REQUEST = "forget_request"
    SMALLTALK = "smalltalk"
    OUT_OF_SCOPE = "out_of_scope"


#: Intents that change stored data. Every one of these must pass through the
#: confirmation gate before it runs.
MUTATING_INTENTS = {
    Intent.BOOK_CLUBHOUSE,
    Intent.CANCEL_BOOKING,
    Intent.RAISE_COMPLAINT,
    Intent.FORGET_REQUEST,
    Intent.SAVE_PREFERENCE,
}

#: Intents that need more than one dependent tool call, so they go to ReAct
#: rather than the single-tool path.
MULTI_STEP_INTENTS = {Intent.BOOK_CLUBHOUSE, Intent.CANCEL_BOOKING}


class TurnUnderstanding(BaseModel):
    """What the model understood from one user turn."""

    intents: list[Intent] = Field(
        description="One per distinct ask. A turn may legitimately contain several."
    )
    slots: dict[str, str] = Field(default_factory=dict)
    missing_slots: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0, default=0.5)
    user_confirmed: bool | None = Field(
        default=None,
        description="True=agreed, False=declined, None=not asked. "
        "Tri-state on purpose: a declined action must not look like an unasked one.",
    )
    rationale: str = ""

    @field_validator("intents")
    @classmethod
    def at_least_one(cls, v: list[Intent]) -> list[Intent]:
        if not v:
            raise ValueError("intents must not be empty")
        return v

    @field_validator("slots", mode="before")
    @classmethod
    def drop_nulls(cls, v):
        """Models love emitting nulls. Treat them as absent, not as values."""
        if isinstance(v, dict):
            return {k: str(val) for k, val in v.items()
                    if val not in (None, "", "null", "None")}
        return v

    @property
    def is_mutating(self) -> bool:
        return any(i in MUTATING_INTENTS for i in self.intents)

    @property
    def needs_react(self) -> bool:
        return any(i in MULTI_STEP_INTENTS for i in self.intents) or len(self.intents) > 1


JSON_SCHEMA_HINT = """{
  "intents": ["check_availability"],
  "slots": {"date": "2026-11-20", "time": "17:00"},
  "missing_slots": [],
  "confidence": 0.9,
  "user_confirmed": null,
  "rationale": "short reason"
}"""
