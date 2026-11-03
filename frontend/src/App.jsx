import { useEffect, useRef, useState } from 'react'
import { Room, RoomEvent, Track } from 'livekit-client'
import { Icon } from './Icon.jsx'

const TOPIC = 'lmc' // must match backend/agent.py
const enc = new TextEncoder()
const dec = new TextDecoder()
const fmt = (ts) => `${String(Math.floor(ts / 60)).padStart(2, '0')}:${String(Math.floor(ts % 60)).padStart(2, '0')}`

// livekit-client reports ParticipantKind.AGENT as 4. The co-pilot gets its own
// tile like any other participant, just labelled as what it is.
const AGENT_KIND = 4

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

const initials = (name) =>
  name
    .split(/[\s._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join('')

// Stable per-name hue, so the same person keeps the same tile colour all meeting.
const hue = (name) => [...name].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 360, 7)

const clock = () => new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

export default function App() {
  const [room, setRoom] = useState(null)
  const [form, setForm] = useState({ room: 'demo', identity: '' })
  const [error, setError] = useState('')
  const [joining, setJoining] = useState(false)
  const [finals, setFinals] = useState([]) // ordered by start_ts, mirrors the assembly service
  const [interims, setInterims] = useState({}) // speaker -> in-progress text
  const [log, setLog] = useState([]) // FR-11 fallback/backoff events, FR-12 latencies
  const [qas, setQas] = useState([])
  const [summary, setSummary] = useState('')
  const [wrapup, setWrapup] = useState(null)
  const [asking, setAsking] = useState(false)
  const [people, setPeople] = useState([])
  const [speaking, setSpeaking] = useState([])
  const [micOn, setMicOn] = useState(true)
  const [panel, setPanel] = useState(null) // null | 'transcript' | 'summary' | 'qa' | 'activity'
  const [captions, setCaptions] = useState(true)
  const [now, setNow] = useState(clock())
  const bottom = useRef(null)

  // Block body on purpose: a concise arrow would return scrollIntoView's value as
  // the effect's cleanup, and React 19 throws "destroy is not a function" on the
  // next run — which unmounts the whole app the first time a transcript arrives.
  useEffect(() => {
    bottom.current?.scrollIntoView({ block: 'end' })
  }, [finals, interims, panel])

  useEffect(() => {
    const t = setInterval(() => setNow(clock()), 10000)
    return () => clearInterval(t)
  }, [])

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
        setPanel('summary') // the result is the point of ending the meeting; show it
        break
      case 'wrapup':
        setWrapup({ ...msg.wrapup, model: msg.model })
        setPanel('summary')
        break
      case 'wrapup_error':
        setWrapup({ error: msg.detail })
        setPanel('summary')
        break
    }
  }

  async function join(e) {
    e.preventDefault()
    setError('')
    setJoining(true)
    try {
      const q = new URLSearchParams(form)
      const res = await fetch(`/token?${q}`)
      if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText)
      const { token, url } = await res.json()
      const r = new Room()
      const roster = () =>
        setPeople(
          [r.localParticipant, ...r.remoteParticipants.values()].map((p) => ({
            id: p.identity,
            isAgent: p.kind === AGENT_KIND,
            isLocal: p === r.localParticipant,
          })),
        )
      r.on(RoomEvent.DataReceived, (payload, _p, _k, topic) => {
        if (topic === TOPIC) onMessage(JSON.parse(dec.decode(payload)))
      })
      // The agent's spoken answers (FR-9) arrive as a normal audio track.
      r.on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === Track.Kind.Audio) document.body.appendChild(track.attach())
      })
      r.on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((el) => el.remove()))
      r.on(RoomEvent.ParticipantConnected, roster)
      r.on(RoomEvent.ParticipantDisconnected, roster)
      r.on(RoomEvent.ActiveSpeakersChanged, (sp) => setSpeaking(sp.map((p) => p.identity)))
      r.on(RoomEvent.Disconnected, () => setRoom(null))
      await r.connect(url, token)
      await r.startAudio()
      await r.localParticipant.setMicrophoneEnabled(true)
      roster()
      setRoom(r)
    } catch (err) {
      setError(String(err.message ?? err))
    } finally {
      setJoining(false)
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

  const toggleMic = async () => {
    const next = !micOn
    await room.localParticipant.setMicrophoneEnabled(next)
    setMicOn(next)
  }

  if (!room) {
    return (
      <div className="lobby">
        <div className="lobby-card">
          <h1>Live Meeting Co-pilot</h1>
          <p className="lede">It listens, keeps the transcript, answers questions out loud, and writes the summary.</p>
          <form onSubmit={join}>
            <label>
              <span>Meeting code</span>
              <input value={form.room} onChange={(e) => setForm({ ...form, room: e.target.value })} required />
            </label>
            <label>
              <span>Your name</span>
              <input
                value={form.identity}
                onChange={(e) => setForm({ ...form, identity: e.target.value })}
                placeholder="Everyone needs a different name"
                required
                autoFocus
              />
            </label>
            <button className="primary" disabled={joining}>
              {joining ? 'Joining…' : 'Join now'}
            </button>
            {error && <p className="error">{error}</p>}
          </form>
          <p className="note">
            Free-tier model inputs may be used by the provider for model improvement. Not for confidential meetings.
          </p>
        </div>
      </div>
    )
  }

  const live = [...finals.slice(-2), ...Object.values(interims)].slice(-3)
  const panels = {
    transcript: 'Transcript',
    summary: 'Summary',
    qa: 'Questions',
    activity: 'Activity',
  }

  return (
    <div className={`call ${panel ? 'with-panel' : ''}`}>
      <main className="stage">
        <div className="tiles" data-count={Math.min(people.length, 5)}>
          {people.map((p) => (
            <div key={p.id} className={`tile ${speaking.includes(p.id) ? 'speaking' : ''} ${p.isAgent ? 'agent' : ''}`}>
              <div className="avatar" style={{ '--h': hue(p.id) }}>
                {p.isAgent ? <Icon name="sparkle" /> : initials(p.id)}
              </div>
              <span className="name">
                {p.isAgent ? 'Co-pilot' : p.id}
                {p.isLocal && ' (you)'}
              </span>
              {p.isLocal && !micOn && (
                <span className="muted-badge" title="Your microphone is off">
                  <Icon name="mic-off" />
                </span>
              )}
            </div>
          ))}
        </div>

        {captions && live.length > 0 && (
          <div className="captions" aria-live="polite">
            {live.map((s, i) => (
              <p key={`${s.speaker_id}-${s.start_ts}-${i}`} className={s.is_final ? '' : 'interim'}>
                <b>{s.speaker_id}</b> {s.text}
              </p>
            ))}
          </div>
        )}
      </main>

      {panel && (
        <aside className="panel">
          <header>
            <h2>{panels[panel]}</h2>
            <button className="icon ghost" onClick={() => setPanel(null)} title="Close panel" aria-label="Close panel">
              <Icon name="close" />
            </button>
          </header>

          <div className="panel-body">
            {panel === 'transcript' && (
              <div className="transcript">
                {finals.length === 0 && <p className="empty">Nothing said yet.</p>}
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
              </div>
            )}

            {panel === 'summary' && (
              <>
                {wrapup?.pending && <p className="empty">Writing the wrap-up…</p>}
                {wrapup?.error && <p className="error">{wrapup.error}</p>}
                {wrapup?.summary && (
                  <section className="wrapup">
                    <h3>Meeting wrap-up</h3>
                    <p>{wrapup.summary}</p>
                    {wrapup.decisions.length > 0 && (
                      <>
                        <h4>Decisions</h4>
                        <ul>{wrapup.decisions.map((d, i) => <li key={i}>{d}</li>)}</ul>
                      </>
                    )}
                    {wrapup.action_items.length > 0 && (
                      <>
                        <h4>Action items</h4>
                        <ul className="actions-list">
                          {wrapup.action_items.map((a, i) => (
                            <li key={i}>
                              <span className="owner">{a.owner}</span>
                              {a.task}
                            </li>
                          ))}
                        </ul>
                      </>
                    )}
                    <small>via {wrapup.model}</small>
                    <div className="actions">
                      <button onClick={saveMarkdown}>Download .md</button>
                      <button onClick={saveJson}>Download .json</button>
                      <button onClick={copyMarkdown}>Copy</button>
                    </div>
                  </section>
                )}
                <h3>Running summary</h3>
                <p className="summary">{summary || 'Not summarized yet. It updates on its own every couple of minutes.'}</p>
              </>
            )}

            {panel === 'qa' && (
              <>
                {qas.length === 0 && <p className="empty">Hold the ask button and speak a question. The answer is read out loud.</p>}
                {qas.map((q, i) => (
                  <div key={i} className="qa">
                    <p className="q">
                      <b>{q.speaker}</b> {q.question}
                    </p>
                    <p className="a">{q.answer}</p>
                    <small>
                      {q.latency >= 0 ? `${q.latency.toFixed(2)}s to first audio` : 'no audio'} · {q.model_used}
                    </small>
                  </div>
                ))}
              </>
            )}

            {panel === 'activity' && (
              <ul className="log">
                {log.length === 0 && <p className="empty">Model fallbacks and timings show up here.</p>}
                {log.map((l, i) => (
                  <li key={i} className={l.kind}>
                    <time>{l.at}</time> {l.text}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </aside>
      )}

      <footer className="bar">
        <div className="meta">
          <span className="time">{now}</span>
          <span className="sep">|</span>
          <span className="code">{room.name}</span>
        </div>

        <div className="controls">
          <button
            className={`icon round ${micOn ? '' : 'danger'}`}
            onClick={toggleMic}
            title={micOn ? 'Turn off microphone' : 'Turn on microphone'}
            aria-label={micOn ? 'Turn off microphone' : 'Turn on microphone'}
          >
            <Icon name={micOn ? 'mic' : 'mic-off'} />
          </button>

          <button
            className={`ask ${asking ? 'on' : ''}`}
            onPointerDown={startAsk}
            onPointerUp={endAsk}
            onPointerLeave={endAsk}
            onKeyDown={(e) => (e.key === ' ' || e.key === 'Enter') && !e.repeat && startAsk()}
            onKeyUp={(e) => (e.key === ' ' || e.key === 'Enter') && endAsk()}
          >
            <Icon name="sparkle" />
            {asking ? 'Listening… release to ask' : 'Hold to ask'}
          </button>

          <button className="icon round" onClick={() => send('summarize_now')} title="Summarize now" aria-label="Summarize now">
            <Icon name="notes" />
          </button>

          <button className="icon round danger" onClick={() => send('end_meeting')} title="End meeting and write the wrap-up" aria-label="End meeting">
            <Icon name="hangup" />
          </button>
        </div>

        <div className="right">
          <button
            className={`icon round ${captions ? 'active' : ''}`}
            onClick={() => setCaptions((c) => !c)}
            title={captions ? 'Hide captions' : 'Show captions'}
            aria-label={captions ? 'Hide captions' : 'Show captions'}
          >
            <Icon name="captions" />
          </button>
          {Object.entries(panels).map(([key, label]) => (
            <button
              key={key}
              className={`icon round ${panel === key ? 'active' : ''}`}
              onClick={() => setPanel((p) => (p === key ? null : key))}
              title={label}
              aria-label={label}
            >
              <Icon name={key} />
              {key === 'qa' && qas.length > 0 && <i className="dot" />}
            </button>
          ))}
          <button className="leave" onClick={() => room.disconnect()} title="Leave the call">
            Leave
          </button>
        </div>
      </footer>
    </div>
  )
}
