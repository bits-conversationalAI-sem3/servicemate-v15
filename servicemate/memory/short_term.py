"""Short-term memory strategies, and the token budget assembler.

Task 4(b) asks for at least two short-term strategies compared, and 4(e) for a
budget strategy compared with an alternative. Both live here so the comparison
is a one-line swap rather than a branch in the orchestrator.

Strategies
  window      keep the last N turns verbatim. Cheap, exact, forgets abruptly.
  summary     keep the last K turns verbatim plus a running summary of what
              fell out. Default summarisation is deterministic; a custom summariser
              can be injected. It can still lose older information.

Budget policies
  priority    drop whole blocks lowest-priority-first (default)
  proportional  shrink every optional block by the same fraction

Resolved rule text is pinned in both policies. Dropping it to save tokens
would silently reintroduce the exact bug this variant is about.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from servicemate.llm.client import count_tokens
from servicemate.memory.state import Turn


# --------------------------------------------------------------- short term
class ShortTermStrategy:
    name = "base"

    def render(self, turns: list[Turn]) -> str:
        raise NotImplementedError


class WindowStrategy(ShortTermStrategy):
    """Last N turns, verbatim."""

    name = "window"

    def __init__(self, n_turns: int = 6):
        self.n_turns = n_turns

    def render(self, turns: list[Turn]) -> str:
        kept = turns[-self.n_turns:]
        return "\n".join(f"{t.role}: {t.text}" for t in kept)

    def dropped(self, turns: list[Turn]) -> list[Turn]:
        return turns[:-self.n_turns] if len(turns) > self.n_turns else []


class SummaryStrategy(ShortTermStrategy):
    """Last K turns verbatim, plus a rolling summary of everything older."""

    name = "summary"

    def __init__(self, keep_verbatim: int = 4, summariser=None):
        self.keep_verbatim = keep_verbatim
        self.summariser = summariser
        self._summary = ""

    def render(self, turns: list[Turn]) -> str:
        older = turns[:-self.keep_verbatim] if len(turns) > self.keep_verbatim else []
        recent = turns[-self.keep_verbatim:]
        self._summary = self._summarise(older) if older else ""
        head = f"[earlier in this conversation: {self._summary}]\n" if self._summary else ""
        return head + "\n".join(f"{t.role}: {t.text}" for t in recent)

    def _summarise(self, turns: list[Turn]) -> str:
        if self.summariser is not None:
            return self.summariser(turns)
        # Deterministic fallback: no LLM call, so the comparison stays cheap
        # and reproducible. Documented as such in the report.
        asks = [t.text for t in turns if t.role == "user"]
        return "; ".join(a[:60] for a in asks[-3:])


STRATEGIES = {"window": WindowStrategy, "summary": SummaryStrategy}


# ------------------------------------------------------------------ budget
@dataclass
class Block:
    name: str
    text: str
    priority: int          # lower = dropped first
    pinned: bool = False
    in_user: bool = True   # False = counted for budget, sent as the system role
    tokens: int = field(init=False, default=0)

    def __post_init__(self):
        self.tokens = count_tokens(self.text)


@dataclass
class CutReport:
    total_tokens: int
    limit: int
    cut: list[str]
    blocks: dict


class BudgetManager:
    """Assembles the prompt within a token ceiling and records what it cut."""

    def __init__(self, limit: int = 3000, reply_reserve: int = 400,
                 policy: str = "priority"):
        self.limit = limit
        self.reply_reserve = reply_reserve
        self.policy = policy

    @property
    def usable(self) -> int:
        return self.limit - self.reply_reserve

    def assemble(self, blocks: list[Block]) -> tuple[str, CutReport]:
        if self.policy == "proportional":
            return self._proportional(blocks)
        return self._priority(blocks)

    def _priority(self, blocks: list[Block]) -> tuple[str, CutReport]:
        kept = list(blocks)
        cut: list[str] = []
        while sum(b.tokens for b in kept) > self.usable:
            droppable = [b for b in kept if not b.pinned]
            if not droppable:
                break
            victim = min(droppable, key=lambda b: b.priority)
            kept.remove(victim)
            cut.append(victim.name)
        return self._finish(blocks, kept, cut)

    def _proportional(self, blocks: list[Block]) -> tuple[str, CutReport]:
        """Truncate each optional block by the same fraction."""
        total = sum(b.tokens for b in blocks)
        if total <= self.usable:
            return self._finish(blocks, blocks, [])
        pinned = sum(b.tokens for b in blocks if b.pinned)
        room = max(0, self.usable - pinned)
        optional = [b for b in blocks if not b.pinned]
        optional_total = sum(b.tokens for b in optional) or 1
        ratio = room / optional_total
        kept, cut = [], []
        for b in blocks:
            if b.pinned:
                kept.append(b)
                continue
            keep_chars = int(len(b.text) * ratio)
            if keep_chars < 40:
                cut.append(b.name)
                continue
            kept.append(Block(b.name, b.text[:keep_chars] + " ...", b.priority,
                              in_user=b.in_user))
            cut.append(f"{b.name}(trimmed)")
        return self._finish(blocks, kept, cut)

    def _finish(self, original, kept, cut):
        kept = list(kept)
        def used(items):
            user = "\n\n".join(b.text for b in items if b.in_user and b.text.strip())
            return count_tokens(user) + sum(b.tokens for b in items if not b.in_user)
        while used(kept) > self.usable and any(not b.pinned for b in kept):
            victim = min((b for b in kept if not b.pinned), key=lambda b:b.priority)
            kept.remove(victim)
            cut.append(victim.name)
        # The system block is counted against the budget but is delivered in
        # the system role, so it must not be duplicated into the user message.
        text = "\n\n".join(b.text for b in kept if b.in_user and b.text.strip())
        report = CutReport(
            total_tokens=used(kept),
            limit=self.limit,
            cut=cut,
            blocks={b.name: b.tokens for b in original},
        )
        return text, report
