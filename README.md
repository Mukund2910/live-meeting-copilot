# Live Meeting Co-pilot

A real-time, speaker-attributed voice agent for live meetings. It joins a LiveKit room, transcribes every participant with correct attribution (including overlapping speech), answers spoken questions mid-meeting from the running transcript, and produces a structured summary and action items when the meeting ends.

## Documents

- **[`docs/PRD.md`](docs/PRD.md)** — product requirements, functional requirements (FR IDs), success criteria, risks.
- **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)** — system design, component responsibilities, the architecture diagram (Mermaid), data shapes, concurrency model, build order.
- **[`CLAUDE.md`](CLAUDE.md)** — standing guardrails for building this with Claude Code.
- **[`docs/BUILD_PROMPT.md`](docs/BUILD_PROMPT.md)** — the kickoff prompt and how to drive each build stage.

> The Mermaid diagram in `ARCHITECTURE.md` renders directly on GitHub and in VS Code with a Mermaid preview extension.

## Core design decisions (in one breath)

1. **Per-track STT, not diarization** — attribution comes from LiveKit's per-participant tracks, sidestepping the unsolved single-channel overlap problem.
2. **Rolling summary + recent window, not full transcript** — context stays bounded regardless of meeting length.
3. **LLM fallback chain with adaptive backoff** — four free-tier Gemini models, no hardcoded quota numbers.

### The fallback chain (`GEMINI_MODELS`)

Gemini-only, four links, ordered by measured p50 on this project's own Q&A prompt — a link slower than the answer deadline is no use as a fallback:

| # | model | p50 | why it's here |
|---|-------|-----|----------------|
| 1 | `gemini-3.6-flash` | 1.45s | full flash model leads, for answer and extraction quality |
| 2 | `gemini-3.5-flash-lite` | 1.01s | fastest measured; Google's recommended model for new projects |
| 3 | `gemini-3.1-flash-lite` | 2.67s | older lite generation, separate quota pool |
| 4 | `gemini-3.8-flash` | 3.32s | most capable, newest, last resort |

Leading with `gemini-3.5-flash-lite` instead saves ~0.4s per answer; it extracted the same action items in testing but one fewer decision. Swap the order in `GEMINI_MODELS` if latency matters more than extraction depth for your demo.

Four generations and both families means a single model's throttle or outage cannot stall the meeting. Excluded by measurement: `gemini-3.5-flash` (8–27s), `gemini-3.7-flash` (503 when tested), and the whole **2.5 family** — Google now limits 2.5 access to projects that already used it, which is why the PRD's `gemini-2.5-flash-lite` returns 404 here.

> **Turning thinking down is model-specific.** 2.5/3.1 take `thinking_budget=0`; 3.5+ reject that with a 400 and want `thinking_level` instead. Leaving it on is not an option — `gemini-3.5-flash-lite` measures 1.0s with `LOW` and 10–20s without. `backend/llm.py` walks that ladder once per model and remembers, instead of carrying model names that rot.

This supersedes the model list in `docs/PRD.md` / `docs/ARCHITECTURE.md`, which predates these releases; the chain's *shape* (primary → fallbacks, adaptive backoff, free tier only) is unchanged.

## Stack

LiveKit (+ Agents SDK) · Sarvam streaming STT + TTS · Gemini 3.x Flash / Flash-Lite chain · Python 3.11.5 (FastAPI + asyncio) · React + LiveKit JS.

STT and TTS both come from Sarvam (`saaras:v3-realtime` / `bulbul:v3`), chosen for Indian-language and Indian-English meetings. Each sits behind one factory function — `make_provider()` in `backend/stt.py` and `make_tts()` in `backend/qa.py` — so switching back to Deepgram/Cartesia is a one-line change in each.

## Layout

| File | Requirement |
|------|-------------|
| `backend/agent.py` | FR-1, FR-2 — joins the room, one STT task per human audio track, data-channel wiring |
| `backend/stt.py` | FR-3 — `STTSession` interface; Sarvam realtime STT behind it |
| `backend/assembly.py` | FR-4 — single writer of the ordered transcript |
| `backend/context.py` | FR-6 — debounced rolling summarizer, bounded `RollingContext` |
| `backend/llm.py` | FR-7, FR-11 — fallback chain, adaptive backoff, simulated 429 |
| `backend/qa.py` | FR-8, FR-9, FR-12 — push-to-ask, Sarvam TTS, latency logging |
| `backend/wrapup.py` | FR-10 — JSON-validated summary, decisions, action items |
| `backend/server.py` | token endpoint for the client |
| `backend/models.py` | data shapes from ARCHITECTURE §3 |
| `frontend/src/App.jsx` | FR-5 — live transcript, push-to-ask, demo controls, wrap-up |

## Setup (Windows, Miniconda)

You need free accounts/keys for: **LiveKit Cloud** (or a local `livekit-server --dev`), **Sarvam** (one key covers STT and TTS), and **Gemini** (AI Studio).

Set the meeting language with `SARVAM_STT_LANGUAGE` / `SARVAM_TTS_LANGUAGE` (default `en-IN`; `hi-IN`, `ta-IN`, … or `auto` for language identification) and the agent's voice with `SARVAM_TTS_SPEAKER`.

```powershell
copy .env.example .env          # then fill in the keys
conda create -n lmc python=3.11.5 -y
conda activate lmc
pip install -r backend/requirements.txt
cd frontend; npm install; cd ..
```

## Run (three terminals, `conda activate lmc` in the Python ones)

```powershell
# 1. agent worker — auto-joins every new room
cd backend; $env:PYTHONUTF8=1; python agent.py dev

# 2. token server
cd backend; uvicorn server:app --port 8000

# 3. web client
cd frontend; npm run dev        # open http://localhost:5173
```

`PYTHONUTF8=1` matters on Windows: Sarvam returns `₹` and Indian-language text, and the default cp1252 console throws on those when logging transcripts.

Open the client in 2–3 browser windows (or devices), join the **same room** with **different names**. Use headphones so one speaker's mic doesn't pick up another's audio.

## Verify (PRD §6 demo acceptance)

1. **Attribution + overlap** — talk in two windows at the same time. Both lines appear, each under the right name, ordered by start time. The agent log shows `STT session started for <name>` once per participant.
2. **Mid-meeting Q&A** — after some discussion, hold **Hold to ask co-pilot**, ask e.g. "what did we say about the budget?", release. The answer is spoken into the room and shown in the Q&A panel.
3. **Latency** — each Q&A shows `N.NNs to first audio`; the agent logs `Q&A latency …` (question-end → first audio frame).
4. **Fallback** — click **Simulate 429**, then ask a question or click **Summarize now**. The System log shows `backoff · gemini-3.6-flash · HTTP 429…` followed by `fallback · gemini-3.5-flash-lite`. Click it repeatedly to walk further down the chain.
5. **Wrap-up** — click **End meeting** (or everyone leaves). Summary, decisions and `owner: task` action items appear; the agent also logs the JSON.

Offline checks (no keys needed): `cd backend; python -m pytest -q` (15 checks)

### Measured on a real run

Against LiveKit Cloud with real Sarvam STT/TTS and the Gemini chain, two speakers with deliberately overlapping speech:

| | |
|---|---|
| Q&A latency, question-end → first audio | **3.5–4.8s** across runs (waiting for the question's final ~0.5–1.0s, Gemini 1.5–3s, Sarvam TTS first frame ~0.65s streamed) |
| Attribution across overlap | correct — each speaker's line under their own name |
| Wrap-up | decisions plus `Priya → vendor report by Friday`, `Alice → approve budget Monday` |
| Fallback chain | a **real** free-tier 429 (28s retry hint) was absorbed mid-run: backed off, cascaded to the fallback model, wrap-up still produced |

## Known limits

- **Cost scales with participants (NFR-3).** One STT stream per track: N speakers = N Sarvam realtime sockets. That's the price of exact attribution.
- **Privacy (NFR-5).** Free-tier Gemini inputs may be used by Google for model improvement. Do not use this for confidential meetings on the free tier.
- Older detail is compressed lossily into the rolling summary every `SUMMARY_INTERVAL_S` (default 90s). Lower it if Q&A answers feel stale.
- A client that joins late sees the transcript only from the moment it joined; the agent's context is unaffected.
- Push-to-ask only; no wake phrase (ARCHITECTURE §7 — add if time allows).
- **Sarvam sends no per-segment start times**, so an utterance's start is taken from its VAD start-of-speech mark (`backend/stt.py`). Ordering across speakers depends on this; a provider that supplies real timestamps (Deepgram) is used directly.
- **Turn-end detection is the latency floor for Q&A.** Sarvam commits a final 1.87s after speech ends by default, 0.82s at `SARVAM_VAD_SILENCE_MS=400` (the default here). Release waits up to 1.0s for that final and otherwise answers from the streamed interim, which is usually one word short of complete ("…for the website" for "…for the website project?"). Both observed runs still answered correctly. Lowering the setting further speeds this up but starts splitting ordinary sentences at mid-thought pauses.
- Next latency win, if needed: stream the LLM answer sentence-by-sentence into the TTS instead of waiting for the full completion (~1s).
- Stretch goals FR-13/14/15 are not built.
