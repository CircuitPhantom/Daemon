"""Live camera: during a web call Daemon can see what the phone's (or laptop's) camera shows.

While you talk the page sends a picture about once a second (POST /api/live/frame) and gets an id back; your turn names the
newest one (/talk/stream?frame=ID) and the model looks at it together with what you said. The pictures stay in memory
for two minutes and are never written to disk, and a picture is not sent to the model again with later messages.
config.yaml: live_voice.camera (default true), live_voice.camera_px (the longer side of a picture).
"""
import base64
import collections
import threading
import time
import uuid

from fastapi import APIRouter, Body, HTTPException

import model_config

router = APIRouter()
KEEP, MAX_AGE, MAX_BYTES = 8, 120, 3_000_000
_frames = collections.OrderedDict()          # id -> (jpeg bytes, time)
_lock = threading.Lock()

SEEN = ("[Live camera: the attached picture is what the user's camera shows at this moment. Answer from it when they "
        "mean something they are showing (\"this\", \"here\", \"what do you see\"). If it is too blurry, dark or far away for "
        "that, say what to change instead of guessing. If they talk about something else, do not mention the picture.]")
BLIND = "[The user has the live camera on, but this model cannot look at pictures. Say so if they ask about what they show.]"
AFTER = "[The user's live camera was on; that picture is no longer shown to you.]"


def on():
    return bool(model_config.live_voice["enabled"] and model_config.live_voice["camera"])


@router.post("/api/live/frame")
def add(data: bytes = Body(..., media_type="image/jpeg")):
    if not on():
        raise HTTPException(status_code=409, detail="the live camera is off (Settings, Voice)")
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="the picture is too large")
    if not data.startswith(b"\xff\xd8\xff"):
        raise HTTPException(status_code=400, detail="not a JPEG picture")
    fid = uuid.uuid4().hex[:12]
    with _lock:
        _expire()
        _frames[fid] = (data, time.time())
        while len(_frames) > KEEP:
            _frames.popitem(last=False)
    return {"id": fid}


def _expire():
    for k in [k for k, (_, t) in _frames.items() if time.time() - t > MAX_AGE]:
        del _frames[k]


def get(fid):
    """The picture as base64, or None. It can be asked for twice (thinking ahead, then the turn itself)."""
    if not fid or not on():
        return None
    with _lock:
        _expire()
        e = _frames.get(fid)
    return base64.b64encode(e[0]).decode() if e else None
