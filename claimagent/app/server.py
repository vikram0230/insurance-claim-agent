"""FastAPI server for the live sweep.

Run:  uv run uvicorn claimagent.app.server:app --host 0.0.0.0 --port 8000

Endpoints
    POST /api/sweeps                          start a sweep -> {sweep_id}
    GET  /api/sweeps/{id}                     sweep record + computed status
    POST /api/sweeps/{id}/keyframes           multipart: image (JPEG), meta (JSON), depth?, confidence?
    GET  /api/sweeps/{id}/frames/{file}       open a saved frame (every frame_ref resolves here)
    POST /api/sweeps/{id}/end                 end the sweep
    WS   /ws/sweeps/{id}                      live voice + camera bridge (see live.py)
    GET  /                                    browser test client

No authentication by design (the brief excludes it). Bind to localhost, or to the LAN
only while testing with the phone.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from claimagent.capture.store import FrameMeta, KeyframeStore
from claimagent.config import Settings, settings

from .live import LiveBridge
from .session import SweepSession

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("claimagent")

STATIC = Path(__file__).parent / "static"
MAX_KEYFRAME_BYTES = 8_000_000
MAX_DEPTH_BYTES = 4 * 512 * 512

app = FastAPI(title="Library contents claim agent")
store = KeyframeStore(settings.sweeps_dir)
sessions: dict[str, SweepSession] = {}
bridges: dict[str, LiveBridge] = {}


def ui_state(s: SweepSession) -> dict:
    """Persist the session and return what the live inventory panel shows."""
    s.save(settings.sweeps_dir)
    return {
        "status": s.status(),
        "shelves": [vars(x) for x in s.shelves.values()],
        "sightings": [vars(x) for x in s.sightings],
        "facts": [vars(x) for x in s.facts],
        "ended": s.ended_at is not None,
    }


def get_session(sweep_id: str) -> SweepSession:
    s = sessions.get(sweep_id)
    if s is None:
        raise HTTPException(404, "unknown sweep")
    return s


class StartSweep(BaseModel):
    country: Optional[str] = None
    currency: Optional[str] = None
    device: str = ""


@app.post("/api/sweeps")
def start_sweep(body: StartSweep) -> dict:
    s = SweepSession.new(body.country or settings.country, body.currency or settings.currency, body.device[:80])
    sessions[s.id] = s
    s.save(settings.sweeps_dir)
    return {"sweep_id": s.id, "country": s.country, "currency": s.currency}


@app.get("/api/sweeps/{sweep_id}")
def sweep_state(sweep_id: str) -> dict:
    return ui_state(get_session(sweep_id))


@app.post("/api/sweeps/{sweep_id}/keyframes")
async def upload_keyframe(
    sweep_id: str,
    image: UploadFile = File(...),
    meta: str = Form(...),
    depth: Optional[UploadFile] = File(None),
    confidence: Optional[UploadFile] = File(None),
) -> dict:
    s = get_session(sweep_id)
    if s.ended_at:
        raise HTTPException(409, "sweep has ended")
    jpeg = await image.read(MAX_KEYFRAME_BYTES + 1)
    if len(jpeg) > MAX_KEYFRAME_BYTES:
        raise HTTPException(413, "keyframe too large")
    try:
        frame_meta = FrameMeta.model_validate(json.loads(meta))
        rec = store.save(
            sweep_id, jpeg, frame_meta,
            depth=(await depth.read(MAX_DEPTH_BYTES + 1)) if depth else None,
            confidence=(await confidence.read(MAX_DEPTH_BYTES + 1)) if confidence else None,
        )
    except (ValueError, ValidationError) as exc:
        raise HTTPException(422, str(exc)[:300])
    note = s.on_keyframe(rec)
    bridge = bridges.get(sweep_id)
    if bridge:
        if note:
            await bridge.notify(note.message)
        await bridge.push_state()
    else:
        ui_state(s)
    return {"frame_ref": rec.frame_ref, "issues": rec.issues, "sharpness": rec.sharpness,
            "coaching": note.message if note else None}


@app.get("/api/sweeps/{sweep_id}/frames/{name}")
def get_frame(sweep_id: str, name: str) -> FileResponse:
    if "/" in name or ".." in name:
        raise HTTPException(400, "bad frame name")
    path = store.sweep_dir(sweep_id) / "frames" / name
    if not path.is_file():
        raise HTTPException(404, "no such frame")
    return FileResponse(path)


@app.post("/api/sweeps/{sweep_id}/end")
async def end_sweep(sweep_id: str) -> dict:
    s = get_session(sweep_id)
    result = s.end(force=True)
    ui_state(s)
    return result


MAX_ROOM_BYTES = 10_000_000


@app.post("/api/sweeps/{sweep_id}/room")
async def upload_room(sweep_id: str, request: Request) -> dict:
    """Store the RoomPlan CapturedRoom export (JSON) from the same sweep. Room dimensions
    and areas are computed from it in code by the measurement stage."""
    get_session(sweep_id)
    body = await request.body()
    if len(body) > MAX_ROOM_BYTES:
        raise HTTPException(413, "room export too large")
    try:
        room = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(422, "room export must be JSON")
    if not isinstance(room, dict) or not any(k in room for k in ("walls", "floors", "objects")):
        raise HTTPException(422, "not a RoomPlan CapturedRoom export")
    path = store.sweep_dir(sweep_id) / "room_capture.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return {"ok": True, "walls": len(room.get("walls", [])), "objects": len(room.get("objects", [])),
            "path": "room_capture.json"}


@app.websocket("/ws/sweeps/{sweep_id}")
async def live_socket(ws: WebSocket, sweep_id: str) -> None:
    s = sessions.get(sweep_id)
    if s is None or sweep_id in bridges:
        await ws.close(code=1008)
        return
    await ws.accept()
    bridge = bridges[sweep_id] = LiveBridge(ws, s, ui_state)
    try:
        await bridge.run()
    finally:
        bridges.pop(sweep_id, None)
        with __import__("contextlib").suppress(Exception):
            await ws.close()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
