"""Transcript assembly service (FR-4).

The single writer of ordered transcript state. STT tasks only `submit()`; the
`run()` loop is the one place the transcript list is mutated, so ordering is
deterministic and there are no cross-task races (ARCHITECTURE §4).
"""
import asyncio
import bisect
import time
from collections.abc import Awaitable, Callable

from models import TranscriptSegment

Publish = Callable[[dict], Awaitable[None]]


class Assembly:
    def __init__(self, publish: Publish) -> None:
        self.t0 = time.time()  # meeting clock origin; every start_ts is relative to it
        self.transcript: list[TranscriptSegment] = []  # finals, ordered by start_ts
        self._queue: asyncio.Queue[TranscriptSegment] = asyncio.Queue()
        self._publish = publish
        self._listeners: list[Callable[[TranscriptSegment], None]] = []

    def now(self) -> float:
        return time.time() - self.t0

    def submit(self, seg: TranscriptSegment) -> None:
        self._queue.put_nowait(seg)

    def listen(self, cb: Callable[[TranscriptSegment], None]) -> None:
        self._listeners.append(cb)

    def after(self, ts: float) -> list[TranscriptSegment]:
        return [s for s in self.transcript if s.end_ts > ts]

    def _apply(self, seg: TranscriptSegment) -> None:
        if seg.is_final:
            # Overlapping speech is kept as separate lines ordered by start time,
            # never merged or dropped (ARCHITECTURE §2.3).
            bisect.insort(self.transcript, seg, key=lambda s: s.start_ts)
        for cb in self._listeners:
            cb(seg)

    async def run(self) -> None:
        while True:
            seg = await self._queue.get()
            self._apply(seg)
            # Interims go to the UI only — they are never part of transcript state.
            await self._publish({"type": "segment", "segment": seg.model_dump()})


def fmt_ts(ts: float) -> str:
    return f"{int(ts // 60):02d}:{int(ts % 60):02d}"


def render(segs: list[TranscriptSegment]) -> str:
    return "\n".join(f"[{fmt_ts(s.start_ts)}] {s.speaker_id}: {s.text}" for s in segs)
