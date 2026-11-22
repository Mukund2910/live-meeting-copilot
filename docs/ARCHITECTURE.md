# Live Meeting Co-pilot — Architecture & Design Document

**Version:** 1.0
**Companion to:** `PRD.md`
**Last updated:** 2026-09-08

---

## 1. System overview

The system is a pipeline of six stages wrapped around a LiveKit room. The agent is itself a LiveKit participant: it subscribes to every human participant's audio, transcribes each independently, maintains a rolling meeting context, answers spoken questions, and speaks answers back into the room.

```mermaid
flowchart TD
    subgraph Room["LiveKit Room"]
        P1["Participant A<br/>(audio track)"]
        P2["Participant B<br/>(audio track)"]
        P3["Participant C<br/>(audio track)"]
        AG["Co-pilot Agent<br/>(participant)"]
    end

    P1 -->|track A| STTA["STT stream A"]
    P2 -->|track B| STTB["STT stream B"]
    P3 -->|track C| STTC["STT stream C"]

    STTA -->|segments + speaker=A| ASM["Transcript Assembly<br/>(timestamp interleave,<br/>speaker-tagged)"]
    STTB -->|segments + speaker=B| ASM
    STTC -->|segments + speaker=C| ASM

    ASM --> UI["React Live Transcript UI"]
    ASM --> BUF["Rolling Transcript Buffer"]

    BUF -->|debounced 60-90s| SUMM["Rolling Summarizer<br/>(LLM via fallback chain)"]
    SUMM --> CTX["Rolling Context Store<br/>(summary + recent window)"]

    TRIG["Voice Trigger<br/>(wake phrase / push-to-ask)"] --> QA["Live Q&A<br/>(LLM via fallback chain)"]
    CTX --> QA
    BUF -->|recent raw window| QA
    QA --> TTS["TTS Synthesis"]
    TTS -->|published audio track| AG

    END(["Meeting End"]) --> WRAP["Summary + Action-Item<br/>Extraction (LLM)"]
    CTX --> WRAP
    BUF --> WRAP
    WRAP --> OUT["Structured Output<br/>(decisions, action items)"]

    subgraph LLM["LLM Fallback Chain"]
        M1["gemini-3.6-flash (primary)"]
        M2["gemini-3.5-flash-lite (fallback 1)"]
        M3["gemini-3.1-flash-lite (fallback 2)"]
        M4["gemini-3.8-flash (fallback 3)"]
        M1 -.429/5xx + backoff.-> M2
        M2 -.429/5xx + backoff.-> M3
        M3 -.429/5xx + backoff.-> M4
    end

    SUMM -.uses.-> LLM
    QA -.uses.-> LLM
    WRAP -.uses.-> LLM
```

---

## 2. Component responsibilities

### 2.1 LiveKit room + agent (FR-1, FR-2)
The agent process uses the **LiveKit Agents** framework. On joining, it enumerates human participants and subscribes to each one's audio track separately. It does **not** consume a mixed/composited stream. When a participant joins or leaves mid-session, the agent adds or tears down that track's STT session.

### 2.2 Per-track STT (FR-3)
Each subscribed track gets its own streaming STT session (Deepgram or Whisper streaming). Because each session is bound to exactly one participant's track, every emitted segment is inherently labelled with that participant's identity — attribution is a property of the wiring, not an inference. Segments carry `{speaker_id, text, start_ts, end_ts, is_final}`.

**Why this design:** separating two overlapping voices from a single mixed channel is an unsolved general problem in speech research. LiveKit already delivers per-participant tracks, so the system converts a hard ML problem into a straightforward (if linearly more expensive) engineering pattern: N parallel STT sessions instead of one.

### 2.3 Transcript assembly (FR-4)
A single assembly service owns transcript ordering. It receives finalized segments from all STT sessions and interleaves them by `start_ts` into one ordered, speaker-tagged transcript. Overlapping segments are preserved (both kept, ordered by start time) rather than dropped or merged. This service is the single source of truth for "what was said, by whom, in what order" and feeds both the UI and the rolling buffer.

**Design decision — overlap rendering:** when two segments overlap in time, they are ordered by start timestamp and rendered as consecutive speaker-tagged lines. An alternative (parallel columns) is noted as a UI stretch option; the timestamp-ordered single stream is the MVP choice because it feeds cleanly into the LLM as ordered text.

### 2.4 Rolling buffer + summarizer (FR-6)
The rolling buffer holds recent raw transcript. A debounced summarizer fires on a fixed interval (default 60–90s, tunable) — **not** on every transcript update — and folds new content into a maintained rolling summary. The context available to downstream stages is therefore `rolling_summary + recent_raw_window`, which stays bounded regardless of meeting length.

**Trade-off:** detail older than the last summarization cycle may be compressed lossily. The interval is the tuning knob between context fidelity and cost/latency.

### 2.5 LLM fallback chain (FR-7)
All LLM-using stages (summarizer, Q&A, wrap-up) call a shared client that implements a fallback chain:

1. **Primary:** `gemini-3.6-flash`
2. **Fallback 1:** `gemini-3.5-flash-lite`
3. **Fallback 2:** `gemini-3.1-flash-lite`
4. **Fallback 3:** `gemini-3.8-flash`

The chain is four free-tier Gemini models spanning three generations and both the flash and flash-lite families, so a single model's throttle or outage cannot stall the meeting. It is configured by `GEMINI_MODELS` and ordered by measured p50 on this project's own Q&A prompt, since a link slower than the answer deadline is no use as a fallback (see README for the measurements). The 2.5 family named in earlier drafts is no longer usable: Google limits 2.5 access to projects that already used it, so `gemini-2.5-flash-lite` returns 404. A second provider (Groq / local Ollama) stays a documented option but is not needed — four independent quota pools already satisfy FR-7.

On a 429 or 5xx, the client applies exponential backoff and cascades to the next model. It reads the error response to back off adaptively — it must **not** hardcode assumed RPM/RPD numbers, because free-tier quotas change without notice. Every fallback/backoff event is logged (FR-11).

### 2.6 Voice trigger + live Q&A (FR-8, FR-9, FR-12)
A voice trigger (wake phrase such as "Hey co-pilot", or a push-to-ask control in the UI) marks the following utterance as a question. The question text plus `rolling_summary + recent_raw_window` is sent to the LLM, and the answer is synthesized to speech (Sarvam, or Cartesia) and published back into the room as the agent's audio track. First-audio latency from question-end is measured per event.

### 2.7 End-of-meeting wrap-up (FR-10)
On meeting end, the agent runs a final LLM pass over the rolling context to produce a structured summary (decisions, topics discussed) and an action-item list (`{owner, task}`). Output is structured (JSON-then-render), not free prose, so it can be displayed or later exported.

---

## 3. Data shapes

```
TranscriptSegment = {
  speaker_id: str,
  text: str,
  start_ts: float,     # seconds from meeting start
  end_ts: float,
  is_final: bool
}

RollingContext = {
  summary: str,              # maintained rolling summary
  recent_window: [TranscriptSegment],  # last N seconds raw
  last_summarized_ts: float
}

QAEvent = {
  question: str,
  answer: str,
  asked_ts: float,
  first_audio_ts: float,     # for latency measurement
  model_used: str            # which model in the chain answered
}

WrapUp = {
  summary: str,
  decisions: [str],
  action_items: [{ owner: str, task: str }]
}
```

---

## 4. Concurrency model

The hard part of this system is not any single component but their concurrent operation. The design isolates concerns to avoid races:

- Each per-track STT session runs as an **independent async task**; they never write to shared transcript state directly.
- All segments flow into the **single assembly service**, which is the only writer of ordered transcript state. This makes ordering deterministic and removes cross-task races.
- The summarizer is **debounced and scheduled**, so it cannot storm the LLM and collide with a Q&A burst. Q&A takes priority; summarization can be deferred a cycle if a Q&A is in flight.
- The fallback chain absorbs the residual case where summarizer and Q&A still contend for quota.

---

## 5. Technology stack

| Layer | Choice | Notes |
|-------|--------|-------|
| Real-time transport | LiveKit + LiveKit Agents SDK | Per-participant tracks are the enabling feature. |
| STT | Sarvam (streaming, code-mix) by default; Deepgram switchable via `STT_PROVIDER` | One session per track. |
| LLM | Four free-tier Gemini 3.x Flash / Flash-Lite models (`GEMINI_MODELS`) | Via fallback chain; Pro is paid-only and out of scope. The 2.5 family is unavailable to new projects. |
| Second provider (optional, unused) | Groq free tier or local Ollama | Not needed: the four-model chain already gives independent quota pools. |
| TTS | Sarvam (code-mix) by default; Cartesia switchable via `TTS_PROVIDER` | Streaming, for first-audio latency. |
| Backend | Python 3.11.5, FastAPI + asyncio | Orchestration, assembly, context, LLM client. |
| Frontend | React + LiveKit JS client | Join room, render live transcript, push-to-ask control. |
| Dev environment | Windows, VS Code, Miniconda | No GPU required for MVP. |

---

## 6. Build order (dependency-ordered)

1. **FR-1 → FR-2 → FR-3** single-speaker path: agent joins, subscribes to one track, transcribes it end to end.
2. **FR-4 → FR-5** multi-speaker: assembly + live UI, verified with a deliberate overlap.
3. **FR-6 → FR-7** rolling summarizer + fallback chain + backoff.
4. **FR-8 → FR-9 → FR-12** voice-triggered Q&A + TTS loop + latency measurement.
5. **FR-10 → FR-11** wrap-up extraction + resilience observability.
6. Harden, then optionally attempt FR-13/14/15.

Each stage must run end to end before the next begins. Do not build later stages against un-integrated earlier ones.

---

## 7. Open questions — resolved during build

- **Wake-phrase vs. push-to-ask → push-to-ask.** Shipped as the only trigger; no keyword model, no
  false triggers (`qa.py`). The wake phrase was not built.
- **Summarization interval → 90s.** `SUMMARY_INTERVAL_S` in `agent.py`, default `90`. It was not
  tuned down; context did not feel stale in testing at 90s.
- **STT provider → Sarvam, with Deepgram switchable.** Whisper was never used. Sarvam was chosen for
  streaming code-mix (Hindi-English in one line); `STT_PROVIDER` selects, and both sit behind the one
  `STTSession` abstraction, so callers are unchanged either way.

### 7.1 Serving the demo

The MVP is not deployed; it runs on one laptop and remote participants reach it through an HTTPS
tunnel. Two constraints shape this and are easy to rediscover the hard way:

- **`getUserMedia` requires a secure context**, so remote joins need HTTPS. A LAN IP over `http://`
  silently never prompts for the microphone. The tunnel exists for this reason, not for reachability.
- **The tunnel terminates at the frontend (port 5173), not the backend.** The browser fetches a
  relative `/token`, which the frontend server proxies in-process to FastAPI on 8000, so the token
  server is never exposed and the browser never needs CORS.

For remote use the frontend is served as a **production build**, not from the dev server: tunnelled
requests cost roughly 150–300× a loopback request, which makes dev mode's unminified, uncompressed
modules (~2 MB) the dominant cost of the page. Built, it is three requests and ~208 KB gzipped.

Operational detail — which tunnel provider, the fixed URL, and restart procedure — lives in
`docs/DEMO_RUNBOOK.md`, since it depends on the network rather than the architecture.
