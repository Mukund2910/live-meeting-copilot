"""Email the meeting record to whoever was in the room (FR-10).

stdlib smtplib rather than a provider SDK: one send, at the end of a meeting, is
not worth a dependency or an API client. Nothing is stored — addresses live in
the job's memory for the length of the meeting and go when it ends.
"""
import logging
import os
import re
import smtplib
from email.message import EmailMessage

from assembly import render
from models import TranscriptSegment, WrapUp

log = logging.getLogger("lmc.mail")

# Deliberately strict, and applied at the trust boundary in server.py: these
# strings become email headers, where a newline would let a caller inject their
# own (Bcc:, say). No newline survives this pattern.
ADDRESS = re.compile(r"^[^@\s,;:<>\\\"]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}$")


def valid(address: str) -> bool:
    return bool(ADDRESS.match(address))


def configured() -> bool:
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_USER") and os.getenv("SMTP_PASSWORD"))


def compose(room: str, wrapup: WrapUp, transcript: list[TranscriptSegment], to: list[str]) -> EmailMessage:
    lines = [
        f"Meeting notes — {room}",
        "",
        "SUMMARY",
        wrapup.summary,
    ]
    if wrapup.decisions:
        lines += ["", "DECISIONS", *(f"- {d}" for d in wrapup.decisions)]
    if wrapup.action_items:
        lines += ["", "ACTION ITEMS", *(f"- {a.owner}: {a.task}" for a in wrapup.action_items)]
    lines += ["", f"Full transcript attached ({len(transcript)} lines).", "", "— Live Meeting Co-pilot"]

    msg = EmailMessage()
    msg["Subject"] = f"Meeting notes — {room}"
    msg["From"] = os.getenv("SMTP_FROM") or os.environ["SMTP_USER"]
    # Everyone gets the same mail, and nobody gets to see who else was in the
    # meeting: the addresses are not ours to hand around.
    msg["To"] = msg["From"]
    msg["Bcc"] = ", ".join(to)
    msg.set_content("\n".join(lines))
    msg.add_attachment(
        render(transcript).encode(),
        maintype="text",
        subtype="markdown",
        filename=f"transcript-{room}.md",
    )
    return msg


def send(msg: EmailMessage) -> None:
    """Blocking — the caller runs this off the event loop."""
    host, port = os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=30) as s:
        s.starttls()
        s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        s.send_message(msg)
