"""Rolling summarizer + bounded context (FR-6).

Context handed to any LLM is `summary + recent_window`, never the full
transcript, so its size is flat regardless of meeting length.
"""
import asyncio
import logging
from collections.abc import Callable

from assembly import Assembly, Publish, render
from llm import AllModelsFailed, FallbackLLM
from models import RollingContext, TranscriptSegment

log = logging.getLogger("lmc.context")

# Finals can land ~1-2s after speech ends (STT endpointing), so only fold in
# segments that ended at least this long ago — otherwise a late final would
# fall behind last_summarized_ts and never be summarized.
SETTLE_S = 5.0
# ponytail: hard cap guards against unbounded growth if summarization keeps
# failing; raise it (or summarize more often) if Q&A misses recent detail.
MAX_RECENT_SEGMENTS = 200

SYSTEM = (
    "You maintain the running summary of a live meeting. Merge the new transcript "
    "into the existing summary. Preserve who said what, decisions, numbers, dates, "
    "owners of tasks, open questions, and the approximate [mm:ss] time each topic "
    "came up, so later questions like 'what did we decide ten minutes ago' can be "
    "answered. Drop filler. Plain text, at most 400 words."
)


class RollingSummarizer:
    def __init__(
        self,
        asm: Assembly,
        llm: FallbackLLM,
        publish: Publish,
        busy: Callable[[], bool],
        interval_s: float,
        window_s: float,
    ) -> None:
        self._asm, self._llm, self._publish, self._busy = asm, llm, publish, busy
        self.interval_s, self.window_s = interval_s, window_s
        self.summary = ""
        self.last_summarized_ts = 0.0
        self._lock = asyncio.Lock()

    def context(self) -> RollingContext:
        # Everything not yet folded into the summary, plus a trailing raw window
        # so very recent phrasing is available verbatim for Q&A.
        cutoff = min(self.last_summarized_ts, self._asm.now() - self.window_s)
        recent = self._asm.after(cutoff)[-MAX_RECENT_SEGMENTS:]
        return RollingContext(summary=self.summary, recent_window=recent, last_summarized_ts=self.last_summarized_ts)

    async def summarize_once(self) -> None:
        async with self._lock:
            cutoff = self._asm.now() - SETTLE_S
            new: list[TranscriptSegment] = [s for s in self._asm.after(self.last_summarized_ts) if s.end_ts <= cutoff]
            if not new:
                return
            prompt = f"EXISTING SUMMARY:\n{self.summary or '(none yet)'}\n\nNEW TRANSCRIPT:\n{render(new)}"
            try:
                text, model = await self._llm.complete(prompt, system=SYSTEM)
            except AllModelsFailed as e:
                # Not fatal: the unsummarized segments stay in recent_window and
                # get folded in next cycle.
                log.warning("summarization skipped this cycle: %s", e)
                return
            self.summary = text.strip()
            self.last_summarized_ts = max(s.end_ts for s in new)
            log.info("rolling summary updated via %s (%d new segments)", model, len(new))
            await self._publish({"type": "summary", "summary": self.summary, "model": model, "last_summarized_ts": self.last_summarized_ts})

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.interval_s)
            if self._busy():
                # Q&A has priority on the shared free-tier quota (ARCHITECTURE §4).
                log.info("Q&A in flight; deferring summarization one cycle")
                continue
            await self.summarize_once()
