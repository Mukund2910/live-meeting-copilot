"""Co-pilot agent worker: joins the room and wires the pipeline (FR-1, FR-2).

Run:  python agent.py dev
"""
import asyncio
import json
import logging
import os

from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import AgentServer, AutoSubscribe, JobContext, cli

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

# Imported after load_dotenv, not before: stt and qa pick their provider plugin at
# import time (plugins must register on the main thread), and that choice reads
# STT_PROVIDER / TTS_PROVIDER from the .env loaded just above.
import llm as llm_mod  # noqa: E402
from assembly import Assembly  # noqa: E402
from context import RollingSummarizer  # noqa: E402
from qa import QA, make_tts  # noqa: E402
import mailer  # noqa: E402
from models import WrapUp  # noqa: E402
from stt import LiveKitSTTSession, make_provider  # noqa: E402
from wrapup import wrap_up  # noqa: E402

log = logging.getLogger("lmc.agent")

TOPIC = "lmc"  # data-channel topic shared with the React client
AGENT_KIND = rtc.ParticipantKind.Value("PARTICIPANT_KIND_AGENT")

server = AgentServer()


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    room = ctx.room
    background: set[asyncio.Task] = set()

    def spawn(coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        background.add(t)
        t.add_done_callback(background.discard)
        return t

    async def publish(msg: dict) -> None:
        try:
            await room.local_participant.publish_data(json.dumps(msg), reliable=True, topic=TOPIC)
        except Exception:  # noqa: BLE001 — a dropped UI update must never stall the pipeline
            log.exception("publish_data failed")

    def on_llm_event(ev: dict) -> None:
        spawn(publish({"type": "llm_event", "event": ev, "ts": asm.now()}))  # FR-11: surfaced, not just logged

    asm = Assembly(publish)
    chain = llm_mod.from_env(on_llm_event)
    stt_provider = make_provider()
    sessions: dict[str, LiveKitSTTSession] = {}
    stt_tasks: dict[str, asyncio.Task] = {}

    voice = make_tts()
    source = rtc.AudioSource(voice.sample_rate, voice.num_channels)
    qa: QA | None = None
    summarizer = RollingSummarizer(
        asm,
        chain,
        publish,
        busy=lambda: qa is not None and qa.busy,
        interval_s=float(os.getenv("SUMMARY_INTERVAL_S", "90")),
        window_s=float(os.getenv("RECENT_WINDOW_S", "120")),
    )
    qa = QA(asm, summarizer, chain, voice, source, publish, flush_stt=lambda who: sessions[who].flush() if who in sessions else None)
    wrapup_task: asyncio.Task | None = None
    emails: dict[str, str] = {}  # identity -> address, this meeting only; never written anywhere

    async def transcribe(identity: str, track: rtc.Track) -> None:
        # FR-3: one STT session per participant track; the identity is bound here,
        # at wiring time, so every segment is attributed by construction.
        session = sessions[identity] = LiveKitSTTSession(stt_provider, identity, asm.t0)
        frames = (ev.frame async for ev in rtc.AudioStream(track, sample_rate=16000, num_channels=1))
        log.info("STT session started for %s", identity)
        try:
            async for seg in session.run(frames):
                asm.submit(seg)
        except Exception:  # noqa: BLE001 — one speaker's STT failing must not take down the others
            log.exception("STT session for %s failed", identity)
        finally:
            if sessions.get(identity) is session:
                sessions.pop(identity)
            log.info("STT session ended for %s", identity)

    def is_human(p: rtc.RemoteParticipant) -> bool:
        return p.kind != AGENT_KIND

    def remember_email(p: rtc.RemoteParticipant) -> None:
        # Recorded on arrival and kept: by the time the notes go out the person has
        # usually left, and remote_participants no longer contains them.
        if is_human(p) and p.metadata and mailer.valid(p.metadata):
            emails[p.identity] = p.metadata

    @room.on("participant_connected")
    def on_participant_connected(p: rtc.RemoteParticipant) -> None:
        remember_email(p)

    @room.on("track_subscribed")
    def on_track_subscribed(track: rtc.Track, pub: rtc.RemoteTrackPublication, p: rtc.RemoteParticipant) -> None:
        # FR-2: each human's own track, never a mixed stream.
        if track.kind != rtc.TrackKind.KIND_AUDIO or not is_human(p):
            return
        if old := stt_tasks.pop(p.identity, None):
            old.cancel()
        stt_tasks[p.identity] = spawn(transcribe(p.identity, track))

    @room.on("track_unsubscribed")
    def on_track_unsubscribed(track: rtc.Track, pub: rtc.RemoteTrackPublication, p: rtc.RemoteParticipant) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO and (t := stt_tasks.pop(p.identity, None)):
            t.cancel()

    async def run_wrapup() -> None:
        log.info("meeting ended; generating wrap-up")
        await publish({"type": "wrapup_pending"})
        try:
            result, model = await wrap_up(summarizer, chain)
        except llm_mod.AllModelsFailed as e:
            log.error("wrap-up failed: %s", e)
            await publish({"type": "wrapup_error", "detail": str(e)})
            return
        log.info("WRAP-UP via %s:\n%s", model, result.model_dump_json(indent=2))
        await publish({"type": "wrapup", "wrapup": result.model_dump(), "model": model})
        await mail_notes(result)

    async def mail_notes(result: WrapUp) -> None:
        """One send, once the wrap-up exists, to everyone who was in the room.

        Not as each participant leaves: the wrap-up does not exist until the
        meeting is over, so an early leaver would get notes with no summary.
        """
        to = sorted(set(emails.values()))
        if not to:
            return
        if not mailer.configured():
            log.warning("%d participant(s) gave an address but SMTP is not configured", len(to))
            await publish({"type": "mail", "ok": False, "detail": "email is not configured on the agent"})
            return
        try:
            msg = mailer.compose(room.name, result, asm.transcript, to)
            await asyncio.to_thread(mailer.send, msg)  # smtplib blocks; keep it off the loop
        except Exception as e:  # noqa: BLE001 — a failed send must not take the meeting with it
            log.exception("sending the notes failed")
            await publish({"type": "mail", "ok": False, "detail": f"{type(e).__name__}: {e}"})
            return
        log.info("meeting notes emailed to %d recipient(s)", len(to))
        await publish({"type": "mail", "ok": True, "count": len(to)})

    def end_meeting() -> asyncio.Task:
        nonlocal wrapup_task
        if wrapup_task is None:  # the meeting ends once; repeat triggers reuse the result
            wrapup_task = spawn(run_wrapup())
        return wrapup_task

    @room.on("participant_disconnected")
    def on_participant_disconnected(p: rtc.RemoteParticipant) -> None:
        if any(is_human(x) for x in room.remote_participants.values()):
            return

        async def finish() -> None:
            await end_meeting()
            ctx.shutdown("all participants left")

        spawn(finish())

    @room.on("data_received")
    def on_data(packet: rtc.DataPacket) -> None:
        if packet.topic != TOPIC or packet.participant is None:
            return
        try:
            msg = json.loads(packet.data)
        except ValueError:
            return
        who = packet.participant.identity
        match msg.get("type"):
            case "ask_start":
                qa.ask_start(who)
            case "ask_end":
                spawn(qa.ask_end(who))
            case "simulate_rate_limit":
                chain.simulate_rate_limit()
            case "summarize_now":
                spawn(summarizer.summarize_once())
            case "end_meeting":
                end_meeting()

    # Handlers are registered before connect so tracks of people already in the
    # room are caught by the same code path as late joiners.
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    track = rtc.LocalAudioTrack.create_audio_track("copilot-voice", source)
    await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
    for p in room.remote_participants.values():
        remember_email(p)  # people already here when the agent arrived
    spawn(asm.run())
    spawn(summarizer.run())
    log.info("co-pilot joined room %s", room.name)  # FR-1


if __name__ == "__main__":
    cli.run_app(server)
