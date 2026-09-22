"""Token endpoint for the React client (FR-5).

Run:  uvicorn server:app --port 8000
"""
import os
import re

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from livekit import api

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
app = FastAPI()
NAME = re.compile(r"^[\w .-]{1,40}$")


@app.get("/token")
def token(room: str, identity: str) -> dict[str, str]:
    # Validate at the trust boundary: these strings end up in a signed JWT.
    if not NAME.match(room) or not NAME.match(identity):
        raise HTTPException(400, "room and identity: 1-40 letters, digits, space, . _ -")
    jwt = (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity(identity)
        .with_name(identity)
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )
    return {"token": jwt, "url": os.environ["LIVEKIT_URL"]}
