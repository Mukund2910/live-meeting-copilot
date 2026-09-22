"""End-of-meeting summary + action items (FR-10).

JSON-first: the model's output is parsed and validated against WrapUp before
use; an invalid response counts as a failure and cascades down the chain.
"""
import re

from assembly import render
from context import RollingSummarizer
from llm import FallbackLLM
from models import WrapUp

SYSTEM = (
    "You produce the end-of-meeting record. Respond with JSON only, exactly this shape: "
    '{"summary": str, "decisions": [str], "action_items": [{"owner": str, "task": str}]}. '
    "summary: 3-6 sentences covering the topics discussed. decisions: things the group "
    "agreed on. action_items: concrete tasks with the person responsible, using speaker "
    'names from the transcript; use "unassigned" when no owner was stated. Do not invent '
    "anything that is not in the context."
)


def parse_wrapup(text: str) -> WrapUp:
    # Some models wrap JSON in a markdown fence even in JSON mode.
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text)
    return WrapUp.model_validate_json(text)


async def wrap_up(summarizer: RollingSummarizer, llm: FallbackLLM) -> tuple[WrapUp, str]:
    ctx = summarizer.context()
    prompt = (
        f"ROLLING SUMMARY:\n{ctx.summary or '(none)'}\n\n"
        f"TRANSCRIPT NOT YET SUMMARIZED:\n{render(ctx.recent_window) or '(none)'}"
    )
    text, model = await llm.complete(prompt, system=SYSTEM, json_mode=True, validate=parse_wrapup, deadline_s=120.0)
    return parse_wrapup(text), model
