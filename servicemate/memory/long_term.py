"""Long-term memory: typed facts, episodes, retrieval and privacy.

Design (Task 4c)
  facts     one row per (resident, key). A changed value supersedes the old
            row rather than overwriting it, so history is auditable and
            "forget" can prove it removed everything.
  episodes  one short summary per session, retrieved by relevance.

Retrieval has two interchangeable backends so the alternative required by
4(c) is a constructor argument, not a rewrite:

  tfidf      pure numpy, no model download, deterministic      (default)
  embedding  sentence-transformers MiniLM, better on paraphrase (optional)

Privacy (Task 4d)
  - a preference is only stored after the resident agrees (consented=1)
  - "what do you remember about me" is answered from the store, truthfully
  - forget removes the fact AND any episode mentioning it
  - every query is scoped by resident_id in SQL, not by caller discipline
"""

from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

_WORD = re.compile(r"[a-z0-9]+")


def _tok(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


@dataclass
class Fact:
    fact_id: str
    key: str
    value: str
    consented: bool
    updated_at: str


@dataclass
class Episode:
    episode_id: str
    session_date: str
    summary: str
    score: float = 0.0


class TfidfRetriever:
    """Deterministic lexical ranking. No model, no download, no GPU.

    At a few hundred episodes per resident this is competitive with
    embeddings, and being deterministic it makes the evaluation reproducible.
    """

    name = "tfidf"

    def rank(self, query: str, episodes: list[Episode], k: int) -> list[Episode]:
        if not episodes:
            return []
        docs = [_tok(e.summary) for e in episodes]
        df = Counter()
        for doc in docs:
            df.update(set(doc))
        n = len(docs)
        q = _tok(query)
        scored = []
        for episode, doc in zip(episodes, docs):
            tf = Counter(doc)
            score = sum(
                (tf[term] / max(1, len(doc))) * math.log(1 + n / (1 + df[term]))
                for term in q
            )
            episode.score = round(score, 5)
            scored.append(episode)
        scored.sort(key=lambda e: e.score, reverse=True)
        return [e for e in scored[:k] if e.score > 0]


class RecencyRetriever:
    """Cheap alternative: newest episodes first, independent of query."""
    name = "recency"
    def rank(self, query, episodes, k):
        return sorted(episodes, key=lambda e:e.session_date, reverse=True)[:k]


class EmbeddingRetriever:
    """Optional arm of the 4(c) comparison. Imported lazily."""

    name = "embedding"

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        from sentence_transformers import SentenceTransformer  # noqa: PLC0415

        self.model = SentenceTransformer(model_name)

    def rank(self, query: str, episodes: list[Episode], k: int) -> list[Episode]:
        import numpy as np  # noqa: PLC0415

        if not episodes:
            return []
        vectors = self.model.encode([e.summary for e in episodes])
        qv = self.model.encode([query])[0]
        sims = vectors @ qv / (
            np.linalg.norm(vectors, axis=1) * np.linalg.norm(qv) + 1e-9
        )
        for episode, sim in zip(episodes, sims):
            episode.score = round(float(sim), 5)
        return sorted(episodes, key=lambda e: e.score, reverse=True)[:k]


class LongTermMemory:
    def __init__(self, conn, resident_id: str, retriever=None, logger=None):
        self.conn = conn
        self.resident_id = resident_id
        self.retriever = retriever or TfidfRetriever()
        self.logger = logger

    # -------------------------------------------------------------- facts
    def save_fact(self, key: str, value: str, *, consented: bool,
                  turn: int = 0) -> Fact:
        """Store a preference. Consent is recorded, never assumed."""
        if not consented:
            return Fact("", key, value, False, "")  # never persisted
        now = datetime.now(timezone.utc).isoformat()
        existing = self.conn.execute(
            "SELECT * FROM memory_fact WHERE resident_id=? AND key=? "
            "AND superseded_by IS NULL",
            (self.resident_id, key),
        ).fetchone()

        fact_id = f"F-{uuid.uuid4().hex[:8]}"
        if existing:
            if existing["value"] == value:
                return Fact(existing["fact_id"], key, value,
                            bool(existing["consented"]), existing["updated_at"])
            # changed fact: supersede rather than overwrite
            self.conn.execute(
                "UPDATE memory_fact SET superseded_by=?, updated_at=? WHERE fact_id=?",
                (fact_id, now, existing["fact_id"]),
            )

        self.conn.execute(
            "INSERT INTO memory_fact (fact_id, resident_id, key, value, confidence, "
            "consented, source_turn, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (fact_id, self.resident_id, key, value, 1.0, int(consented), turn, now, now),
        )
        self.conn.commit()
        if self.logger:
            self.logger.memory_op(op="save_fact", key=key)
        return Fact(fact_id, key, value, consented, now)

    def facts(self, *, only_consented: bool = True) -> list[Fact]:
        sql = ("SELECT * FROM memory_fact WHERE resident_id=? AND superseded_by IS NULL")
        if only_consented:
            sql += " AND consented=1"
        rows = self.conn.execute(sql + " ORDER BY key", (self.resident_id,)).fetchall()
        return [Fact(r["fact_id"], r["key"], r["value"], bool(r["consented"]),
                     r["updated_at"]) for r in rows]

    def forget(self, key: str) -> int:
        """Remove a fact and every trace of it. Returns rows removed.

        Episodes mentioning the key are deleted too; leaving them would let a
        forgotten preference reappear through retrieval, which is the leak the
        brief explicitly warns about.
        """
        values = [r["value"] for r in self.conn.execute(
            "SELECT value FROM memory_fact WHERE resident_id=? AND key=?", (self.resident_id, key))]
        cur = self.conn.execute(
            "DELETE FROM memory_fact WHERE resident_id=? AND key=?",
            (self.resident_id, key),
        )
        removed = cur.rowcount
        like = f"%{key.replace('_', ' ')}%"
        cur2 = self.conn.execute(
            "DELETE FROM memory_episode WHERE resident_id=? "
            "AND (summary LIKE ? OR summary LIKE ?)",
            (self.resident_id, f"%{key}%", like),
        )
        removed += cur2.rowcount
        # Conservative privacy policy: remove notes containing old values and
        # clear all stored dialogue for this resident, including pending actions.
        for value in values:
            c = self.conn.execute("DELETE FROM memory_episode WHERE resident_id=? AND instr(lower(summary), lower(?))>0", (self.resident_id, value))
            removed += c.rowcount
        self.conn.execute("DELETE FROM session_state WHERE resident_id=?", (self.resident_id,))
        self.conn.commit()
        if self.logger:
            self.logger.memory_op(op="forget", key=key, count=removed)
        return removed

    def forget_all(self) -> int:
        cur = self.conn.execute(
            "DELETE FROM memory_fact WHERE resident_id=?", (self.resident_id,))
        cur2 = self.conn.execute(
            "DELETE FROM memory_episode WHERE resident_id=?", (self.resident_id,))
        self.conn.execute("DELETE FROM session_state WHERE resident_id=?", (self.resident_id,))
        self.conn.commit()
        return cur.rowcount + cur2.rowcount

    # ------------------------------------------------------------ episodes
    def add_episode(self, session_id: str, session_date: str, summary: str) -> str:
        episode_id = f"E-{uuid.uuid4().hex[:8]}"
        self.conn.execute(
            "INSERT INTO memory_episode (episode_id, resident_id, session_id, "
            "session_date, summary, created_at) VALUES (?,?,?,?,?,?)",
            (episode_id, self.resident_id, session_id, session_date, summary,
             datetime.now(timezone.utc).isoformat()),
        )
        self.conn.commit()
        if self.logger:
            self.logger.memory_op(op="add_episode", key=None)
        return episode_id

    def recall(self, query: str, k: int = 3) -> list[Episode]:
        rows = self.conn.execute(
            "SELECT episode_id, session_date, summary FROM memory_episode "
            "WHERE resident_id=? ORDER BY session_date DESC",
            (self.resident_id,),
        ).fetchall()
        episodes = [Episode(r["episode_id"], r["session_date"], r["summary"])
                    for r in rows]
        hits = self.retriever.rank(query, episodes, k)
        if self.logger:
            self.logger.memory_op(op="recall", key=None, count=len(hits))
        return hits

    # -------------------------------------------------------------- render
    def describe(self) -> str:
        """Truthful answer to 'what do you remember about me?'."""
        facts = self.facts()
        notes = self.conn.execute("SELECT summary FROM memory_episode WHERE resident_id=? ORDER BY session_date DESC", (self.resident_id,)).fetchall()
        episodes = len(notes)
        if not facts and not episodes:
            return "I have nothing saved about you."
        lines = [f"- {f.key.replace('_', ' ')}: {f.value}" for f in facts]
        body = "\n".join(lines) if lines else "- no saved preferences"
        return (f"Here is everything I have saved about you:\n{body}\n"
                f"I also have {episodes} past session note(s). " + ("\n" + "\n".join("- " + n["summary"] for n in notes) + "\n" if notes else "") +
                f"Say 'forget <item>' and I will delete it.")

    def as_prompt_block(self, limit: int = 6) -> str:
        facts = self.facts()[:limit]
        if not facts:
            return ""
        return "Known preferences: " + "; ".join(
            f"{f.key}={f.value}" for f in facts
        )
