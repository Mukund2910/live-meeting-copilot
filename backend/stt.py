"""Per-track streaming STT (FR-3).

One STTSession is bound to exactly one participant's track, so every segment it
emits is attributed by construction — no diarization anywhere in this path.
"""
import asyncio
import os
import time
from collections.abc import AsyncIterable, AsyncIterator
from typing import Protocol

from livekit import rtc
from livekit.agents import stt

from models import TranscriptSegment


class STTSession(Protocol):
    """Swappable STT boundary. Callers never see the provider."""

    def run(self, frames: AsyncIterable[rtc.AudioFrame]) -> AsyncIterator[TranscriptSegment]: ...

    def flush(self) -> None:
        """Force the provider to finalize pending speech (used by push-to-ask)."""
        ...


def make_provider() -> stt.STT:
    # Swapping providers is this function only; nothing downstream changes.
    # e.g. `deepgram.STT(model="nova-3", endpointing_ms=300)`.
    from livekit.plugins import sarvam

    return sarvam.STTRealtime(
        language=os.getenv("SARVAM_STT_LANGUAGE", "en-IN"),
        # Without this, finals come back with start_time 0.0 and every segment
        # would sort to the same instant — overlap ordering (FR-4) depends on it.
        return_timestamps=True,
        # Server-side VAD marks turn ends. "manual" would leave turns open until
        # we flush, which never happens during ordinary meeting speech.
        endpointing="vad",
        # Measured: the final lands 1.87s after speech ends at the default, 0.82s
        # at 400ms, 0.58s at 200ms. A question cannot be answered before its final
        # arrives, so this is latency (FR-12) — but going much lower starts
        # splitting ordinary sentences at mid-thought pauses.
        vad_min_silence_ms=int(os.getenv("SARVAM_VAD_SILENCE_MS", "400")),
        sample_rate=16000,
    )


class LiveKitSTTSession:
    """Wraps any livekit-agents streaming STT plugin behind STTSession."""

    def __init__(self, provider: stt.STT, speaker_id: str, meeting_t0: float) -> None:
        self._provider = provider
        self._speaker_id = speaker_id
        self._meeting_t0 = meeting_t0
        self._stream: stt.RecognizeStream | None = None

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
                is_final = ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT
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
