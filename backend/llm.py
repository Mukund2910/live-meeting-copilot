"""Shared LLM fallback-chain client (FR-7, FR-11).

Every LLM call in the system goes through `FallbackLLM.complete`. On 429/5xx a
model is put on cooldown and the call cascades to the next model immediately
(latency matters for Q&A). Cooldown length comes from the provider's own retry
hint when it sends one, else exponential backoff — no RPM/RPD numbers are
assumed anywhere, because free-tier quotas change without notice.
"""
import asyncio
import logging
import os
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

log = logging.getLogger("lmc.llm")

# Backoff shape, not quota: how fast we retreat when a model says "slow down".
BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 60.0
CALL_TIMEOUT_S = 30.0

Call = Callable[[str, str, bool], Awaitable[str]]  # (system, prompt, json_mode) -> text
OnEvent = Callable[[dict], None]


@dataclass
class Model:
    name: str
    call: Call


class AllModelsFailed(Exception):
    pass


class SimulatedRateLimit(Exception):
    """Injected on demand to demo FR-11; travels the exact same path as a real 429."""

    code = 429


def status_of(e: BaseException) -> int | None:
    if isinstance(e, asyncio.TimeoutError):
        return 504
    for attr in ("code", "status_code"):
        v = getattr(e, attr, None)
        if isinstance(v, int):
            return v
    return None


def retry_hint(e: BaseException) -> float | None:
    """Seconds the provider asked us to wait, if it said so."""
    headers = getattr(getattr(e, "response", None), "headers", None) or {}
    try:
        if "retry-after" in headers:
            return float(headers["retry-after"])
    except (TypeError, ValueError):
        pass
    # Gemini puts google.rpc.RetryInfo in the error body: 'retryDelay': '36s'
    m = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", str(e))
    return float(m.group(1)) if m else None


class FallbackLLM:
    def __init__(self, models: list[Model], on_event: OnEvent = lambda e: None) -> None:
        self.models = models
        self._on_event = on_event
        self._cooldown_until: dict[str, float] = {m.name: 0.0 for m in models}
        self._failures: dict[str, int] = {m.name: 0 for m in models}
        self._simulate = 0

    def simulate_rate_limit(self) -> None:
        self._simulate += 1
        self._emit("simulate_armed", self.models[0].name, "next call to the first available model will get a synthetic 429")

    def _emit(self, kind: str, model: str, detail: str, **extra: object) -> None:
        ev = {"kind": kind, "model": model, "detail": detail, **extra}
        log.warning("LLM %s [%s] %s", kind, model, detail)
        self._on_event(ev)

    def _backoff(self, name: str, e: BaseException, status: int) -> None:
        self._failures[name] += 1
        hint = retry_hint(e)
        if hint is not None:
            delay, source = hint, "provider retry hint"
        else:
            delay = min(BACKOFF_BASE_S * 2 ** (self._failures[name] - 1), BACKOFF_CAP_S)
            delay += random.uniform(0, delay * 0.25)
            source = f"exponential, failure #{self._failures[name]}"
        self._cooldown_until[name] = time.monotonic() + delay
        self._emit("backoff", name, f"HTTP {status}; cooling down {delay:.1f}s ({source})", delay_s=round(delay, 2), status=status)

    async def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        json_mode: bool = False,
        validate: Callable[[str], object] | None = None,
        deadline_s: float = 60.0,
    ) -> tuple[str, str]:
        """Returns (text, model_name). Raises AllModelsFailed past the deadline."""
        give_up_at = time.monotonic() + deadline_s
        dead: set[str] = set()  # non-retryable for this call (bad key, bad output, ...)
        previous: str | None = None
        while True:
            for m in self.models:
                if m.name in dead or self._cooldown_until[m.name] > time.monotonic():
                    continue
                if previous and previous != m.name:
                    self._emit("fallback", m.name, f"cascading from {previous}")
                previous = m.name
                try:
                    if self._simulate:
                        self._simulate -= 1
                        raise SimulatedRateLimit("simulated 429 (FR-11 demo)")
                    remaining = max(give_up_at - time.monotonic(), 1.0)
                    allotted = min(CALL_TIMEOUT_S, remaining)
                    text = await asyncio.wait_for(m.call(system, prompt, json_mode), allotted)
                    if validate:
                        validate(text)
                except Exception as e:  # noqa: BLE001 — every failure must cascade, not crash the meeting
                    status = status_of(e)
                    if isinstance(e, asyncio.TimeoutError) and allotted < CALL_TIMEOUT_S:
                        # We cut the call short to respect this caller's deadline. That is
                        # our constraint, not the model misbehaving — skip it for the rest
                        # of this call but do not cool it down for later ones.
                        dead.add(m.name)
                        self._emit("deadline", m.name, f"call cut short after {allotted:.1f}s by this request's deadline")
                    elif status is not None and (status == 429 or status >= 500):
                        self._backoff(m.name, e, status)
                    else:
                        dead.add(m.name)
                        self._emit("error", m.name, f"{type(e).__name__}: {str(e)[:200]}")
                    continue
                self._failures[m.name] = 0
                return text, m.name

            live = [n for n in self._cooldown_until if n not in dead]
            if not live:
                raise AllModelsFailed("every model returned a non-retryable error")
            wait = min(self._cooldown_until[n] for n in live) - time.monotonic()
            if time.monotonic() + max(wait, 0) > give_up_at:
                raise AllModelsFailed(f"all models cooling down beyond the {deadline_s:.0f}s deadline")
            self._emit("wait", "*", f"all models cooling down; waiting {max(wait, 0):.1f}s")
            await asyncio.sleep(max(wait, 0.05))


def _gemini(model: str) -> Model:
    from google import genai
    from google.genai import types

    client = genai.Client()  # reads GEMINI_API_KEY / GOOGLE_API_KEY; SDK retries off by default
    # Thinking adds seconds of latency and these tasks are recall, not reasoning —
    # but model generations differ on whether they accept being told to skip it
    # (Gemini 3.5 rejects thinking_budget=0 with a 400). Learn it per model rather
    # than keeping a list of model names that would rot.
    disable_thinking = True

    def config(system: str, json_mode: bool, thinking: bool) -> "types.GenerateContentConfig":
        return types.GenerateContentConfig(
            system_instruction=system or None,
            response_mime_type="application/json" if json_mode else None,
            thinking_config=types.ThinkingConfig(thinking_budget=0) if thinking else None,
        )

    async def call(system: str, prompt: str, json_mode: bool) -> str:
        nonlocal disable_thinking
        try:
            resp = await client.aio.models.generate_content(
                model=model, contents=prompt, config=config(system, json_mode, disable_thinking)
            )
        except Exception as e:
            if not (disable_thinking and status_of(e) == 400):
                raise
            disable_thinking = False
            log.info("%s rejected thinking_budget=0; retrying without it", model)
            resp = await client.aio.models.generate_content(
                model=model, contents=prompt, config=config(system, json_mode, False)
            )
        return resp.text or ""

    return Model(model, call)


def _groq(model: str) -> Model:
    from groq import AsyncGroq

    client = AsyncGroq(max_retries=0)  # the chain owns retries, not the SDK

    async def call(system: str, prompt: str, json_mode: bool) -> str:
        resp = await client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            response_format={"type": "json_object"} if json_mode else None,
        )
        return resp.choices[0].message.content or ""

    return Model(f"groq/{model}", call)


def from_env(on_event: OnEvent = lambda e: None) -> FallbackLLM:
    # Free-tier models only (CLAUDE.md #6). Names are env-overridable because
    # Google retires model versions; the chain shape is fixed.
    models = [
        _gemini(os.getenv("GEMINI_PRIMARY_MODEL", "gemini-2.5-flash")),
        # gemini-2.5-flash-lite (the PRD's choice) now 404s for new API keys.
        # Of the replacements, 3.1-flash-lite measured 4-8s per call against
        # 3.5-flash-lite's 2-20s, and a fallback that slow would miss the Q&A
        # deadline — so predictability wins here over being newest.
        _gemini(os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite")),
    ]
    if os.getenv("GROQ_API_KEY"):
        models.append(_groq(os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")))
    return FallbackLLM(models, on_event)
