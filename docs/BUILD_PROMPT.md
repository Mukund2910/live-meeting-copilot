# Kickoff prompt for Claude Code

Paste this as your first message in the project. It assumes `CLAUDE.md`, `docs/PRD.md`, and `docs/ARCHITECTURE.md` are in the repo.

---

You are building the Live Meeting Co-pilot. Before doing anything, read `CLAUDE.md`, `docs/PRD.md`, and `docs/ARCHITECTURE.md` in full. Treat the PRD and Architecture doc as the source of truth and `CLAUDE.md` as the rules for how to work.

We are building in the dependency order defined in `ARCHITECTURE.md` §6. We are currently on **Stage 1 (FR-1 → FR-2 → FR-3): the single-speaker path** — the agent joins a LiveKit room, subscribes to one participant's audio track, and transcribes it end to end with the segment carrying that participant's identity.

Do this now:

1. Confirm you have read the three docs and restate, in three or four sentences, the non-negotiable architectural decisions so I know you are aligned. Flag any conflict you see between them.
2. Propose the minimal repo structure for the Python backend (FastAPI + asyncio) and the React frontend, plus a `.env.example` listing every secret we will need (LiveKit, STT, LLM, TTS) with empty values.
3. Implement Stage 1 only. Put the STT provider behind a single swappable `STTSession` interface as required by `CLAUDE.md`. Do not scaffold later stages.
4. Tell me exactly how to run and verify Stage 1 on Windows (Python 3.11.5, Miniconda) — the commands, what a working run looks like, and how I confirm the transcript segment carries the correct speaker identity.

Constraints to hold the whole time:
- Per-track STT, never single-channel diarization.
- All LLM calls (later stages) go through the shared fallback-chain client — but we are not on the LLM stage yet, so don't build it now.
- Never hardcode rate-limit numbers.
- Free-tier LLM only; no Gemini Pro.
- Reference FR IDs in every commit.

Do not move to Stage 2 until I confirm Stage 1 runs end to end. When Stage 1 is verified, wait for me to say "proceed to Stage 2" before continuing.

---

## How to drive subsequent stages

For each later stage, use a short follow-up like:

> Stage 1 is verified and committed. Proceed to Stage 2 (FR-4 → FR-5): transcript assembly + live React transcript UI. Follow `ARCHITECTURE.md` §2.3 and §4 for the assembly service and concurrency model. Build it end to end, then tell me how to verify it with a deliberate two-speaker overlap. Do not start Stage 3.

Keep each stage gated on your own verification. If Claude proposes work from a later stage or a stretch goal (FR-13/14/15) while P0 work is open, stop it and point it back to the current stage.
