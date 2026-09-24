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
# Below this there is no point starting a call, and no point cutting one short.
MIN_ATTEMPT_S = 3.0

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
                    remaining = give_up_at - time.monotonic()
                    if remaining < MIN_ATTEMPT_S:
                        raise AllModelsFailed(f"deadline of {deadline_s:.0f}s exhausted before {m.name} could be tried")
                    # Share what's left between the models still worth trying, so one
                    # slow model cannot eat the whole budget and leave the fallbacks a
                    # window too small to answer in — which defeats the point of a chain.
                    untried = max(len([x for x in self.models if x.name not in dead]), 1)
                    allotted = min(CALL_TIMEOUT_S, max(remaining / untried, MIN_ATTEMPT_S), remaining)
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

    # Thinking costs seconds and these tasks are recall, not reasoning — but model
    # generations disagree on how to turn it down: 2.5/3.1 take thinking_budget=0,
    # 3.5+ reject that with a 400 and want thinking_level instead. Leaving it on
    # is not an option (3.5-flash-lite: 1.0s with LOW, 10-20s without). Walk the
    # ladder once per model and remember, rather than keeping a model-name list
    # that would rot the way the PRD's model names did.
    ladder = [
        lambda: types.ThinkingConfig(thinking_budget=0),
        lambda: types.ThinkingConfig(thinking_level="LOW"),
        lambda: None,
    ]
    rung = 0

    def config(system: str, json_mode: bool, at: int) -> "types.GenerateContentConfig":
        return types.GenerateContentConfig(
            system_instruction=system or None,
            response_mime_type="application/json" if json_mode else None,
            thinking_config=ladder[at](),
        )

    async def call(system: str, prompt: str, json_mode: bool) -> str:
        nonlocal rung
        while True:
            try:
                resp = await client.aio.models.generate_content(
                    model=model, contents=prompt, config=config(system, json_mode, rung)
                )
                return resp.text or ""
            except Exception as e:
                if status_of(e) != 400 or rung >= len(ladder) - 1:
                    raise
                rung += 1
                log.info("%s rejected thinking config #%d; trying the next one", model, rung - 1)

    return Model(model, call)


# Free-tier Gemini models only. Ordered by measured p50 on this project's own
# Q&A prompt, since a slow link is useless inside the answer deadline:
#   3.6-flash 1.45s -> 3.5-flash-lite 1.01s -> 3.1-flash-lite 2.67s -> 3.8-flash 3.32s
# A full flash model leads for answer quality; the rest span three model
# generations and both flash/flash-lite families, so they draw on separate
# quota pools and a single model's outage or throttle cannot stall the meeting.
# Excluded by measurement: 3.5-flash (8-27s), 3.7-flash (503 at the time),
# and the whole 2.5 family, which Google now limits to prior users — that is
# exactly how the PRD's gemini-2.5-flash-lite came to 404.
DEFAULT_MODELS = "gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.8-flash"


def from_env(on_event: OnEvent = lambda e: None) -> FallbackLLM:
    names = [n.strip() for n in os.getenv("GEMINI_MODELS", DEFAULT_MODELS).split(",") if n.strip()]
    return FallbackLLM([_gemini(n) for n in names], on_event)
