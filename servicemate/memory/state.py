"""Conversation state - held outside the LLM, serialisable, restart-survivable.

The model is stateless between calls. Everything that must persist across a
turn, or across a process restart mid-task, lives here. `pending_confirmation`
is the field that makes "an interrupted task continues after a restart" work.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone


@dataclass
class Turn:
    role: str          # user | assistant
    text: str
    tokens: int = 0
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class PendingAction:
    """A mutating tool call waiting for the resident to say yes."""

    tool: str
    args: dict
    preview: str
    quoted: dict = field(default_factory=dict)   # what we told the resident


@dataclass
class ConversationState:
    session_id: str
    resident_id: str
    session_date: date
    turns: list[Turn] = field(default_factory=list)
    slots: dict = field(default_factory=dict)
    pending_confirmation: PendingAction | None = None
    tool_history: list[dict] = field(default_factory=list)
    turn_no: int = 0
    active_goal: str | None = None
    queued_goals: list[str] = field(default_factory=list)

    # ------------------------------------------------------------ mutation
    def add_turn(self, role: str, text: str, tokens: int = 0) -> None:
        self.turns.append(Turn(role=role, text=text, tokens=tokens))
        if role == "user":
            self.turn_no += 1

    def merge_slots(self, new: dict) -> None:
        """Later turns win, but a new blank never erases a known value."""
        for key, value in (new or {}).items():
            if value:
                self.slots[key] = value

    def clear_pending(self) -> None:
        self.pending_confirmation = None

    # --------------------------------------------------------- persistence
    def to_json(self) -> str:
        payload = asdict(self)
        payload["session_date"] = self.session_date.isoformat()
        return json.dumps(payload)

    @classmethod
    def restore(cls, raw: str) -> "ConversationState":
        data = json.loads(raw)
        data["session_date"] = date.fromisoformat(data["session_date"])
        data["turns"] = [Turn(**t) for t in data.get("turns", [])]
        pending = data.get("pending_confirmation")
        data["pending_confirmation"] = PendingAction(**pending) if pending else None
        return cls(**data)

    def save(self, conn) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO session_state "
            "(session_id, resident_id, payload, updated_at) VALUES (?,?,?,?)",
            (self.session_id, self.resident_id, self.to_json(),
             datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()

    @classmethod
    def load(cls, conn, session_id: str) -> "ConversationState | None":
        row = conn.execute(
            "SELECT payload FROM session_state WHERE session_id = ?", (session_id,)
        ).fetchone()
        return cls.restore(row["payload"]) if row else None
