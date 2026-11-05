"""Per-track streaming STT (FR-3).

One STTSession is bound to exactly one participant's track, so every segment it
emits is attributed by construction — no diarization anywhere in this path.
"""
import asyncio
import logging
import os
import time
from collections.abc import AsyncIterable, AsyncIterator
from typing import Protocol

from livekit import rtc
from livekit.agents import stt

from models import TranscriptSegment

log = logging.getLogger("lmc.stt")

# Plugin modules register themselves with livekit.agents when they are imported,
# and registration is rejected off the main thread. The job entrypoint runs on a
# worker thread, so importing a plugin inside make_provider() crashes the job the
# moment a room is dispatched. Import at module scope instead: that happens on the
# main thread while the worker starts, long before any job exists.
SARVAM = os.getenv("STT_PROVIDER", "sarvam").lower() == "sarvam"
if SARVAM:
    from livekit.plugins import sarvam
else:
    from livekit.plugins import deepgram


# With language="auto" Sarvam re-detects the language on every single utterance,
# and a confident mis-detection rewrites a whole line into another script: Hindi
# speech came back as Odia ("or-IN") at 0.82 confidence in a real meeting. Each STT
# session is bound to one person's own track and people do not switch language
# mid-meeting, so the first confident detection locks the track and later finals
# claiming a different language are dropped rather than recorded as gibberish.
# Set STT_LANG_LOCK=0 to keep everything, or pin SARVAM_STT_LANGUAGE to skip
# detection altogether.
LANG_LOCK = os.getenv("STT_LANG_LOCK", "1").lower() not in ("0", "false", "no")
LANG_LOCK_CONFIDENCE = float(os.getenv("STT_LANG_LOCK_CONFIDENCE", "0.8"))


class STTSession(Protocol):
    """Swappable STT boundary. Callers never see the provider."""

    def run(self, frames: AsyncIterable[rtc.AudioFrame]) -> AsyncIterator[TranscriptSegment]: ...

    def flush(self) -> None:
        """Force the provider to finalize pending speech (used by push-to-ask)."""
        ...


def make_provider() -> stt.STT:
    """The one place the STT provider is chosen; nothing downstream changes."""
    if SARVAM:
        return sarvam.STTRealtime(
            # Tested on Hindi-English speech: "auto" + "codemix" renders Hindi in
            # Devanagari and English words in Latin ("तो चलो budget से start करते हैं"),
            # and leaves an all-English speaker's line untouched. "transcribe"
            # romanises the Hindi instead; language="hi-IN" pushes English words
            # into Devanagari ("बजट से स्टार्ट").
            language=os.getenv("SARVAM_STT_LANGUAGE", "auto"),
            mode=os.getenv("SARVAM_STT_MODE", "codemix"),
            # Sarvam sends no per-segment start times; this at least gets the end
            # times, and run() below recovers the start from the VAD mark.
            return_timestamps=True,
            # "manual" endpointing would leave turns open until we flush, which
            # never happens during ordinary meeting speech.
            endpointing="vad",
            # Measured: final lands 1.87s after speech ends at the default, 0.82s
            # at 400ms. A question can't be answered before its final arrives.
            vad_min_silence_ms=int(os.getenv("SARVAM_VAD_SILENCE_MS", "400")),
            # The endpoint defaults to 0.3, which lets a voice across the room or a
            # keyboard open a turn — and whatever opens a turn on your track is
            # attributed to you. Raising the bar is the cheapest way to keep other
            # people's speech out of your line. Lower it if your own soft speech
            # starts getting clipped.
            vad_sot_threshold=float(os.getenv("SARVAM_VAD_THRESHOLD", "0.5")),
            # A turn has to contain this much speech before it counts, which is what
            # stops a cough or a door becoming a transcript line like "." or "Music".
            vad_min_speech_ms=int(os.getenv("SARVAM_VAD_MIN_SPEECH_MS", "300")),
            sample_rate=16000,
        )

    return deepgram.STT(
        model=os.getenv("DEEPGRAM_MODEL", "nova-3"),
        language=os.getenv("DEEPGRAM_LANGUAGE", "en"),
        # 300ms: the plugin's 25ms default chops sentences into many tiny
        # segments, which makes the transcript noisy and the summaries repetitive.
        endpointing_ms=int(os.getenv("DEEPGRAM_ENDPOINTING_MS", "300")),
        interim_results=True,
    )


class LiveKitSTTSession:
    """Wraps any livekit-agents streaming STT plugin behind STTSession."""

    def __init__(self, provider: stt.STT, speaker_id: str, meeting_t0: float) -> None:
        self._provider = provider
        self._speaker_id = speaker_id
        self._meeting_t0 = meeting_t0
        self._stream: stt.RecognizeStream | None = None
        self._language: str | None = None  # locked by the first confident final

    def _keep(self, alt: stt.SpeechData) -> bool:
        """False when this final drifted to a language the speaker is not using."""
        if self._language is None:
            if alt.confidence >= LANG_LOCK_CONFIDENCE:
                self._language = alt.language
                log.info("%s: language locked to %s", self._speaker_id, alt.language)
            return True
        if alt.language == self._language:
            return True
        log.warning(
            "%s: dropped a %s final (confidence %.2f) on a %s track: %r",
            self._speaker_id, alt.language, alt.confidence, self._language, alt.text[:60],
        )
        return False

    def flush(self) -> None:
        # Note: with Sarvam under VAD endpointing this flushes audio but does not
        # force a turn end; the caller's wait-for-final covers that case.
        if self._stream:
            self._stream.flush()

    async def run(self, frames: AsyncIterable[rtc.AudioFrame]) -> AsyncIterator[TranscriptSegment]:
        stream = self._stream = self._provider.stream()
        # Provider timestamps are relative to stream start; anchoring them to the
        # meeting clock is what makes cross-speaker overlap ordering meaningful.
        offset = time.time() - self._meeting_t0

        async def pump() -> None:
            async for frame in frames:
                stream.push_frame(frame)
            stream.end_input()

        pump_task = asyncio.create_task(pump())
        speech_started_at: float | None = None
        try:
            async for ev in stream:
                now = time.time() - self._meeting_t0
                if ev.type == stt.SpeechEventType.START_OF_SPEECH:
                    speech_started_at = now
                    continue
                if ev.type not in (stt.SpeechEventType.FINAL_TRANSCRIPT, stt.SpeechEventType.INTERIM_TRANSCRIPT):
                    continue
                if not ev.alternatives or not ev.alternatives[0].text.strip():
                    continue
                alt = ev.alternatives[0]
                # Room noise finalises as bare punctuation ("." or "।"); that is not
                # something anybody said.
                if not any(c.isalnum() for c in alt.text):
                    continue
                is_final = ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT
                if is_final and LANG_LOCK and alt.language and not self._keep(alt):
                    continue
                # Ordering across speakers (FR-4) needs a real utterance start. Sarvam's
                # realtime API sends none, so fall back to the VAD start-of-speech mark;
                # without this every segment would sort to the track's join time.
                if alt.start_time:
                    start_ts = offset + alt.start_time
                elif is_final and speech_started_at is not None:
                    start_ts = speech_started_at
                else:
                    start_ts = now
                end_ts = offset + alt.end_time if alt.end_time else now
                if is_final:
                    speech_started_at = None
                yield TranscriptSegment(
                    speaker_id=self._speaker_id,
                    text=alt.text.strip(),
                    start_ts=round(start_ts, 3),
                    end_ts=round(max(end_ts, start_ts), 3),
                    is_final=is_final,
                )
        finally:
            pump_task.cancel()
            self._stream = None
            await stream.aclose()
