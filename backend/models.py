"""Data shapes — must match ARCHITECTURE.md §3 exactly."""
from pydantic import BaseModel


class TranscriptSegment(BaseModel):
    speaker_id: str
    text: str
    start_ts: float  # seconds from meeting start
    end_ts: float
    is_final: bool


class RollingContext(BaseModel):
    summary: str = ""
    recent_window: list[TranscriptSegment] = []
    last_summarized_ts: float = 0.0


class QAEvent(BaseModel):
    question: str
    answer: str
    asked_ts: float
    first_audio_ts: float  # for latency measurement (FR-12)
    model_used: str


class ActionItem(BaseModel):
    owner: str
    task: str


class WrapUp(BaseModel):
    summary: str
    decisions: list[str]
    action_items: list[ActionItem]
