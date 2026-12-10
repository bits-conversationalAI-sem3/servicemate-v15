"""LLM access with provider-reported counts and offline estimates.

One thin client serves every backend we care about, because they all speak the
OpenAI chat-completions shape or Ollama's:

    ollama      local open-weight models (llama3.1, qwen2.5) - the default
    openai      any OpenAI-compatible endpoint, set via base_url
    stub        deterministic offline double, for CI and unit tests

The stub exists so the test suite runs without a model server. It is NOT a
model; `is_real` is False and offline results must be labelled as such.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

import requests
# Offline-safe estimator; actual model counts are used when returned by the API.
# No tokenizer download at import time.
TOKEN_COUNT_METHOD = "utf8_bytes_div3_estimate"



def count_tokens(text: str) -> int:
    """Approximate local count for budgeting; not model-native tokenization."""
    return (len((text or "").encode("utf-8")) + 2) // 3


# INR per 1k tokens. Local models have zero per-token API charge, excluding
# electricity, hardware and hosting. Hosted rates below are illustrative only.
PRICING: dict[str, tuple[float, float]] = {
    "llama3.1:8b":      (0.0, 0.0),
    "llama3.2:3b":      (0.0, 0.0),
    "qwen2.5:3b":       (0.0, 0.0),
    "qwen2.5:7b":       (0.0, 0.0),
    "gpt-4o-mini":      (0.0125, 0.05),
    "stub":             (0.0, 0.0),
}


@dataclass
class LLMResponse:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    cost_inr: float
    is_real: bool = True
    raw: dict = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(
        self,
        model: str = "llama3.2:3b",
        provider: str = "ollama",
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: int = 120,
    ):
        if provider not in {"stub", "ollama", "openai"}:
            raise ValueError("Unknown provider")
        self.model = model
        self.provider = provider
        self.timeout = timeout
        self.api_key = api_key or os.getenv("LLM_API_KEY", "")
        self.base_url = (base_url or os.getenv(
            "LLM_BASE_URL",
            "http://localhost:11434" if provider == "ollama" else "https://api.openai.com/v1",
        )).rstrip("/")

    # ------------------------------------------------------------- public
    def complete(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 400,
        json_mode: bool = False,
    ) -> LLMResponse:
        prompt_tokens = count_tokens(system) + count_tokens(user)
        started = time.monotonic()
        raw = {}

        if self.provider == "stub":
            text = _stub_reply(user, json_mode)
            real = False
        elif self.provider == "ollama":
            text, raw = self._ollama(system, user, temperature, max_tokens, json_mode)
            real = True
        else:
            text, raw = self._openai(system, user, temperature, max_tokens, json_mode)
            real = True

        latency_ms = int((time.monotonic() - started) * 1000)
        completion_tokens = count_tokens(text)
        usage = raw.get("usage", {}) or {}
        measured = ("prompt_eval_count" in raw and "eval_count" in raw) or (
            "prompt_tokens" in usage and "completion_tokens" in usage)
        if measured:
            prompt_tokens = raw.get("prompt_eval_count", usage.get("prompt_tokens"))
            completion_tokens = raw.get("eval_count", usage.get("completion_tokens"))
        in_rate, out_rate = PRICING.get(self.model, (0.0, 0.0))
        cost = (prompt_tokens / 1000) * in_rate + (completion_tokens / 1000) * out_rate

        return LLMResponse(
            text=text,
            model=self.model if real else "stub",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            cost_inr=round(cost, 6),
            is_real=real,
            raw={"token_source": "provider" if measured else TOKEN_COUNT_METHOD},
        )

    def complete_logged(self, logger, step, system, user, **kwargs):
        started = time.monotonic()
        try:
            resp = self.complete(system, user, **kwargs)
        except LLMError:
            if logger:
                logger.llm_call(model=self.model, step=step, prompt_tokens=count_tokens(system)+count_tokens(user),
                                completion_tokens=0, latency_ms=int((time.monotonic()-started)*1000), cost_inr=0,
                                temperature=kwargs.get("temperature",0), is_real=self.provider!="stub",
                                token_source=TOKEN_COUNT_METHOD, ok=False)
            raise
        if logger:
            logger.llm_call(model=resp.model, step=step, prompt_tokens=resp.prompt_tokens,
                            completion_tokens=resp.completion_tokens, latency_ms=resp.latency_ms,
                            cost_inr=resp.cost_inr, temperature=kwargs.get("temperature",0), is_real=resp.is_real,
                            token_source=resp.raw.get("token_source",TOKEN_COUNT_METHOD))
        return resp

    def available(self) -> bool:
        if self.provider == "stub":
            return True
        try:
            if self.provider == "ollama":
                r = requests.get(f"{self.base_url}/api/tags", timeout=3)
                if r.status_code != 200:
                    return False
                models = r.json().get("models", [])
                return any(self.model in (m.get("name"), m.get("model")) for m in models)
            return bool(self.api_key) or self.base_url.startswith(("http://localhost:","http://127.0.0.1:"))
        except (requests.RequestException, ValueError, TypeError, AttributeError):
            return False

    def model_metadata(self) -> dict:
        """Record installed model digest/quantization, without exposing endpoint or keys."""
        if self.provider != "ollama":
            return {"provider": self.provider, "model": self.model}
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=3)
            response.raise_for_status()
            models = response.json().get("models", [])
            match = next(m for m in models if self.model in (m.get("name"), m.get("model")))
            details = match.get("details") or {}
            return {"provider":"ollama", "model":self.model, "digest":match.get("digest"),
                    "quantization":details.get("quantization_level"), "parameter_size":details.get("parameter_size"),
                    "format":details.get("format"), "batch_size":1, "metadata_source":"api/tags"}
        except (requests.RequestException, ValueError, TypeError, AttributeError, StopIteration):
            return {"provider":"ollama", "model":self.model, "metadata_source":"unavailable"}

    # ------------------------------------------------------------ backends
    def _ollama(self, system, user, temperature, max_tokens, json_mode) -> tuple[str, dict]:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if json_mode:
            payload["format"] = "json"
        try:
            r = requests.post(
                f"{self.base_url}/api/chat", json=payload, timeout=self.timeout
            )
            r.raise_for_status()
        except requests.RequestException as exc:
            raise LLMError(f"ollama call failed: {exc}") from exc
        try:
            raw = r.json()
            text = raw["message"]["content"]
            if not isinstance(text, str):
                raise ValueError("non-text content")
            return text, raw
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError("invalid Ollama response") from exc

    def _openai(self, system, user, temperature, max_tokens, json_mode) -> tuple[str, dict]:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            r = requests.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=self.timeout,
            )
            r.raise_for_status()
        except requests.RequestException as exc:
            raise LLMError(f"openai-compatible call failed: {exc}") from exc
        try:
            raw = r.json()
            text = raw["choices"][0]["message"]["content"]
            if not isinstance(text, str):
                raise ValueError("non-text content")
            return text, raw
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise LLMError("invalid compatible endpoint response") from exc


# --------------------------------------------------------------------- stub
_PATTERNS: list[tuple[str, str, dict]] = [
    (r"\bcancel\b",                      "cancel_booking",     {}),
    (r"\b(book|reserve)\b.*club",        "book_clubhouse",     {}),
    (r"\b(free|available|availability)\b", "check_availability", {}),
    (r"\b(due|dues|bill|outstanding)\b", "check_dues",         {}),
    (r"\b(complaint|leak|broken|not working|repair)\b", "raise_complaint", {}),
    (r"\bstatus\b",                      "complaint_status",   {}),
    (r"remember about me",               "memory_query",       {}),
    (r"\bforget\b",                      "forget_request",     {}),
]


def _stub_reply(user: str, json_mode: bool) -> str:
    """Deterministic keyword router, so tests do not need a model server.

    Only the final 'Resident:' line is inspected. A real model attends to the
    whole prompt, but matching keywords across the rules block and the
    few-shot examples would make the stub react to the prompt rather than to
    the user, which is not a useful test double.
    """
    if not json_mode:
        return "Acknowledged."

    turn = user.rsplit("Resident:", 1)[1] if "Resident:" in user else user
    low = turn.lower()

    intents = []
    slots = {}
    # Explicit preference, privacy and policy commands precede domain patterns.
    if re.search(r"remember about me|what.*remember", low):
        intents = ["memory_query"]
    elif "forget" in low:
        intents = ["forget_request"]
        if re.search(r"preferred slot|preference|morning|evening",low):
            slots["fact_key"] = "preferred_slot"
    elif re.search(r"\b(prefer|preference|remember my)\b", low) and re.search(r"\b(morning|evening)\b", low):
        intents = ["save_preference"]
        slots.update(fact_key="preferred_slot", fact_value=re.findall(r"\b(morning|evening)\b", low)[-1])
    elif re.search(r"current (?:society |clubhouse )?(?:rules|policy)|what.*cancellation fee|what.*deposit", low):
        intents = ["current_rules"]
    else:
        checks = [
            (r"\b(due|dues|outstanding|bill)\b", "check_dues"),
            (r"late fee", "explain_late_fee"),
            (r"\bcancel\b", "cancel_booking"),
            (r"\b(book|reserve)\b.*club|\bbook it\b", "book_clubhouse"),
            (r"\b(free|available|availability)\b", "check_availability"),
            (r"\bstatus\b|\bC-\d+\b", "complaint_status"),
            (r"\b(complaint|leak|leaking|broken|not working|repair)\b", "raise_complaint"),
        ]
        intents = [name for pattern,name in checks if re.search(pattern, low, re.I)]
        if "explain_late_fee" in intents and "check_dues" in intents: intents.remove("check_dues")
        if "complaint_status" in intents and "raise_complaint" in intents: intents.remove("raise_complaint")
    if m := re.search(r"(\d{4}-\d{2}-\d{2})", turn): slots["date"] = m.group(1)
    elif "tomorrow" in low:
        from datetime import date, timedelta
        if m := re.search(r"Session date: (\d{4}-\d{2}-\d{2})", user):
            slots["date"] = (date.fromisoformat(m.group(1)) + timedelta(days=1)).isoformat()
    if m := re.search(r"\b(\d{1,2}:\d{2})\b", turn): slots["time"] = m.group(1).zfill(5)
    elif "morning" in low: slots["time"] = "10:00"
    elif "evening" in low: slots["time"] = "17:00"
    for pattern,key in [(r"\bBK-\d+\b","booking_id"),(r"\bC-\d+\b","complaint_id"),(r"\bD-\d+\b","due_id")]:
        if m := re.search(pattern, turn, re.I): slots[key] = m.group().upper()
    if "raise_complaint" in intents and not re.fullmatch(r"\s*(?:please )?(?:raise|log|file) (?:a )?complaint[.!? ]*", low):
        slots["description"] = turn.strip()[:500]
        slots["category"] = next((c for c in ("lift","plumbing","electrical","security","housekeeping") if c in low), "other")
    confirmed = None
    if re.fullmatch(r"\s*(yes(?:[ ,]+(?:go ahead|please|confirm))?|confirm|go ahead|please do)[.! ]*", low): confirmed = True
    elif re.fullmatch(r"\s*(no(?:[ ,]+leave it)?|leave it|don't|do not)[.! ]*", low): confirmed = False
    return json.dumps({"intents": intents or ["out_of_scope"], "slots": slots,
                       "missing_slots": [], "confidence": 0.5,
                       "user_confirmed": confirmed, "rationale": "stub keyword match"})
