"""Offline checks for the pipeline logic (no network, no keys).

Run:  cd backend && python -m pytest -q
"""
import asyncio
import time
from types import SimpleNamespace

import pytest
from livekit.agents import stt as lk_stt

from assembly import Assembly
from context import RollingSummarizer
import llm
from llm import AllModelsFailed, FallbackLLM, Model, retry_hint
from models import TranscriptSegment
from qa import QA
from stt import LiveKitSTTSession
from wrapup import parse_wrapup


def seg(who: str, text: str, start: float, end: float, final: bool = True) -> TranscriptSegment:
    return TranscriptSegment(speaker_id=who, text=text, start_ts=start, end_ts=end, is_final=final)


async def noop_publish(msg: dict) -> None:
    pass


class FakeTTS:
    """Mirrors the livekit TTS surface: non-streaming providers raise on stream()."""

    def __init__(self, frames: list) -> None:
        self._frames = frames

    def stream(self):
        raise NotImplementedError

    def synthesize(self, text: str):
        return _agen([SimpleNamespace(frame=f) for f in self._frames])


class HTTPError(Exception):
    def __init__(self, code: int, msg: str = "") -> None:
        super().__init__(msg or f"HTTP {code}")
        self.code = code


def run(coro):
    return asyncio.run(coro)


# --- FR-3: per-track STT attribution + meeting-clock anchoring -------------

class FakeStream:
    def __init__(self, events: list) -> None:
        self._events, self.frames, self.flushed = events, 0, False

    def push_frame(self, frame) -> None:
        self.frames += 1

    def end_input(self) -> None: ...

    def flush(self) -> None:
        self.flushed = True

    async def aclose(self) -> None: ...

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for ev in self._events:
            await asyncio.sleep(0)
            yield ev


def test_email_validation_rejects_header_injection():
    """The address becomes an email header, so a newline in it is an attack.

    Anything that smuggles in a CR/LF could add its own Bcc: and quietly fan the
    meeting notes out to a stranger.
    """
    import mailer

    assert mailer.valid("someone@example.com")
    assert mailer.valid("first.last+tag@sub.example.co.uk")
    for bad in (
        "someone@example.com\nBcc: attacker@evil.com",
        "someone@example.com\rBcc: attacker@evil.com",
        "someone@example.com, attacker@evil.com",
        "no-at-sign",
        "spaces in@example.com",
        "trailing@example",
        "",
    ):
        assert not mailer.valid(bad), bad


def test_compose_bccs_everyone_and_attaches_the_transcript(monkeypatch):
    import mailer
    from models import ActionItem, WrapUp

    monkeypatch.setenv("SMTP_USER", "bot@example.com")
    monkeypatch.setenv("SMTP_FROM", "bot@example.com")
    wrap = WrapUp(
        summary="We agreed the budget.",
        decisions=["Ship on Friday"],
        action_items=[ActionItem(owner="Asha", task="Send the deck")],
    )
    transcript = [
        TranscriptSegment(speaker_id="Asha", text="Budget is five lakh.", start_ts=5.0, end_ts=7.0, is_final=True),
    ]
    msg = mailer.compose("standup", wrap, transcript, ["a@example.com", "b@example.com"])

    # Recipients go in Bcc: everyone gets the notes, nobody gets the guest list.
    assert msg["To"] == "bot@example.com"
    assert "a@example.com" in msg["Bcc"] and "b@example.com" in msg["Bcc"]
    assert "standup" in msg["Subject"]

    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "We agreed the budget." in body
    assert "Ship on Friday" in body
    assert "Asha: Send the deck" in body

    attachment = next(a for a in msg.iter_attachments())
    assert attachment.get_filename() == "transcript-standup.md"
    assert "Budget is five lakh." in attachment.get_content()


def test_provider_plugins_are_imported_at_module_scope():
    """A lazy plugin import inside make_provider()/make_tts() crashes every job.

    Plugin modules register themselves with livekit.agents on import, and
    registration raises off the main thread — which is where the job entrypoint
    runs. So the import has to happen while the module is imported, not when the
    factory is called. This asserts the import already happened, without needing
    a provider key to build anything.
    """
    import sys

    import qa
    import stt

    for mod, flag in ((stt, "STT_PROVIDER"), (qa, "TTS_PROVIDER")):
        plugin = "sarvam" if mod.SARVAM else {"STT_PROVIDER": "deepgram", "TTS_PROVIDER": "cartesia"}[flag]
        assert f"livekit.plugins.{plugin}" in sys.modules, f"{mod.__name__} imports its plugin lazily"


def test_stt_session_attributes_every_segment_to_its_track():
    def ev(kind, text, s, e):
        return lk_stt.SpeechEvent(type=kind, alternatives=[lk_stt.SpeechData(language="en", text=text, start_time=s, end_time=e)])

    events = [
        lk_stt.SpeechEvent(type=lk_stt.SpeechEventType.START_OF_SPEECH),
        ev(lk_stt.SpeechEventType.INTERIM_TRANSCRIPT, "hello", 0.1, 0.5),
        ev(lk_stt.SpeechEventType.FINAL_TRANSCRIPT, "hello team", 0.1, 0.9),
        ev(lk_stt.SpeechEventType.FINAL_TRANSCRIPT, "   ", 1.0, 1.1),  # empty -> dropped
        ev(lk_stt.SpeechEventType.INTERIM_TRANSCRIPT, "untimed", 0.0, 0.0),  # Sarvam interims carry no times
    ]
    provider = SimpleNamespace(stream=lambda: FakeStream(events))

    async def frames():
        for _ in range(3):
            yield object()

    async def go():
        t0 = time.time() - 10.0  # this track subscribed 10s into the meeting
        return [s async for s in LiveKitSTTSession(provider, "alice", t0).run(frames())]

    out = run(go())
    assert [s.speaker_id for s in out] == ["alice", "alice", "alice"]
    assert [s.is_final for s in out] == [False, True, False]
    assert 10.0 <= out[1].start_ts < 10.5 and out[1].text == "hello team"
    assert out[2].start_ts >= 10.0  # untimed interim lands at "now", not at 00:00


def test_language_lock_drops_a_drifted_final_and_room_noise():
    """A confident mis-detection rewrites a line into another script.

    Real meeting: Hindi speech came back tagged or-IN at 0.82 confidence, so the
    transcript carried a line of Odia nobody had said. One track is one person, so
    the first confident detection locks it.
    """
    def ev(kind, text, lang, conf):
        return lk_stt.SpeechEvent(
            type=kind,
            alternatives=[lk_stt.SpeechData(language=lang, text=text, start_time=0.0, end_time=1.0, confidence=conf)],
        )

    F = lk_stt.SpeechEventType.FINAL_TRANSCRIPT
    events = [
        ev(F, "theek hai budget", "hi-IN", 0.96),   # locks the track to hi-IN
        ev(F, "sundara heiki", "or-IN", 0.82),      # confident drift -> dropped
        ev(F, ".", "hi-IN", 0.9),                   # room noise -> dropped
        ev(F, "aur ye hamara option", "hi-IN", 0.94),
    ]
    provider = SimpleNamespace(stream=lambda: FakeStream(events))

    async def frames():
        for _ in range(2):
            yield object()

    async def go():
        return [seg async for seg in LiveKitSTTSession(provider, "mukund", time.time()).run(frames())]

    out = run(go())
    assert [s.text for s in out] == ["theek hai budget", "aur ye hamara option"]


def test_language_lock_waits_for_a_confident_detection():
    """A shaky first guess must not become the lock for the whole meeting."""
    def ev(text, lang, conf):
        return lk_stt.SpeechEvent(
            type=lk_stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[lk_stt.SpeechData(language=lang, text=text, start_time=0.0, end_time=1.0, confidence=conf)],
        )

    events = [ev("haan", "or-IN", 0.23), ev("budget kitna hai", "hi-IN", 0.95), ev("sundara", "or-IN", 0.9)]
    provider = SimpleNamespace(stream=lambda: FakeStream(events))

    async def frames():
        for _ in range(2):
            yield object()

    async def go():
        return [seg async for seg in LiveKitSTTSession(provider, "mukund", time.time()).run(frames())]

    out = run(go())
    # The 0.23 guess is kept but does not lock; hi-IN at 0.95 locks and the later
    # or-IN line is dropped.
    assert [s.text for s in out] == ["haan", "budget kitna hai"]


def test_final_without_provider_start_time_uses_speech_start_mark():
    # Sarvam's realtime API sends no start_s, only an end position and a VAD
    # start-of-speech event; ordering across speakers depends on recovering it.
    events = [
        lk_stt.SpeechEvent(type=lk_stt.SpeechEventType.START_OF_SPEECH),
        lk_stt.SpeechEvent(
            type=lk_stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[lk_stt.SpeechData(language="en", text="hello", start_time=0.0, end_time=9.0)],
        ),
    ]
    provider = SimpleNamespace(stream=lambda: FakeStream(events))

    async def frames():
        yield object()

    async def go():
        return [s async for s in LiveKitSTTSession(provider, "bob", time.time() - 30.0).run(frames())]

    out = run(go())
    assert 30.0 <= out[0].start_ts < 30.5  # speech start, not the meeting start
    assert out[0].end_ts == 39.0  # offset + provider's audio position


# --- FR-4: assembly ordering with overlap ----------------------------------

def test_assembly_interleaves_and_preserves_overlap():
    async def go():
        published: list[dict] = []

        async def pub(m: dict) -> None:
            published.append(m)

        asm = Assembly(pub)
        task = asyncio.create_task(asm.run())
        # Alice speaks 10-15s, Bob overlaps 12-13s; Bob's final arrives first.
        asm.submit(seg("bob", "wait, what?", 12.0, 13.0))
        asm.submit(seg("alice", "the budget is", 10.0, 12.0, final=False))
        asm.submit(seg("alice", "the budget is fifty thousand", 10.0, 15.0))
        asm.submit(seg("carol", "ok", 16.0, 16.5))
        await asyncio.sleep(0.01)
        task.cancel()
        return asm, published

    asm, published = run(go())
    assert [(s.speaker_id, s.start_ts) for s in asm.transcript] == [("alice", 10.0), ("bob", 12.0), ("carol", 16.0)]
    assert all(s.is_final for s in asm.transcript)  # interims never enter transcript state
    assert len(published) == 4  # but the UI sees them


# --- FR-7 / FR-11: fallback chain -------------------------------------------

def test_retry_hint_parsing():
    assert retry_hint(Exception("{'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '36s'}")) == 36.0
    assert retry_hint(SimpleNamespace(response=SimpleNamespace(headers={"retry-after": "7"}))) == 7.0
    assert retry_hint(Exception("nothing here")) is None


def make_chain(behaviours: dict[str, list], events: list) -> FallbackLLM:
    def model(name: str) -> Model:
        async def call(system: str, prompt: str, json_mode: bool) -> str:
            b = behaviours[name].pop(0) if behaviours[name] else "ok"
            if isinstance(b, Exception):
                raise b
            return b

        return Model(name, call)

    return FallbackLLM([model(n) for n in behaviours], events.append)


def test_429_cascades_to_next_model_using_provider_hint():
    events: list = []
    chain = make_chain({"flash": [HTTPError(429, "'retryDelay': '30s'")], "lite": ["from lite"]}, events)
    text, used = run(chain.complete("q"))
    assert (text, used) == ("from lite", "lite")
    backoff = next(e for e in events if e["kind"] == "backoff")
    assert backoff["model"] == "flash" and backoff["delay_s"] == 30.0
    # flash is still cooling down, so the next call goes straight to lite
    assert run(chain.complete("q"))[1] == "lite"


def test_exponential_backoff_without_hint_then_recovers():
    events: list = []
    chain = make_chain({"flash": [HTTPError(503), "recovered"], "lite": [HTTPError(500)] * 5}, events)
    text, used = run(chain.complete("q", deadline_s=10))
    assert (text, used) == ("recovered", "flash")
    assert [e["kind"] for e in events].count("backoff") >= 2
    assert any(e["kind"] == "wait" for e in events)


def test_simulated_rate_limit_is_visible_and_cascades():
    events: list = []
    chain = make_chain({"flash": [], "lite": []}, events)
    chain.simulate_rate_limit()
    _, used = run(chain.complete("q"))
    assert used == "lite"
    assert any(e["kind"] == "backoff" and e["status"] == 429 for e in events)


def test_non_retryable_and_invalid_output_cascade_then_fail():
    events: list = []
    chain = make_chain({"flash": [HTTPError(401)], "lite": ["not json"]}, events)
    with pytest.raises(AllModelsFailed):
        run(chain.complete("q", validate=parse_wrapup))


def test_gemini_walks_the_thinking_config_ladder(monkeypatch):
    # Gemini 3.5 rejects thinking_budget=0 with a 400 but accepts thinking_level.
    # Dropping the config altogether would "work" while leaving thinking on, which
    # measured 10-20s per call — so the ladder must stop at the level rung.
    calls: list = []

    class FakeModels:
        async def generate_content(self, *, model, contents, config):
            tc = config.thinking_config
            calls.append(tc)
            if tc is not None and tc.thinking_budget is not None:
                raise HTTPError(400, "Request contains an invalid argument.")
            return SimpleNamespace(text="hi")

    class FakeClient:
        aio = SimpleNamespace(models=FakeModels())

        def __init__(self, *a, **k) -> None: ...

    from google import genai

    monkeypatch.setattr(genai, "Client", FakeClient)
    m = llm._gemini("gemini-3.5-flash-lite")
    assert run(m.call("sys", "prompt", False)) == "hi"
    assert len(calls) == 2
    assert calls[0].thinking_budget == 0  # tried the 2.5-style knob first
    assert calls[1].thinking_level == "LOW"  # settled on the 3.5-style one
    run(m.call("sys", "prompt", False))  # remembers the working rung
    assert len(calls) == 3 and calls[2].thinking_level == "LOW"


def test_default_chain_is_four_distinct_gemini_models(monkeypatch):
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    monkeypatch.setattr(llm, "_gemini", lambda name: Model(name, None))
    names = [m.name for m in llm.from_env().models]
    assert len(names) == len(set(names)) == 4
    assert all(n.startswith("gemini-") for n in names)
    monkeypatch.setenv("GEMINI_MODELS", "gemini-a, gemini-b")
    assert [m.name for m in llm.from_env().models] == ["gemini-a", "gemini-b"]


def test_one_slow_model_cannot_eat_the_whole_deadline():
    # A model that hangs must not starve the rest of the chain: observed live as
    # a 20s stall on the primary, after which every fallback got a 1s window,
    # failed instantly, and the question went unanswered.
    async def slow(system: str, prompt: str, json_mode: bool) -> str:
        await asyncio.sleep(30)
        return "too late"

    async def fast(system: str, prompt: str, json_mode: bool) -> str:
        return "answered"

    events: list = []
    chain = FallbackLLM([Model("slow", slow), Model("fast", fast)], events.append)
    text, used = run(chain.complete("q", deadline_s=12))
    assert (text, used) == ("answered", "fast")
    assert any(e["kind"] == "deadline" and e["model"] == "slow" for e in events)


def test_gives_up_when_everything_cools_past_deadline():
    chain = make_chain({"flash": [HTTPError(429, "'retryDelay': '600s'")]}, [])
    with pytest.raises(AllModelsFailed):
        run(chain.complete("q", deadline_s=5))


# --- FR-6: rolling summary keeps context bounded -----------------------------

def test_summarizer_folds_settled_segments_and_bounds_context():
    async def go():
        asm = Assembly(noop_publish)
        asm.t0 = time.time() - 300  # 5 minutes into the meeting
        for i in range(0, 290, 10):
            asm._apply(seg("alice", f"point {i}", i, i + 5))
        prompts: list[str] = []

        async def call(system: str, prompt: str, json_mode: bool) -> str:
            prompts.append(prompt)
            return "SUMMARY v1"

        summ = RollingSummarizer(asm, FallbackLLM([Model("m", call)]), noop_publish, lambda: False, 90, 60)
        await summ.summarize_once()
        return asm, summ, prompts

    asm, summ, prompts = run(go())
    assert summ.summary == "SUMMARY v1"
    assert "point 280" in prompts[0]  # ended at 285 <= 300 - SETTLE_S
    ctx = summ.context()
    # after summarizing, only the trailing raw window remains, not the whole transcript
    assert 0 < len(ctx.recent_window) < len(asm.transcript)
    assert all(s.end_ts > asm.now() - 61 for s in ctx.recent_window)


# --- FR-8 / FR-9 / FR-12: push-to-ask Q&A ------------------------------------

def test_push_to_ask_answers_by_voice_and_measures_latency():
    async def go():
        published: list[dict] = []

        async def pub(m: dict) -> None:
            published.append(m)

        asm = Assembly(pub)
        asm_task = asyncio.create_task(asm.run())

        async def call(system: str, prompt: str, json_mode: bool) -> str:
            assert "QUESTION from bob: what was the budget" in prompt
            assert "fifty thousand" in prompt
            return "The budget is fifty thousand."

        chain = FallbackLLM([Model("m", call)])
        summ = RollingSummarizer(asm, chain, pub, lambda: False, 90, 120)
        frames: list = []
        voice = FakeTTS(["f1", "f2"])

        async def capture(f) -> None:
            frames.append(f)

        flushed: list[str] = []

        def flush(who: str) -> None:
            flushed.append(who)
            asm.submit(seg("bob", "what was the budget", asm.now() - 0.2, asm.now() + 0.1))

        qa = QA(asm, summ, chain, voice, SimpleNamespace(capture_frame=capture), pub, flush)
        asm.submit(seg("alice", "budget is fifty thousand", 0.0, 0.5))
        qa.ask_start("bob")
        await asyncio.sleep(0.05)  # Windows time.time() ticks ~15ms
        # No interim and no final yet: release must force a finalize to get the question.
        await qa.ask_end("bob")
        asm_task.cancel()
        return published, frames, flushed, qa

    published, frames, flushed, qa = run(go())
    assert flushed == ["bob"]  # pending interim forced a finalize
    assert frames == ["f1", "f2"]
    ev = next(m for m in published if m["type"] == "qa")
    assert ev["event"]["question"] == "what was the budget"
    assert ev["event"]["model_used"] == "m"
    assert 0 <= ev["latency_s"] < 1
    assert not qa.busy


def test_question_falls_back_to_interim_when_final_never_commits():
    async def go():
        published: list[dict] = []

        async def pub(m: dict) -> None:
            published.append(m)

        asm = Assembly(pub)
        task = asyncio.create_task(asm.run())

        async def call(system: str, prompt: str, json_mode: bool) -> str:
            return "Five lakh rupees."

        chain = FallbackLLM([Model("m", call)])
        summ = RollingSummarizer(asm, chain, pub, lambda: False, 90, 120)
        voice = FakeTTS(["f"])

        async def capture(f) -> None: ...

        qa = QA(asm, summ, chain, voice, SimpleNamespace(capture_frame=capture), pub, lambda who: None)
        qa.ask_start("bob")
        await asyncio.sleep(0.05)
        # Only an interim ever arrives — the provider's VAD has not committed yet.
        asm.submit(seg("bob", "what is the budget", asm.now(), asm.now(), final=False))
        await asyncio.sleep(0.01)
        t0 = time.monotonic()
        await qa.ask_end("bob")
        return published, time.monotonic() - t0

    published, elapsed = run(go())
    ev = next(m for m in published if m["type"] == "qa")
    assert ev["event"]["question"] == "what is the budget"
    assert elapsed < 3.0  # waited for the final, then moved on rather than dropping the question


async def _agen(items):
    for i in items:
        yield i


# --- FR-10: structured wrap-up is validated ----------------------------------

def test_parse_wrapup_accepts_fenced_json_and_rejects_bad_shape():
    w = parse_wrapup('```json\n{"summary": "s", "decisions": ["d"], "action_items": [{"owner": "alice", "task": "t"}]}\n```')
    assert w.action_items[0].owner == "alice"
    with pytest.raises(Exception):
        parse_wrapup('{"summary": "s"}')
