# Live Meeting Co-pilot — Product Requirements Document (PRD)

**Version:** 1.0
**Owner:** Soumya
**Status:** Approved for build
**Last updated:** 2026-09-08

---

## 1. Summary

Live Meeting Co-pilot is a voice agent that joins a live meeting, transcribes every participant with correct speaker attribution in real time (including during overlapping speech), answers spoken questions mid-meeting from the running transcript, and produces a structured summary with action items when the meeting ends.

The defining constraint of the product is that all of this must hold **simultaneously** during a live, unbounded-length session: attribution stays correct while people talk over each other, context stays answerable as the transcript grows without bound, and the system stays responsive and within free-tier API limits.

---

## 2. Goals and non-goals

### Goals
- Real-time, speaker-attributed transcription of a multi-party meeting.
- Correct attribution during overlapping speech.
- Voice-triggered Q&A answered from live meeting context with low latency.
- Structured end-of-meeting summary and action-item extraction.
- Graceful degradation under API rate limits, model outages, and network variability.

### Non-goals (explicitly out of scope for MVP)
- Single-channel audio diarization of a mixed stream (documented as a stretch goal only).
- Cross-meeting / long-term memory (stretch goal).
- Pushing action items into external task systems (stretch goal).
- Production-grade auth, multi-tenant accounts, or persistence beyond a single session.
- Any medical, legal, or otherwise regulated deployment.

---

## 3. Users and primary scenarios

**Primary user:** a meeting participant who wants to stay present in the conversation without losing the record of what was decided and by whom.

**Scenario A — Passive capture.** The co-pilot joins the room and produces a live, speaker-labelled transcript that participants can glance at. At the end it delivers a summary and action items.

**Scenario B — Mid-meeting recall.** A participant asks aloud, "What did we decide about the budget ten minutes ago?" The co-pilot answers by voice within a few seconds, using the running meeting context.

**Scenario C — Overlap.** Two participants speak at once. Both utterances are captured, correctly attributed, and ordered sensibly in the transcript rather than being dropped or merged into the wrong speaker.

---

## 4. Functional requirements

Each requirement has a stable ID used by the build prompt and by Claude Code.

| ID | Requirement | Priority |
|----|-------------|----------|
| **FR-1** | The agent joins a LiveKit room as a participant and remains for the session lifecycle. | P0 |
| **FR-2** | The agent subscribes to each human participant's audio track individually (not a mixed stream). | P0 |
| **FR-3** | Each subscribed track is transcribed by its own streaming STT session; every transcript segment carries the originating participant identity. | P0 |
| **FR-4** | A transcript assembly service interleaves per-speaker segments by timestamp into a single ordered, speaker-tagged transcript, preserving overlapping segments rather than discarding them. | P0 |
| **FR-5** | A React client joins the room and renders the live speaker-tagged transcript as it updates. | P0 |
| **FR-6** | A rolling summarization service compresses the growing transcript into a maintained rolling summary on a fixed debounced interval (default 60–90s), preserving detail needed for later Q&A. | P0 |
| **FR-7** | All LLM calls route through a model fallback chain (primary → secondary → optional tertiary) with exponential backoff on 429/5xx; the chain reads the error and backs off adaptively rather than assuming fixed quota numbers. | P0 |
| **FR-8** | A voice trigger (wake phrase or push-to-ask) lets a participant ask a question aloud; the agent answers from the rolling summary plus the most recent raw transcript window. | P0 |
| **FR-9** | The agent's answer is synthesized to speech and played back into the room via a published audio track. | P0 |
| **FR-10** | On meeting end, the agent generates a structured summary (decisions, topics) and an action-item list (owner, task) from the full rolling context. | P0 |
| **FR-11** | Rate-limit resilience is observable: the system logs and surfaces when a fallback or backoff occurs, and this can be triggered on demand for demonstration. | P1 |
| **FR-12** | Latency from question-end to first audio of the answer is measured and logged per Q&A event. | P1 |
| **FR-13** | (Stretch) True diarization path for a participant whose audio is not split per-track (e.g. phone dial-in) using a diarization model. | P2 |
| **FR-14** | (Stretch) Cross-meeting memory: recall context from a prior related session. | P2 |
| **FR-15** | (Stretch) Push extracted action items to an external tool via API. | P2 |

---

## 5. Non-functional requirements

- **NFR-1 Latency.** Target: mid-meeting Q&A first-audio-out within ~3s of the question ending, under normal conditions. This is a target, not a hard SLA.
- **NFR-2 Cost.** MVP must run on free-tier LLM access. STT/TTS may use their own free tiers or trial credits; the design must not assume a paid LLM tier.
- **NFR-3 Scalability of attribution cost.** STT cost scales linearly with participant count (one stream per track). This is an accepted trade-off and must be documented, not hidden.
- **NFR-4 Resilience.** No single LLM provider or model is a hard dependency; the fallback chain must keep the session functional (possibly degraded) when the primary is throttled or down.
- **NFR-5 Privacy note.** Free-tier LLM inputs may be used by the provider for model improvement; the system must surface this limitation in its docs and not be positioned as handling confidential meetings on the free tier.
- **NFR-6 Portability.** Runs on the developer's Windows machine (Python 3.11.5) and does not require GPU for the MVP path.

---

## 6. Success criteria (demo acceptance)

The build is considered successful when, in a live demo with 2–3 participants:

1. The transcript shows correct speaker labels throughout, including at least one deliberate overlap.
2. A spoken mid-meeting question is answered aloud, correctly, from earlier meeting content.
3. Measured Q&A first-audio latency is reported.
4. A fallback/backoff event can be triggered and is visibly logged.
5. An end-of-meeting summary and action-item list is produced.

---

## 7. Key risks and mitigations

| Risk | Mitigation |
|------|-----------|
| Free-tier LLM 429s during bursts (summarizer + Q&A colliding) | Debounced summarization (FR-6) + fallback chain with backoff (FR-7). |
| Overlapping-speech attribution errors | Per-track STT (FR-2/FR-3) sidesteps single-channel diarization entirely. |
| Growing transcript exceeds context/budget | Rolling summary + recent-window strategy (FR-6). |
| Async audio pipeline race conditions | Isolate per-track STT into independent tasks; single assembly service owns ordering (FR-4). |
| Quota numbers change without notice | Never hardcode RPM/RPD; read 429 response and back off adaptively (FR-7). |
