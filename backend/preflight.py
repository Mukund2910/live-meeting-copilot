"""Pre-demo check: do the keys load, and is the LiveKit account clean?

    python preflight.py          # report keys + any live rooms
    python preflight.py clean    # also delete those rooms, so the demo starts empty
"""
import asyncio
import os
import sys

from dotenv import load_dotenv
from livekit import api

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

REQUIRED = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "SARVAM_API_KEY", "GEMINI_API_KEY")


async def main(clean: bool) -> int:
    missing = [k for k in REQUIRED if not os.getenv(k)]
    for k in REQUIRED:
        print(f"  {'ok  ' if os.getenv(k) else 'MISS'} {k}")
    if missing:
        print(f"FAIL: {len(missing)} key(s) missing from .env")
        return 1

    lk = api.LiveKitAPI()  # also proves the LiveKit credentials actually work
    try:
        rooms = (await lk.room.list_rooms(api.ListRoomsRequest())).rooms
        for r in rooms:
            print(f"  room {r.name!r}: {r.num_participants} participant(s)")
            if clean:
                await lk.room.delete_room(api.DeleteRoomRequest(room=r.name))
                print(f"  deleted {r.name!r}")
        if rooms and not clean:
            print("WARN: rooms still live — rerun with 'clean' to start fresh")
            return 1
        print("READY" if not rooms else "READY (cleaned)")
        return 0
    finally:
        await lk.aclose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main("clean" in sys.argv[1:])))
