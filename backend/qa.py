"""Push-to-ask Q&A answered by voice (FR-8, FR-9, FR-12).

Push-to-ask, not wake phrase: no false triggers and no extra keyword model
(ARCHITECTURE §7). The question is the asker's own per-track transcript between
press and release, so it is attributed like everything else.
"""
import asyncio
import logging
import os
from collections.abc import Callable

from livekit import rtc
from livekit.agents import tts

from assembly import Assembly, Publish, render
from context import RollingSummarizer
from llm import AllModelsFailed, FallbackLLM
from models import QAEvent, TranscriptSegment

log = logging.getLogger("lmc.qa")

# Imported at module scope for the same reason as in stt.py: plugin registration
# must happen on the main thread, and make_tts() is called from the job entrypoint.
SARVAM = os.getenv("TTS_PROVIDER", "sarvam").lower() == "sarvam"
if SARVAM:
    from livekit.plugins import sarvam
else:
    from livekit.plugins import cartesia

# How long to wait after release for the STT to finalize the question's last words
# before falling back to the interim text. Spent inside the measured latency
# (NFR-1), but worth it: on code-mixed speech the interim at release read
# "Websit" where the final read "वेबसाइट प्रोजेक्ट का बजट कितना है?" — answering a
# truncated question fast is worse than answering the real one a second later.
FINAL_WAIT_S = float(os.getenv("QA_FINAL_WAIT_S", "2.0"))
# A final ending this close to the release counts as covering the whole question.
COVERED_GRACE_S = 0.3

SYSTEM = (
    "You are a meeting co-pilot answering a participant's spoken question during a "
    "live meeting. Answer only from the meeting context provided. If the context "
    "does not contain the answer, say so briefly. Answer in the same language and "
    "script the question was asked in, so it is spoken back the way the meeting is "
    "being held. Your answer will be spoken aloud: at most three short sentences, "
    "no markdown, no lists."
)


def make_tts() -> tts.TTS:
    """The one place the TTS provider is chosen; nothing downstream changes."""
    if SARVAM:
        return sarvam.TTS(
            # hi-IN reads both scripts correctly — a round-trip through STT came
            # back intact for Devanagari-mixed and Roman Hinglish answers alike —
            # so it covers whichever the model replies in. en-IN would not.
            target_language_code=os.getenv("SARVAM_TTS_LANGUAGE", "hi-IN"),
            speaker=os.getenv("SARVAM_TTS_SPEAKER") or None,  # default: bulbul:v3 "shubh"
        )

    # Sonic streams first audio fast, which is most of the NFR-1 budget.
    return cartesia.TTS(voice=os.getenv("CARTESIA_VOICE") or cartesia.tts.TTSDefaultVoiceId)


class QA:
    def __init__(
        self,
        asm: Assembly,
        summarizer: RollingSummarizer,
        llm: FallbackLLM,
        voice: tts.TTS,
        source: rtc.AudioSource,
        publish: Publish,
        flush_stt: Callable[[str], None],
    ) -> None:
        self._asm, self._summ, self._llm = asm, summarizer, llm
        self._tts, self._source, self._publish, self._flush_stt = voice, source, publish, flush_stt
        self._pressed_at: dict[str, float] = {}
        self._finalized: dict[str, asyncio.Event] = {}
        self._last_interim: dict[str, TranscriptSegment] = {}
        self._speak_lock = asyncio.Lock()  # one answer on the agent's track at a time
        self.in_flight = 0
        asm.listen(self._on_segment)

    @property
    def busy(self) -> bool:
        return self.in_flight > 0

    def _on_segment(self, seg: TranscriptSegment) -> None:
        if not seg.is_final:
            self._last_interim[seg.speaker_id] = seg
            return
        # A final supersedes the interim text it was built from.
        self._last_interim.pop(seg.speaker_id, None)
        if seg.speaker_id in self._finalized:
            self._finalized[seg.speaker_id].set()

    def _have_interim(self, speaker: str, pressed: float) -> bool:
        seg = self._last_interim.get(speaker)
        return seg is not None and seg.start_ts >= pressed - 0.5

    def ask_start(self, speaker: str) -> None:
        self._pressed_at[speaker] = self._asm.now()

    async def ask_end(self, speaker: str) -> None:
        pressed = self._pressed_at.pop(speaker, None)
        if pressed is None:
            return
        asked_ts = self._asm.now()  # question-end: latency is measured from here (FR-12)
        self.in_flight += 1
        try:
            # Wait only when no final yet covers speech up to the moment of release —
            # otherwise the question's last words get clipped, and waiting when the
            # transcript is already complete would just add latency.
            covered = any(
                s.speaker_id == speaker and s.end_ts >= asked_ts - COVERED_GRACE_S for s in self._asm.after(pressed)
            )
            if not covered:
                # Force the provider to finalize now rather than waiting on endpointing.
                ev = self._finalized[speaker] = asyncio.Event()
                self._flush_stt(speaker)
                try:
                    await asyncio.wait_for(ev.wait(), FINAL_WAIT_S)
                except asyncio.TimeoutError:
                    log.warning("no final transcript for %s within %.1fs", speaker, FINAL_WAIT_S)
                finally:
                    self._finalized.pop(speaker, None)
            parts = [
                s.text for s in self._asm.after(pressed) if s.speaker_id == speaker and s.start_ts >= pressed - 0.5
            ]
            # Providers that end turns on VAD can take seconds to commit the final —
            # longer than the answer latency budget. The interim text is already
            # accurate enough to answer from, so use it rather than making the
            # asker wait (or losing the question entirely).
            if self._have_interim(speaker, pressed):
                parts.append(self._last_interim[speaker].text)
            question = " ".join(parts).strip()
            if not question:
                await self._publish({"type": "qa_error", "speaker": speaker, "detail": "no question heard"})
                return
            await self._answer(speaker, question, asked_ts)
        finally:
            self.in_flight -= 1

    async def _speak(self, text: str) -> float:
        """Plays text on the agent's track; returns the meeting time of the first frame."""
        first_audio_ts = -1.0
        try:
            # Streaming starts audio well before synthesis finishes (~0.4s earlier
            # with Sarvam), which is a meaningful share of the NFR-1 budget.
            stream = self._tts.stream()
        except NotImplementedError:
            stream = None
        async with self._speak_lock:  # one answer on the agent's track at a time
            try:
                if stream is not None:
                    stream.push_text(text)
                    stream.flush()
                    stream.end_input()
                audio_source = stream if stream is not None else self._tts.synthesize(text)
                async for audio in audio_source:
                    if first_audio_ts < 0:
                        first_audio_ts = self._asm.now()
                    await self._source.capture_frame(audio.frame)
            except Exception:  # noqa: BLE001 — a TTS outage must not lose the text answer
                log.exception("TTS failed; answer is still shown in the UI")
            finally:
                if stream is not None:
                    await stream.aclose()
        return first_audio_ts

    async def _answer(self, speaker: str, question: str, asked_ts: float) -> None:
        ctx = self._summ.context()
        prompt = (
            f"ROLLING SUMMARY:\n{ctx.summary or '(no summary yet)'}\n\n"
            f"RECENT TRANSCRIPT:\n{render(ctx.recent_window) or '(empty)'}\n\n"
            f"CURRENT MEETING TIME: {int(self._asm.now() // 60)} min\n"
            f"QUESTION from {speaker}: {question}"
        )
        try:
            answer, model = await self._llm.complete(prompt, system=SYSTEM, deadline_s=20.0)
        except AllModelsFailed as e:
            answer, model = "Sorry, I can't reach a language model right now.", f"none ({e})"
        answer = answer.strip()

        first_audio_ts = await self._speak(answer)

        event = QAEvent(question=question, answer=answer, asked_ts=asked_ts, first_audio_ts=first_audio_ts, model_used=model)
        latency = first_audio_ts - asked_ts if first_audio_ts >= 0 else -1
        log.info("Q&A latency %.2fs (question-end -> first audio) via %s | Q: %s", latency, model, question)
        await self._publish({"type": "qa", "event": event.model_dump(), "speaker": speaker, "latency_s": round(latency, 3)})
