# Demo-day runbook

Local demo. Everything runs on **your laptop**; teammates join from their own laptops through a
cloudflared HTTPS tunnel. Follow top to bottom. Every step has a health check — do not move to the
next step until its check passes.

Four terminals. PowerShell. All paths relative to the repo root.

| Terminal | What it runs | Port |
|---|---|---|
| 1 | token server (FastAPI) | 8000 |
| 2 | agent worker | 8081 (health only) |
| 3 | cloudflared tunnel | — |
| 4 | Vite dev server | 5173 |

---

## 0. Pre-demo checklist (once, before anyone joins)

**0.1 — cloudflared installed?**

```powershell
cloudflared --version
```

✅ prints a version. ❌ `not recognized` → `winget install --id Cloudflare.cloudflared`, then reopen the terminal.

**0.2 — env + keys + clean LiveKit account**

```powershell
conda activate lmc
cd backend; python preflight.py clean; cd ..
```

✅ five `ok` lines then `READY` (or `READY (cleaned)`). ❌ any `MISS` → fill that key in `.env`.
`clean` deletes any room left over from earlier testing, so the demo starts empty.

**0.3 — no stale agent or server processes**

```powershell
Get-Process python, cloudflared, node -ErrorAction SilentlyContinue | Select-Object Id, ProcessName
```

✅ nothing listed (or nothing you don't recognise). ❌ a leftover `python` → `Stop-Process -Id <id>`.
A stale worker is the worst failure mode: it registers too, LiveKit dispatches the room to *it*, and
your fresh terminal sits silent.

**0.4 — the tunnel-facing Vite config is in place**

```powershell
Select-String -Path frontend/vite.config.js -Pattern "host: true", "allowedHosts: true"
```

✅ both lines found. ❌ missing → the tunnel will 403 every teammate (Troubleshooting 2).

**0.5 — offline sanity (optional, ~15s)**

```powershell
cd backend; python -m pytest -q; cd ..
```

✅ `17 passed`.

---

## 1. Startup sequence

### Step 1 — Token server (terminal 1)

```powershell
conda activate lmc
cd backend
uvicorn server:app --port 8000
```

**Health check** (terminal 1 is blocked; run this in any other terminal):

```powershell
curl.exe "http://localhost:8000/token?room=healthcheck&identity=probe"
```

✅ JSON containing `"token":"eyJ…"` and `"url":"wss://…"`. That one call proves FastAPI is up, `.env`
loaded, and the LiveKit keys can sign a JWT. ❌ connection refused → uvicorn isn't running. ❌ a
`KeyError` traceback → a `LIVEKIT_*` key is missing from `.env`.

### Step 2 — Agent worker (terminal 2)

```powershell
conda activate lmc
cd backend
$env:PYTHONUTF8=1
python agent.py start
```

`PYTHONUTF8=1` matters: transcripts contain Devanagari and `₹`, and the default cp1252 console throws
when logging them.

**Health check:**

```powershell
curl.exe http://localhost:8081/
```

✅ `OK` — this endpoint returns **503** until the worker has actually connected to LiveKit, so `OK` is
positive confirmation that it registered, not just that the process started. Cross-check the
`registered worker` log line in terminal 2, which carries an `id` and `region`.

❌ `503` → bad `LIVEKIT_URL`/key, or no internet. ❌ connection refused → the worker crashed on
startup; read terminal 2.

> `start` is production mode: logs are JSON, one line per event. Don't demo the fallback cascade from
> this console — the browser's **System log** panel renders the same events readably (see 3.3).

### Step 3 — cloudflared tunnel (terminal 3)

```powershell
cloudflared tunnel --url http://localhost:5173
```

**Where the URL appears:** a few seconds in, cloudflared prints a boxed banner in this terminal:

```
+--------------------------------------------------------------------------------------------+
|  Your quick Tunnel has been created! Visit it at (it may take some time to be reachable):  |
|  https://random-words-here.trycloudflare.com                                               |
+--------------------------------------------------------------------------------------------+
```

Copy that `https://….trycloudflare.com` URL. It is new every run — don't reuse yesterday's. Leave
this terminal open; closing it kills the tunnel.

**Health check:** the banner appeared and no `ERR` lines follow it. A 502 if you open it right now is
expected — Vite isn't up yet. That's Step 4.

### Step 4 — Vite dev server (terminal 4)

```powershell
cd frontend
npm run dev
```

**Health check:**

```powershell
curl.exe -s -o NUL -w "%{http_code}" http://localhost:5173
```

✅ `200`. Terminal 4 should also print a `Network: http://192.168.x.x:5173/` line — that line only
appears when `host: true` took effect, which is exactly what the tunnel needs.

### Step 5 — Test join yourself, before sharing anything

Open the `https://….trycloudflare.com` URL in your own browser.

1. Allow the microphone when prompted.
2. Join room `demo` as `Mukund`.
3. Say one sentence.

✅ all four of these hold:

- your line appears in the transcript under your own name;
- terminal 2 logs `STT session started for Mukund`;
- the co-pilot shows up as a participant;
- **Hold to ask** → "what did I just say?" → you hear a spoken answer and see `N.NNs to first audio`.

**Then dry-run the two parts you cannot fix live.** Still alone in the room, before sharing anything:

1. Click **Summarize now**. ✅ the **System log** panel gets a `rolling summary updated via …` line and the
   Rolling summary panel fills in. ❌ nothing in either → the data channel isn't delivering; rejoin, and if
   it persists check terminal 2 for `publish_data failed`.
2. Click **End meeting**. ✅ a summary, decisions and `owner: task` action items render in the wrap-up panel
   — one sentence of your own speech is enough content for it to produce something. ❌ `wrapup_error` → the
   whole chain failed; check the Gemini key and your connection now, not in front of an audience.
3. On the wrap-up panel, click **Download .md** (and **Download .json**). ✅ both files land in your
   Downloads folder, named `meeting-demo-<timestamp>`, and the .md opens with the summary, decisions,
   action items and the full transcript. **Copy** puts the same markdown on the clipboard — it needs a
   secure context, so it works over the tunnel and on localhost but not over plain http.

Both LLM steps are mid-demo round-trips with nothing to fall back on if the plumbing is wrong — which is exactly
why they get verified while you can still fix them.

❌ any of these → Troubleshooting, and fix it before teammates are watching.

Then **leave the room** — don't just reload — and run `cd backend; python preflight.py clean` once more.
This matters more than it looks: wrap-up runs **once per agent session**, and repeat triggers reuse the
first result. If you stay in the room you ended, **End meeting** will do nothing in the real demo. Leaving
ends the session (the worker shuts the job down once the last human is gone), so the demo gets a fresh one.

---

## 2. Share step

Send teammates **exactly this**, nothing else:

> Join here: `https://<your-random-words>.trycloudflare.com`
> Room: `demo` — use your own first name as the identity.
> **Use this HTTPS link.** Allow the mic when the browser asks. Headphones required.

Three warnings worth saying out loud as well:

- **Never the LAN IP over `http://`.** `http://192.168.x.x:5173` looks like it works and then the mic
  prompt never appears — browsers only grant microphone access in a secure context. The
  `trycloudflare.com` URL is HTTPS, and that is the whole reason for the tunnel.
- **Headphones, everyone.** Without them one laptop's speaker feeds another's mic, and the co-pilot's
  own spoken answer gets transcribed back as a participant line.
- **A different name each.** Identity is the attribution key (FR-2); two people joining as `Guest`
  collapse into one speaker.

---

## 3. Live demo script

### 3.1 — Attribution across overlap (FR-2, FR-3, FR-4)

Have two teammates talk **at the same time**, deliberately, for a few seconds. Then a third speaks
alone.

Point out: both overlapping lines are present, each under the right person, ordered by when they
*started* — not merged, not dropped. Say that this is per-track STT, one session bound to each
participant's own audio track, so attribution is wiring rather than inference. No diarization
involved.

### 3.2 — Live voice Q&A (FR-8, FR-9, FR-12)

After a few minutes of real discussion — budget numbers, a decision, someone agreeing to do something,
all of which feed 3.4 — hold **Hold to ask co-pilot** and ask something that needs the earlier
conversation:

> "What did we decide about the budget?"

Release. The answer is spoken into the room so everyone hears it, and appears in the Q&A panel with
`N.NNs to first audio`.

Point out: that number is measured question-**end** → first audio **frame**, not from when the handler
woke. Typical 3.5–4.8s. Mention too that the context handed to the model is a rolling summary plus a
recent window, never the whole transcript — so it costs the same at minute 60 as at minute 2.

Try one in Hindi-English code-mix if the audience suits it: Devanagari and Latin render in the same
line.

### 3.3 — Rate-limit fallback cascade (FR-7, FR-11)

Nothing to click — point at the **System log** panel whenever it shows a cascade. On the free tier
these happen on their own, and every one is surfaced live:

```
backoff  · gemini-3.6-flash      · HTTP 429; cooling down …s (provider retry hint)
fallback · gemini-3.5-flash-lite · cascading from gemini-3.6-flash
```

The answer still arrives, a second or two later, from the next model. Point out that the backoff
interval comes from the provider's own retry hint when it sends one — no RPM/RPD number is hardcoded
anywhere, because free-tier quotas change without notice.

If the demo happens to run clean and the panel stays quiet, say what *would* appear and move on; the
chain is covered by `test_core.py` offline, and a quiet log is the system working. (A **Simulate 429**
button used to force this on cue. It was removed; `FallbackLLM.simulate_rate_limit()` still exists if
you ever want it back.)

### 3.4 — End-of-meeting wrap-up (FR-10)

Click **End meeting**.

A structured summary, the decisions list, and `owner: task` action items appear. Point out that it's
JSON-validated before render: a malformed model response counts as a failure and cascades down the
chain rather than displaying garbage.

---

## 4. Teardown

In this order:

1. **Kill the tunnel first** — terminal 3, `Ctrl+C`. While it is up, `/token` is reachable by anyone
   with the URL and will mint a join token for any room; there is no auth on it (single-session MVP,
   by design). This is the one step not to skip.
2. Terminal 4 — `Ctrl+C` (Vite).
3. Terminal 2 — `Ctrl+C` (agent worker).
4. Terminal 1 — `Ctrl+C` (token server).
5. Clear the room and confirm everything is down:

```powershell
cd backend; python preflight.py clean; cd ..
Get-Process python, cloudflared, node -ErrorAction SilentlyContinue
```

✅ `READY (cleaned)` and no processes listed.

---

## 5. Troubleshooting

**1. Mic prompt never appears / "could not access microphone"**
The page was opened over `http://` — LAN IP or `0.0.0.0`. → Open the `https://….trycloudflare.com`
URL instead. `localhost` also works for you locally; nothing else does.

**2. Teammate gets a 403, "Blocked request", or "host not allowed"**
Vite is rejecting the tunnel's `Host` header. → Confirm `host: true` **and** `allowedHosts: true` in
`frontend/vite.config.js` (check 0.4), then restart `npm run dev` — the config is only read at startup.

**3. Page loads but Join fails ("Failed to fetch", 500, or 502 on `/token`)**
The token fetch is relative (`/token`), proxied by Vite to `localhost:8000`. → Re-run the Step 1 health
check. Vite up but token server down gives a 502; both down and the page itself won't load. Teammates
never contact port 8000 directly, so there is nothing to repoint on their side.

**4. Everyone joins fine, but the co-pilot never appears and every panel stays empty**
LiveKit dispatches an agent **when the room is created**, not when the worker starts. A room that
already exists — because a browser tab somewhere is still connected to it — will never get an agent,
no matter how healthy the worker is. This is the trap: `curl.exe http://localhost:8081/` says `OK`,
the worker logs `registered worker`, and no job request ever arrives.
→ Close every tab on that room, run `cd backend; python preflight.py clean`, and only then join. The
order that always works is **worker first, room second**. To confirm who is actually in a room:

```powershell
cd backend; python preflight.py
```

It lists live rooms; a room with participants and no agent is this failure.

**5. Everyone's in the room, transcript works, but the co-pilot does nothing**
The worker isn't registered, or a *stale* worker took the job. → `curl.exe http://localhost:8081/` must
return `OK`. If it does but the room has no co-pilot participant, a second worker process is holding
the dispatch: `Get-Process python`, kill the one you didn't start, have everyone rejoin. LiveKit
dispatches a room once, at join time, so restarting the worker mid-meeting does **not** retroactively
join it.

**6. One participant's lines never appear**
Their mic is muted at the OS level, or they joined before allowing it. → Terminal 2 logs
`STT session started for <name>` once per person; no line means no audio track was published. Have them
rejoin and allow the mic.

**7. The co-pilot's own answers appear as transcript lines**
Someone isn't wearing headphones. → Headphones. The agent's own track is filtered out by participant
kind, but a speaker bleeding into a human mic is indistinguishable from that human talking.
