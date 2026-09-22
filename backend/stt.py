"""Per-track streaming STT (FR-3).

One STTSession is bound to exactly one participant's track, so every segment it
emits is attributed by construction — no diarization anywhere in this path.
"""
import asyncio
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
    # Swap Deepgram for Whisper by returning a different livekit STT here;
    # e.g. `stt.StreamAdapter(stt=openai.STT(), vad=silero.VAD.load())`.
    from livekit.plugins import deepgram

    # 300ms endpointing: the 25ms default fragments sentences into many tiny segments.
    return deepgram.STT(model="nova-3", endpointing_ms=300, interim_results=True)


class LiveKitSTTSession:
    """Wraps any livekit-agents streaming STT plugin behind STTSession."""

    def __init__(self, provider: stt.STT, speaker_id: str, meeting_t0: float) -> None:
        self._provider = provider
        self._speaker_id = speaker_id
        self._meeting_t0 = meeting_t0
        self._stream: stt.RecognizeStream | None = None

    def flush(self) -> None:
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
        try:
            async for ev in stream:
                if ev.type not in (stt.SpeechEventType.FINAL_TRANSCRIPT, stt.SpeechEventType.INTERIM_TRANSCRIPT):
                    continue
                if not ev.alternatives or not ev.alternatives[0].text.strip():
                    continue
                alt = ev.alternatives[0]
                yield TranscriptSegment(
                    speaker_id=self._speaker_id,
                    text=alt.text.strip(),
                    start_ts=round(offset + alt.start_time, 3),
                    end_ts=round(offset + alt.end_time, 3),
                    is_final=ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT,
                )
        finally:
            pump_task.cancel()
            self._stream = None
            await stream.aclose()
