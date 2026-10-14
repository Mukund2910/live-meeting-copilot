import { useEffect, useRef, useState } from 'react'
import { Room, RoomEvent, Track } from 'livekit-client'

const TOPIC = 'lmc' // must match backend/agent.py
const enc = new TextEncoder()
const dec = new TextDecoder()
const fmt = (ts) => `${String(Math.floor(ts / 60)).padStart(2, '0')}:${String(Math.floor(ts % 60)).padStart(2, '0')}`

// Everything shown after End meeting is already in this component's state, so the
// export is a pure serialize — no backend, and nothing that could trigger a second
// wrap-up (which the agent would ignore anyway: one per session).
function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  a.click()
  URL.revokeObjectURL(url)
}

const asMarkdown = (m) =>
  [
    `# ${m.room} — ${new Date(m.exported_at).toLocaleString()}`,
    '',
    '## Summary',
    m.wrapup.summary,
    '',
    '## Decisions',
    ...m.wrapup.decisions.map((d) => `- ${d}`),
    '',
    '## Action items',
    ...m.wrapup.action_items.map((a) => `- **${a.owner}**: ${a.task}`),
    '',
    ...(m.qa.length ? ['## Questions asked', ...m.qa.flatMap((q) => [`**${q.speaker}:** ${q.question}`, `> ${q.answer}`, '']), ''] : []),
    '## Transcript',
    ...m.transcript.map((s) => `[${fmt(s.start_ts)}] **${s.speaker_id}** ${s.text}`),
    '',
    `_Wrap-up via ${m.wrapup.model}. Transcript as received by ${m.exported_by}._`,
  ].join('\n')

export default function App() {
  const [room, setRoom] = useState(null)
  const [form, setForm] = useState({ room: 'demo', identity: '' })
  const [error, setError] = useState('')
  const [finals, setFinals] = useState([]) // ordered by start_ts, mirrors the assembly service
  const [interims, setInterims] = useState({}) // speaker -> in-progress text
  const [log, setLog] = useState([]) // FR-11 fallback/backoff events, FR-12 latencies
  const [qas, setQas] = useState([])
  const [summary, setSummary] = useState('')
  const [wrapup, setWrapup] = useState(null)
  const [asking, setAsking] = useState(false)
  const bottom = useRef(null)

  // Block body on purpose: a concise arrow would return scrollIntoView's value as
  // the effect's cleanup, and React 19 throws "destroy is not a function" on the
  // next run — which unmounts the whole app the first time a transcript arrives.
  useEffect(() => {
    bottom.current?.scrollIntoView({ block: 'end' })
  }, [finals, interims])

  const addLog = (text, kind = 'info') => setLog((l) => [...l.slice(-199), { text, kind, at: new Date().toLocaleTimeString() }])

  function onMessage(msg) {
    switch (msg.type) {
      case 'segment': {
        const s = msg.segment
        if (s.is_final) {
          // Finals can arrive out of order across speakers during overlap; sort like the backend does.
          setFinals((f) => [...f, s].sort((a, b) => a.start_ts - b.start_ts))
          setInterims(({ [s.speaker_id]: _, ...rest }) => rest)
        } else {
          setInterims((i) => ({ ...i, [s.speaker_id]: s }))
        }
        break
      }
      case 'llm_event': {
        const e = msg.event
        addLog(`${e.kind} · ${e.model} · ${e.detail}`, e.kind === 'error' ? 'error' : 'warn')
        break
      }
      case 'summary':
        setSummary(msg.summary)
        addLog(`rolling summary updated via ${msg.model} (through ${fmt(msg.last_summarized_ts)})`)
        break
      case 'qa':
        setQas((q) => [...q, { ...msg.event, speaker: msg.speaker, latency: msg.latency_s }])
        addLog(`Q&A latency ${msg.latency_s.toFixed(2)}s via ${msg.event.model_used}`, 'ok')
        break
      case 'qa_error':
        addLog(`Q&A: ${msg.detail} (${msg.speaker})`, 'warn')
        break
      case 'wrapup_pending':
        setWrapup({ pending: true })
        break
      case 'wrapup':
        setWrapup({ ...msg.wrapup, model: msg.model })
        break
      case 'wrapup_error':
        setWrapup({ error: msg.detail })
        break
    }
  }

  async function join(e) {
    e.preventDefault()
    setError('')
    try {
      const q = new URLSearchParams(form)
      const res = await fetch(`/token?${q}`)
      if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText)
      const { token, url } = await res.json()
      const r = new Room()
      r.on(RoomEvent.DataReceived, (payload, _p, _k, topic) => {
        if (topic === TOPIC) onMessage(JSON.parse(dec.decode(payload)))
      })
      // The agent's spoken answers (FR-9) arrive as a normal audio track.
      r.on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === Track.Kind.Audio) document.body.appendChild(track.attach())
      })
      r.on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((el) => el.remove()))
      r.on(RoomEvent.Disconnected, () => setRoom(null))
      await r.connect(url, token)
      await r.startAudio()
      await r.localParticipant.setMicrophoneEnabled(true)
      setRoom(r)
    } catch (err) {
      setError(String(err.message ?? err))
    }
  }

  function meetingData() {
    return {
      room: room.name,
      exported_at: new Date().toISOString(),
      exported_by: room.localParticipant.identity,
      wrapup,
      // Finals only: interims are superseded by them and would duplicate lines.
      transcript: finals,
      qa: qas.map(({ speaker, question, answer, latency, model_used }) => ({ speaker, question, answer, latency_s: latency, model_used })),
      rolling_summary: summary,
    }
  }

  // Local time with the date and time kept apart: the UTC one-liner this replaced
  // produced "...2026-10-140435", which reads as neither a date nor a time.
  const stamp = () => {
    const d = new Date()
    const p = (n) => String(n).padStart(2, '0')
    return `meeting-${room.name}-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`
  }

  const saveJson = () => download(`${stamp()}.json`, JSON.stringify(meetingData(), null, 2), 'application/json')
  const saveMarkdown = () => download(`${stamp()}.md`, asMarkdown(meetingData()), 'text/markdown')
  const copyMarkdown = () =>
    navigator.clipboard.writeText(asMarkdown(meetingData())).then(
      () => addLog('wrap-up copied to clipboard', 'ok'),
      // Clipboard needs a secure context: fine over the HTTPS tunnel and on localhost, not over plain http.
      (e) => addLog(`copy failed: ${e.message}`, 'warn'),
    )

  const send = (type) => room?.localParticipant.publishData(enc.encode(JSON.stringify({ type })), { reliable: true, topic: TOPIC })

  const startAsk = () => {
    if (asking) return
    setAsking(true)
    send('ask_start')
  }
  const endAsk = () => {
    if (!asking) return
    setAsking(false)
    send('ask_end')
  }

  if (!room) {
    return (
      <main className="join">
        <h1>Live Meeting Co-pilot</h1>
        <form onSubmit={join}>
          <label>
            Room <input value={form.room} onChange={(e) => setForm({ ...form, room: e.target.value })} required />
          </label>
          <label>
            Your name <input value={form.identity} onChange={(e) => setForm({ ...form, identity: e.target.value })} required autoFocus />
          </label>
          <button>Join</button>
          {error && <p className="error">{error}</p>}
        </form>
        <p className="note">Free-tier LLM inputs may be used by the provider for model improvement. Do not use for confidential meetings.</p>
      </main>
    )
  }

  return (
    <main className="meeting">
      <header>
        <strong>{room.name}</strong> · you are <strong>{room.localParticipant.identity}</strong>
        <button
          className={`ask ${asking ? 'on' : ''}`}
          onPointerDown={startAsk}
          onPointerUp={endAsk}
          onPointerLeave={endAsk}
          onKeyDown={(e) => (e.key === ' ' || e.key === 'Enter') && !e.repeat && startAsk()}
          onKeyUp={(e) => (e.key === ' ' || e.key === 'Enter') && endAsk()}
        >
          {asking ? 'Listening… release to ask' : 'Hold to ask co-pilot'}
        </button>
        <button onClick={() => send('simulate_rate_limit')}>Simulate 429</button>
        <button onClick={() => send('summarize_now')}>Summarize now</button>
        <button onClick={() => send('end_meeting')}>End meeting</button>
        <button onClick={() => room.disconnect()}>Leave</button>
      </header>

      <section className="transcript" aria-live="polite">
        <h2>Transcript</h2>
        {finals.map((s, i) => (
          <p key={i}>
            <time>{fmt(s.start_ts)}</time> <b>{s.speaker_id}</b> {s.text}
          </p>
        ))}
        {Object.values(interims).map((s) => (
          <p key={`i-${s.speaker_id}`} className="interim">
            <time>{fmt(s.start_ts)}</time> <b>{s.speaker_id}</b> {s.text}
          </p>
        ))}
        <div ref={bottom} />
      </section>

      <aside>
        {wrapup && (
          <section>
            <h2>Meeting wrap-up</h2>
            {wrapup.pending && <p>Generating…</p>}
            {wrapup.error && <p className="error">{wrapup.error}</p>}
            {wrapup.summary && (
              <>
                <p>{wrapup.summary}</p>
                <h3>Decisions</h3>
                <ul>{wrapup.decisions.map((d, i) => <li key={i}>{d}</li>)}</ul>
                <h3>Action items</h3>
                <ul>{wrapup.action_items.map((a, i) => <li key={i}><b>{a.owner}</b>: {a.task}</li>)}</ul>
                <small>via {wrapup.model}</small>
                <div className="actions">
                  <button onClick={saveJson}>Download .json</button>
                  <button onClick={saveMarkdown}>Download .md</button>
                  <button onClick={copyMarkdown}>Copy</button>
                </div>
              </>
            )}
          </section>
        )}
        <section>
          <h2>Q&amp;A</h2>
          {qas.map((q, i) => (
            <div key={i} className="qa">
              <p><b>{q.speaker}:</b> {q.question}</p>
              <p>→ {q.answer}</p>
              <small>{q.latency >= 0 ? `${q.latency.toFixed(2)}s to first audio` : 'no audio'} · {q.model_used}</small>
            </div>
          ))}
        </section>
        <section>
          <h2>Rolling summary</h2>
          <p className="summary">{summary || 'Not summarized yet.'}</p>
        </section>
        <section>
          <h2>System log</h2>
          <ul className="log">
            {log.map((l, i) => <li key={i} className={l.kind}><time>{l.at}</time> {l.text}</li>)}
          </ul>
        </section>
      </aside>
    </main>
  )
}
