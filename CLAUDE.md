# CLAUDE.md — Live Meeting Co-pilot

This file is the standing context and guardrail for any Claude session working on this project. Read it fully before writing code. `docs/PRD.md` and `docs/ARCHITECTURE.md` are the authoritative specs; this file tells you how to work within them.

## What this project is

A voice agent that joins a live LiveKit meeting, transcribes every participant with correct speaker attribution in real time (including overlapping speech), answers spoken questions mid-meeting from the running transcript, and produces a structured summary + action items at the end.

## Non-negotiable architectural decisions (do not "improve" these away)

1. **Speaker attribution is per-track, not diarization.** Subscribe to each participant's audio track separately and run one STT session per track. Attribution comes from the wiring. Do **not** mix audio into one channel and attempt to separate voices — that is explicitly out of scope for the MVP and is documented as a stretch goal only.
2. **Context is a rolling summary + recent raw window, never the full transcript.** Never feed the entire growing transcript into an LLM call. Summarize on a debounced interval and keep the context bounded.
3. **All LLM calls go through the shared fallback-chain client.** Never call an LLM SDK directly from a feature module. The chain is four free-tier Gemini models, set by `GEMINI_MODELS` and defaulted in `backend/llm.py`: `gemini-3.6-flash` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-3.8-flash`, ordered by measured p50 on this project's own Q&A prompt, with adaptive backoff on 429/5xx. Three generations and both the flash and flash-lite families means independent quota pools, so no second provider is needed. Do **not** reintroduce the 2.5 family: Google limits it to projects that already used it, so `gemini-2.5-flash-lite` returns 404 here.
4. **Never hardcode rate-limit numbers.** Read the error response and back off adaptively. Free-tier quotas change without notice; assumed RPM/RPD values will rot.
5. **A single assembly service owns transcript ordering.** Per-track STT tasks emit segments; only the assembly service writes ordered transcript state. This prevents races.
6. **Free-tier LLM only for the MVP.** Do not write code that assumes a paid tier or Gemini Pro. Pro is paid-only and out of scope.

## How to work

- **Follow the build order in `ARCHITECTURE.md` §6.** Get each stage running end to end before starting the next. Do not scaffold FR-8 while FR-3 is still stubbed.
- **Reference requirements by ID** (FR-1 … FR-15) in commits and PRs so work traces back to the PRD.
- **One STT provider behind an abstraction.** Sarvam is the default (streaming, code-mix); Deepgram is switchable via `STT_PROVIDER`. Both sit behind the single `STTSession` interface so the provider is swappable without touching callers. Plugin modules must be imported at **module scope** in `stt.py`/`tts.py` — the SDK rejects plugin registration off the main thread, and job entrypoints run on worker threads.
- **Async isolation.** Each per-track STT session is its own asyncio task. No shared mutable transcript state outside the assembly service.
- **Measure latency** (FR-12) as soon as the Q&A path exists — don't add it as an afterthought.
- **Log every fallback/backoff** (FR-11) from the moment the LLM client exists.

## Environment

- Windows + Miniconda; the `lmc` conda env is the only one with the project's deps.
- No GPU assumed. If a component wants a GPU (e.g. local Whisper large), prefer the hosted/streaming path or a smaller model.
- Secrets (LiveKit keys, Sarvam, Gemini, and the `SMTP_*` values) go in a `.env` that is **git-ignored**. Never commit credentials. Provide a `.env.example` with empty keys instead.
- The demo is served from one laptop behind an HTTPS tunnel, not deployed. Remote joins need HTTPS (`getUserMedia` requires a secure context) and the **built** frontend, not the dev server. See `docs/ARCHITECTURE.md` §7.1 and `docs/DEMO_RUNBOOK.md`.

## Coding conventions

- Type hints on all function signatures. Small, single-responsibility modules.
- Data shapes match `ARCHITECTURE.md` §3 exactly (`TranscriptSegment`, `RollingContext`, `QAEvent`, `WrapUp`).
- Structured LLM outputs (summary, action items) are JSON-first, parsed and validated before use — never trust free-form model text for structured fields.
- Comments explain *why* (the design constraint), not *what* the line does.

## Definition of done for a stage

A stage is done when it runs end to end against a real LiveKit room (or a scripted local room), the relevant FRs demonstrably pass, and it is committed with the FR IDs referenced. A stage with a stubbed dependency is not done.

## When you are unsure

State the ambiguity and the trade-off, propose the option that keeps the MVP small and defensible, and proceed — matching the "start simple, note the stretch path" stance in `ARCHITECTURE.md` §7. Do not silently expand scope into stretch goals (FR-13/14/15) while P0 work is incomplete.

## What NOT to do

- Do not attempt single-channel diarization in the MVP.
- Do not build cross-meeting memory or external task-tool integration until all P0 FRs pass.
- Do not add persistence, auth, or multi-tenant features — this is a single-session MVP.
- Do not reduce Turnitin/AI-detection or otherwise; this is a build project, not a writing one.
