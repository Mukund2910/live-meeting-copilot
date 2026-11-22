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

LiveKit (+ Agents SDK) · Sarvam streaming STT + TTS (code-mix) · Gemini 3.x Flash / Flash-Lite chain · Python 3.11.5 (FastAPI + asyncio) · React + LiveKit JS.

STT and TTS are Sarvam, configured for **Hindi-English code-mixed** meetings (`language=auto`, `mode=codemix`). Each is chosen in one factory function — `make_provider()` in `backend/stt.py`, `make_tts()` in `backend/qa.py` — and Deepgram + Cartesia remain one env var away (`STT_PROVIDER=deepgram`, `TTS_PROVIDER=cartesia`) for all-English meetings. See [Choosing STT/TTS](#choosing-sttts).

## Layout

| File | Requirement |
|------|-------------|
| `backend/agent.py` | FR-1, FR-2 — joins the room, one STT task per human audio track, data-channel wiring |
| `backend/stt.py` | FR-3 — `STTSession` interface; Sarvam (or Deepgram) behind it |
| `backend/assembly.py` | FR-4 — single writer of the ordered transcript |
| `backend/context.py` | FR-6 — debounced rolling summarizer, bounded `RollingContext` |
| `backend/llm.py` | FR-7, FR-11 — fallback chain, adaptive backoff, simulated 429 |
| `backend/qa.py` | FR-8, FR-9, FR-12 — push-to-ask, Sarvam (or Cartesia) TTS, latency logging |
| `backend/wrapup.py` | FR-10 — JSON-validated summary, decisions, action items |
| `backend/server.py` | token endpoint for the client |
| `backend/models.py` | data shapes from ARCHITECTURE §3 |
| `frontend/src/App.jsx` | FR-5 — live transcript, push-to-ask, demo controls, wrap-up |

## Setup (Windows, Miniconda)

You need keys for: **LiveKit Cloud** (or a local `livekit-server --dev`), **Sarvam** (one key covers STT and TTS), and **Gemini** (AI Studio free tier). **Deepgram** and **Cartesia** keys are only needed if you switch providers.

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

`PYTHONUTF8=1` matters on Windows: transcripts can contain `₹` or Indian-language text, and the default cp1252 console throws on those when logging.

For a multi-laptop demo — teammates joining from their own machines through an HTTPS tunnel — follow [`docs/DEMO_RUNBOOK.md`](docs/DEMO_RUNBOOK.md) instead: same processes, plus the tunnel, with a health check per step. Two differences from the local run above: the tunnel is **zrok** at a fixed URL (`https://livemeeting-demo.shares.zrok.io`), and the frontend runs `npm run demo` rather than `npm run dev`, because dev mode's unminified modules are ~10× the bytes and tunnelled requests cost ~150–300× a loopback request.

Open the client in 2–3 browser windows (or devices), join the **same room** with **different names**. Use headphones so one speaker's mic doesn't pick up another's audio.

## Verify (PRD §6 demo acceptance)

1. **Attribution + overlap** — talk in two windows at the same time. Both lines appear, each under the right name, ordered by start time. The agent log shows `STT session started for <name>` once per participant.
2. **Mid-meeting Q&A** — after some discussion, hold **Hold to ask co-pilot**, ask e.g. "what did we say about the budget?", release. The answer is spoken into the room and shown in the Q&A panel.
3. **Latency** — each Q&A shows `N.NNs to first audio`; the agent logs `Q&A latency …` (question-end → first audio frame).
4. **Fallback** — watch the System log during any LLM call. When the free tier throttles or a model is down you see `backoff · gemini-3.6-flash · HTTP 429…` followed by `fallback · gemini-3.5-flash-lite`, and the answer still arrives from the next model. Offline, `test_core.py` drives the same path deterministically.
5. **Wrap-up** — click **End meeting** (or everyone leaves). Summary, decisions and `owner: task` action items appear; the agent also logs the JSON.

6. **Notes by email** — enter an address on the join screen. When the wrap-up finishes, everyone who gave one is Bcc'd the summary, decisions and action items, with the transcript attached. Needs `SMTP_*` in `.env` (Gmail: an App Password); without them the agent logs that it could not send and the Activity panel says so.

Offline checks (no keys needed): `cd backend; python -m pytest -q` (19 checks)

### Measured on a real run

Against LiveKit Cloud with Sarvam STT/TTS and the Gemini chain, two speakers with deliberately overlapping speech:

| | |
|---|---|
| Q&A latency, question-end → first audio | **3.5–4.8s** across runs (waiting for the question's final ~0.5–1.0s, Gemini 1.5–3s, Sarvam TTS first frame ~0.65s streamed) |
| Attribution across overlap | correct — each speaker's line under their own name |
| Wrap-up | decisions plus `Priya → vendor report by Friday`, `Alice → approve budget Monday` |
| Fallback chain | a **real** free-tier 429 (28s retry hint) was absorbed mid-run: backed off, cascaded to the fallback model, wrap-up still produced |
| Hindi-English run | `वेबसाइट प्रोजेक्ट का बजट कितना है?` answered aloud as `नए वेबसाइट प्रोजेक्ट का बजट ₹5,00,000 है…` in **4.46s**, while the primary was rate-limited and the chain cascaded |

## Choosing STT/TTS

Both stacks work behind the same interface. Which to run depends on the meeting, not the code.

| | **Deepgram + Cartesia** | **Sarvam** (default) |
|---|---|---|
| Timestamps | word-level (`aligned_transcript='word'`) — overlap ordering (FR-4) is exact | none per segment; start is inferred from the VAD speech-start mark |
| Forcing a final on push-to-ask | `flush()` sends `Finalize`, so the question's final arrives at once | flush does not end a turn under VAD; release waits ~0.8s or answers from interim |
| Indian English / Hindi / code-mixed | weaker; `en-IN` needs nova-2 | built for it — transcribed "₹5 lakh" correctly in testing, 11 Indian languages, Indian-accent voices |
| Keys / vendors | two | one |
| Cost shape | trial credits, then paid | free tier |
| Verified here | **not yet** — no key available at build time | end-to-end, repeatedly |

**This project runs Sarvam**, because its meetings are Hindi-English code-mixed, where recognition accuracy dominates everything else — a stack that mis-transcribes the content just answers the wrong question quickly. Switch to **Deepgram + Cartesia** (`STT_PROVIDER=deepgram TTS_PROVIDER=cartesia`) for an all-English meeting, where word-level timestamps and instant `Finalize` make ordering exact and questions resolve without a wait.

### Code-mix settings, measured

Spoken: *"Toh chalo budget se start karte hain. Naye website project ka budget five lakh rupees hai."*

| setting | transcript |
|---|---|
| `language=auto, mode=transcribe` | `To chalo budget se start karte hain` — Hindi romanised |
| `language=hi-IN, mode=transcribe` | `तो चलो बजट से स्टार्ट करते हैं` — English pushed into Devanagari |
| **`language=auto, mode=codemix`** (default) | `तो चलो budget से start करते हैं` — each language in its own script |

`auto` + `codemix` also leaves an all-English speaker untouched (`"Let's start with the budget…"`), so mixed rooms don't degrade for English-only participants. TTS uses `hi-IN`, which a round-trip through STT showed reads Devanagari *and* Roman Hindi correctly; `en-IN` would not. Q&A answers in whatever language the question was asked in, so participants hear their own.

## Known limits

- **Cost scales with participants (NFR-3).** One STT stream per track: N speakers = N Sarvam realtime sockets. That's the price of exact attribution.
- **Privacy (NFR-5).** Free-tier Gemini inputs may be used by Google for model improvement. Do not use this for confidential meetings on the free tier.
- Older detail is compressed lossily into the rolling summary every `SUMMARY_INTERVAL_S` (default 90s). Lower it if Q&A answers feel stale.
- A client that joins late sees the transcript only from the moment it joined; the agent's context is unaffected.
- Push-to-ask only; no wake phrase (ARCHITECTURE §7 — add if time allows).
- **Sarvam sends no per-segment start times**, so on that path an utterance's start is taken from its VAD start-of-speech mark (`backend/stt.py`). Deepgram's word-level timestamps are used directly, which makes overlap ordering exact rather than inferred.
- **The Deepgram/Cartesia path is unverified.** No key was available at build time, so that branch has been constructed but never run. The Sarvam path is the measured one.
- **Turn-end detection is the latency floor for Q&A.** Release waits up to `QA_FINAL_WAIT_S` (2.0s) for the question's final transcript before falling back to the streamed interim. That wait matters more on code-mixed speech than in English: an interim read `Websit` where the final read `वेबसाइट प्रोजेक्ट का बजट कितना है?`. `SARVAM_VAD_SILENCE_MS=400` already pulls the final in from 1.87s to 0.82s after speech ends; lower still starts splitting sentences at mid-thought pauses.
- The rolling summary comes back in the meeting's own language (Hinglish) while the wrap-up JSON comes back in English. Both are the model's choice, not enforced — pin either in the prompts in `backend/context.py` / `backend/wrapup.py` if you want them consistent.
- Next latency win, if needed: stream the LLM answer sentence-by-sentence into the TTS instead of waiting for the full completion (~1s).
- Stretch goals FR-13/14/15 are not built.
