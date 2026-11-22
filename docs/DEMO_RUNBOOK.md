# Demo-day runbook

Local demo. Everything runs on **your laptop**; teammates join from their own laptops through a
**zrok** HTTPS tunnel. Follow top to bottom. Every step has a health check — do not move to the
next step until its check passes.

Four terminals. PowerShell. All paths relative to the repo root.

| Terminal | What it runs | Port |
|---|---|---|
| 1 | token server (FastAPI) | 8000 |
| 2 | agent worker | 8081 (health only) |
| 3 | zrok share (tunnel) | — |
| 4 | frontend (built + preview) | 5173 |

**The public URL is fixed:** `https://livemeeting-demo.shares.zrok.io`. It is a *reserved* zrok name,
so it survives restarts and reboots — the same link works tomorrow. Put it on a slide if you like.

> **Why zrok and not cloudflared?** The runbook used to use cloudflared. On the college `Students`
> network that no longer works: the firewall matches hostnames in the TLS ClientHello against a
> blocklist and resets the connection, and `trycloudflare.com` and `*.argotunnel.com` are both on it
> (so is Tailscale). `zrok.io` is not. See Troubleshooting 8 for the evidence and how to re-test.

---

## 0. Pre-demo checklist (once, before anyone joins)

**0.1 — zrok present and its environment still enabled**

```powershell
C:\Users\mukun\tools\zrok\zrok2.exe status
```

✅ prints a config table, and under `Environment` both `Account Token` and `EnvZId` show `<<SET>>`.
❌ `Account Token` blank → the environment is gone; re-enable it with the token from
<https://zrok.io> (console → your account): `zrok2.exe enable <TOKEN>`.
❌ binary not found → re-download `zrok_<ver>_windows_amd64.tar.gz` from
<https://github.com/openziti/zrok/releases> and extract `zrok2.exe` to `C:\Users\mukun\tools\zrok\`.

The account credentials live in `%USERPROFILE%\.zrok2`, independent of where the binary sits.

**0.2 — env + keys + clean LiveKit account**

```powershell
conda activate lmc
cd backend; python preflight.py clean; cd ..
```

✅ five `ok` lines then `READY` (or `READY (cleaned)`). ❌ any `MISS` → fill that key in `.env`.
`clean` deletes any room left over from earlier testing, so the demo starts empty.

Note: preflight checks `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `SARVAM_API_KEY` and
`GEMINI_API_KEY`. It does **not** check the `SMTP_*` keys — see 0.6.

**0.3 — no stale agent, server, or tunnel processes**

```powershell
Get-Process python, node, zrok2 -ErrorAction SilentlyContinue | Select-Object Id, ProcessName
```

✅ nothing listed (or nothing you don't recognise). ❌ a leftover `python` → `Stop-Process -Id <id>`.
A stale worker is the worst failure mode: it registers too, LiveKit dispatches the room to *it*, and
your fresh terminal sits silent. A leftover `zrok2` matters too — see Troubleshooting 9.

**0.4 — the tunnel-facing Vite config is in place**

```powershell
Select-String -Path frontend/vite.config.js -Pattern "host: true", "allowedHosts: true", "preview:"
```

✅ all three found. `host: true` and `allowedHosts: true` appear twice each — once under `server`
(for `npm run dev`) and once under `preview` (for `npm run demo`). ❌ missing under `preview` → the
built server will reject the tunnel's `Host` header (Troubleshooting 2).

**0.5 — offline sanity (optional, ~20s)**

```powershell
cd backend; python -m pytest -q; cd ..
```

✅ `21 passed`.

**0.6 — email delivery (only if you intend to demo it) — VERIFIED**

The transcript-by-email feature has been **verified end to end** in a live meeting on 22 Nov 2026: the
wrap-up screen showed "Notes emailed to 1 recipient" and the mail arrived in Gmail with the summary in the
body and the transcript attached as `transcript-demo.md`. Re-check the keys below before each demo.

```powershell
Select-String -Path .env -Pattern "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"
```

✅ all three present and non-empty → email will work as it did in the verified run. Confirm it during Step 5
by joining with your own address in the **Email (optional)** field and pressing **End meeting**, then
check your inbox. If nothing arrives, the error appears in the browser's System log panel.

If the keys are absent, the agent skips mailing silently and everything else works normally.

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

The endpoint takes `room` and `identity` (and an optional `email`). Omitting `identity` returns
HTTP 422, not an error page — useful to know when you are testing by hand.

### Step 2 — Agent worker (terminal 2)

```powershell
conda activate lmc
cd backend
$env:PYTHONUTF8=1
python agent.py start
```

`PYTHONUTF8=1` matters: transcripts contain Devanagari and `₹`, and the default cp1252 console throws
when logging them. Set it on its own line — `set PYTHONUTF8=1 && python …` in cmd.exe captures the
trailing space and dies with `invalid PYTHONUTF8`.

**Health check:**

```powershell
curl.exe http://localhost:8081/
```

✅ `OK` — this endpoint returns **503** until the worker has actually connected to LiveKit, so `OK` is
positive confirmation that it registered, not just that the process started. Cross-check the
`registered worker` log line in terminal 2, which carries an `id` and `region`.

❌ `503` → bad `LIVEKIT_URL`/key, or no internet. ❌ connection refused → the worker crashed on
startup; read terminal 2.

> **This check only works in `start` mode.** The health server is not bound under
> `python agent.py dev` (which the README's local-run section uses), so port 8081 is simply closed and
> `curl` fails — indistinguishable from a dead worker. If you are running `dev`, verify with the
> `registered worker` log line instead; that line is the real evidence either way.

> `start` is production mode: logs are JSON, one line per event. Don't demo the fallback cascade from
> this console — the browser's **System log** panel renders the same events readably (see 3.3).

### Step 3 — Frontend, built (terminal 3)

```powershell
cd frontend
npm run demo
```

`npm run demo` is `vite build && vite preview`. **Use it for anything remote.** `npm run dev` serves
unminified, uncompressed modules — about 2 MB — which is free on localhost and ruinous through a
tunnel, where every request costs ~0.6s instead of ~0.004s. The built version is 3 requests and
208 KB gzipped. Measurements in Troubleshooting 10.

**Health check:**

```powershell
curl.exe -s -o NUL -w "%{http_code}" http://localhost:5173
```

✅ `200`. Terminal 3 should also print `Network: http://10.x.x.x:5173/` — that line only appears when
`host: true` took effect under `preview`, which is exactly what the tunnel needs.

> Trade-off: the built version has no hot reload. Edit with `npm run dev`; re-run `npm run demo` to
> publish a change.

### Step 4 — zrok tunnel (terminal 4)

```powershell
C:\Users\mukun\tools\zrok\zrok2.exe share public --headless -n public:livemeeting-demo http://localhost:5173
```

**The `public:` prefix is load-bearing.** `-n` is a *namespace:name* selector. Passing the bare name
`livemeeting-demo` fails with `namespace 'livemeeting-demo' not found`.

✅ the log prints:

```
access your zrok share at the following endpoints:
 livemeeting-demo.shares.zrok.io
```

Leave this terminal open; closing it ends the share (the reserved *name* survives, the share does not).

❌ `name 'livemeeting-demo' … is in use by share '<token>'` → Troubleshooting 9.

**Health check** — wait a few seconds first, the frontend mapping takes a moment to propagate:

```powershell
curl.exe -s -o NUL -w "%{http_code}" https://livemeeting-demo.shares.zrok.io/
curl.exe -s -o NUL -w "%{http_code}" "https://livemeeting-demo.shares.zrok.io/token?room=healthcheck&identity=probe"
```

✅ `200` from both. The second one matters more than it looks: it proves the tunnel reaches Vite's
preview server **and** that preview's `/token` proxy reaches FastAPI on 8000. A `404` means the
mapping hasn't propagated yet — retry. A `502` means the share is up but nothing is listening on 5173.

> zrok v2 note: the old `zrok reserve` / `zrok share reserved` commands **no longer exist**. Reserved
> names replaced them. Most guides you'll find online are for v1 and will not work with this binary.

### Step 5 — Test join yourself, before sharing anything

Open `https://livemeeting-demo.shares.zrok.io` in your own browser.

1. Allow the microphone when prompted.
2. Join room `demo` as `Mukund`. Put your own address in **Email (optional)** if you are testing 0.6.
3. Say one sentence.

✅ all four of these hold:

- your line appears in the transcript under your own name;
- terminal 2 logs `STT session started for Mukund`;
- the co-pilot shows up as a participant;
- **Hold to ask** → "what did I just say?" → you hear a spoken answer and see `N.NNs to first audio`.

**Then dry-run the parts you cannot fix live.** Still alone in the room, before sharing anything:

1. Click **Summarize now**. ✅ the **System log** panel gets a `rolling summary updated via …` line and the
   Rolling summary panel fills in. ❌ nothing in either → the data channel isn't delivering; rejoin, and if
   it persists check terminal 2 for `publish_data failed`.
2. Click **End meeting** (the red button). ✅ a summary, decisions and `owner: task` action items render in
   the wrap-up panel — one sentence of your own speech is enough content for it to produce something.
   ❌ `wrapup_error` → the whole chain failed; check the Gemini key and your connection now, not in front
   of an audience.
3. On the wrap-up panel, click **Download .md** (and **Download .json**). ✅ both files land in your
   Downloads folder, named `meeting-demo-<timestamp>`, and the .md opens with the summary, decisions,
   action items and the full transcript. **Copy** puts the same markdown on the clipboard — it needs a
   secure context, so it works over the tunnel and on localhost but not over plain http.
4. **If testing email (0.6):** check your inbox now. The agent mails after the wrap-up publishes, once
   per session, to everyone who supplied an address. ❌ nothing after a minute → read the System log for
   the SMTP error. This leg has been verified, so a failure now usually means a changed or revoked
   App Password in `.env`.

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

> Join here: `https://livemeeting-demo.shares.zrok.io`
> Room: `demo` — use your own first name as the identity.
> **Use this HTTPS link.** Allow the mic when the browser asks. Headphones required.

Three warnings worth saying out loud as well:

- **Never the LAN IP over `http://`.** `http://10.x.x.x:5173` looks like it works and then the mic
  prompt never appears — browsers only grant microphone access in a secure context. The zrok URL is
  HTTPS, and that is the whole reason for the tunnel.
- **Headphones, everyone.** Without them one laptop's speaker feeds another's mic, and the co-pilot's
  own spoken answer gets transcribed back as a participant line. The STT start-of-speech threshold was
  raised to help here, but whatever your mic hears is attributed to you by construction.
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
woke. Mention too that the context handed to the model is a rolling summary plus a recent window,
never the whole transcript — so it costs the same at minute 60 as at minute 2.

Try one in Hindi-English code-mix if the audience suits it: Devanagari and Latin render in the same
line. Each track locks to the first confidently-detected language, so a stray mis-detection can no
longer rewrite a line into another script mid-meeting.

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

If email is configured, everyone who entered an address gets the summary and full
transcript as a `.md` attachment, once, after the wrap-up renders — recipients are BCC'd, so the guest
list is not shared.

---

## 4. Teardown

In this order:

1. **Kill the tunnel first** — terminal 4, `Ctrl+C`. While it is up, `/token` is reachable by anyone
   with the URL and will mint a join token for any room; there is no auth on it (single-session MVP,
   by design). This is the one step not to skip. The reserved *name* survives; only the share ends.
2. Terminal 3 — `Ctrl+C` (frontend preview).
3. Terminal 2 — `Ctrl+C` (agent worker).
4. Terminal 1 — `Ctrl+C` (token server).
5. Clear the room and confirm everything is down:

```powershell
cd backend; python preflight.py clean; cd ..
Get-Process python, node, zrok2 -ErrorAction SilentlyContinue
```

✅ `READY (cleaned)` and no processes listed.

Use `Ctrl+C` on the zrok terminal, not Task Manager. A hard kill can orphan the share and block the
next start (Troubleshooting 9).

**If a process was started detached** (no terminal to `Ctrl+C`, e.g. via `Start-Process`), terminate
by PID. Expect the graceful signal to be ignored and a force-kill to be needed:

```powershell
Get-NetTCPConnection -LocalPort 5173 -State Listen | ForEach-Object { $_.OwningProcess }
taskkill /PID <pid>          # graceful first
taskkill /F /PID <pid>       # then force, if it is still alive
```

After force-killing zrok the public URL returns 502 for a short while — the name still exists with no
backend attached. zrok releases the share server-side on its own, so this usually clears without
intervention; confirm with `zrok2.exe overview`, and only delete a share that is still listed. The
reserved **name** must survive (`RESERVED = true`, share token `-`) — that is the fixed URL.

**Confirm the tunnel is really down**, since this is the step that matters:

```powershell
curl.exe -s -o NUL -w "%{http_code}" https://livemeeting-demo.shares.zrok.io/
```

✅ `404` (name reserved, nothing served). ❌ `200` → the share is still up and `/token` is still
minting join tokens for anyone with the link.

---

## 5. Troubleshooting

**1. Mic prompt never appears / "could not access microphone"**
The page was opened over `http://` — LAN IP or `0.0.0.0`. → Open the
`https://livemeeting-demo.shares.zrok.io` URL instead. `localhost` also works for you locally;
nothing else does.

**2. Teammate gets a 403, "Blocked request", or "host not allowed"**
The frontend is rejecting the tunnel's `Host` header. → Confirm `host: true` **and**
`allowedHosts: true` are present under **`preview`** in `frontend/vite.config.js` (check 0.4), then
restart `npm run demo` — the config is only read at startup. A config that only sets these under
`server` works with `npm run dev` and fails with `npm run demo`.

**3. Page loads but Join fails ("Failed to fetch", 500, or 502 on `/token`)**
The token fetch is relative (`/token`), proxied by the Vite preview server to `localhost:8000`.
→ Re-run the Step 1 health check. Frontend up but token server down gives a 502; both down and the
page itself won't load. Teammates never contact port 8000 directly, so there is nothing to repoint on
their side.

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

**8. The tunnel won't start / the URL is unreachable on a restricted network**

The college `Students` network blocks tunnel providers by **SNI** — it reads the hostname out of the
TLS ClientHello and resets the connection. Measured on that network:

| Probe | Result |
|---|---|
| `api.trycloudflare.com:443` | reset, no certificate |
| `region1.v2.argotunnel.com:7844`, real SNI | reset, no certificate |
| `region1.v2.argotunnel.com:7844`, SNI `www.google.com` | **certificate returned** |
| `controlplane.tailscale.com:443` | reset, no certificate |
| `api-v2.zrok.io:443` | certificate returned, HTTP 200 |
| `www.google.com:443` (control) | certificate returned |

It is specifically hostname matching, not DNS, ports, or interception:

- campus DNS returns the genuine public Cloudflare IPs, identical to `1.1.1.1` and `8.8.8.8`;
- `portquiz.net` answers HTTP 200 on ports 80, 443, 7844, 8080 and 2222 — egress is unrestricted;
- every certificate on the network is genuinely issued by Google Trust Services — there is no TLS
  interception.

Cloudflare and Tailscale are on the blocklist; `zrok.io` is not. cloudflared offers no edge-host
override (`tunnel run`'s only TLS flags are for the *origin* side), so it cannot be worked around —
which is why this runbook uses zrok.

To re-test from any network, compare a target against a known-good control:

```powershell
# 1 = handshake completed, 0 = reset or blocked
echo | openssl s_client -connect api-v2.zrok.io:443 -servername api-v2.zrok.io 2>&1 | Select-String "^issuer="
echo | openssl s_client -connect www.google.com:443 -servername www.google.com 2>&1 | Select-String "^issuer="
```

A `0` on the target with `1` on the control means that provider is blocked here. Never read
openssl's `Verify return code: 0 (ok)` as success — it prints that even when no certificate was
exchanged. Only the presence of an `issuer=` line proves a completed handshake.

A phone hotspot bypasses all of this and is the fallback if zrok is ever blocked too.

**9. `name 'livemeeting-demo' … is in use by share '<token>'`**
A previous share was killed hard (Task Manager, crash, reboot) and the orphan still holds the reserved
name. → Release it, then start again:

```powershell
C:\Users\mukun\tools\zrok\zrok2.exe delete share <token>
```

The error message contains the token. To see all of them:
`zrok2.exe overview`. Delete the *share*, never the *name* — deleting the name gives up the fixed URL.

**10. The page takes a long time to load for remote participants (but is instant for you)**
You are serving the development build. → `Ctrl+C` terminal 3 and run `npm run demo` instead of
`npm run dev`.

Why: tunnelled requests cost roughly 150–300× a loopback request, and dev mode is built for loopback.

| | `npm run dev` | `npm run demo` |
|---|---|---|
| Requests per page load | ~12 | **3** |
| JavaScript shipped | ~2041 KB, unminified, uncompressed | 741 KB minified |
| Transferred over the wire | uncompressed | **208 KB gzipped** |

Measured per-request latency for the same asset: **0.004s** on `localhost:5173`, **0.64–1.37s**
through the tunnel. Measured cold load of the built page through the tunnel: `index.html` 0.62s,
`index.js` 1.46s (206 KB), `index.css` 0.81s — fetched in parallel by the browser, so the wall-clock
figure is lower than the sum.

The single 752 KB JS chunk could be split further to let the UI paint before the LiveKit SDK arrives.
Not done: it changes the build configuration of an otherwise verified path.
