"""Bridge between one phone/browser WebSocket and one Gemini Live session.

Client -> server messages (JSON):
    {"type": "audio", "data": <base64 PCM16 mono 16 kHz>}
    {"type": "frame", "data": <base64 JPEG>}      low-res live view for the voice model (~1 fps)
    {"type": "text",  "text": "..."}              typed turn (testing)
    {"type": "end"}                               user pressed "finish sweep"

Server -> client messages (JSON):
    ready, audio (base64 PCM16 24 kHz), transcript, interrupted, tool, state, notice, error

Full-resolution keyframes (with LiDAR depth) do NOT go through this socket. They are
uploaded over HTTP to /api/sweeps/{id}/keyframes, saved, quality-checked in code, and any
coaching note is pushed into the live session via ``LiveBridge.notify``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
import time
from typing import Any, Optional

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from google.genai import errors, types

from claimagent.config import google_api_keys, settings
from claimagent.llm import _classify, _key_label, client_for, is_cooling, is_exhausted, is_missing, mark_cooling, mark_exhausted, mark_missing

from .prompts import TOOL_SCHEDULING, live_config
from .session import SweepSession

log = logging.getLogger(__name__)

SPEECH_RMS = 500.0        # PCM16 RMS above which a chunk is treated as speech, not room noise

# Phone sweep 20261129-000203: the live model's output transcription contained its own
# reasoning ("…thought\nThe user needs to confirm…*Awaiting user response...*").
_THOUGHT = re.compile(r"\S?(?<![A-Za-z])thought\s*\n.*", re.DOTALL | re.IGNORECASE)


_DONE = re.compile(r"\b(done|finished|that'?s (all|it|everything)|all set|nothing else|we'?re good|end (the )?sweep|i'?m good|wrap (it )?up)\b",
                   re.IGNORECASE)


def said_done(text: str) -> bool:
    """True if the user's own words say they are finished. A question never counts."""
    t = text.strip()
    return bool(t) and not t.endswith("?") and bool(_DONE.search(t))


# Final phone sweep 20261129-035600: a second leak form, a markdown separator followed by a
# stage direction ("---\n*The assistant speaks in a friendly tone.*\n<greeting repeated>").
_SEPARATOR_LEAK = re.compile(r"\s*\n?\s*-{3,}\s*\n.*", re.DOTALL)
_STAGE_DIRECTION = re.compile(r"\*[^*\n]{3,120}\*")


def strip_thoughts(text: str) -> str:
    text = _THOUGHT.sub("", text)
    text = _SEPARATOR_LEAK.sub("", text)
    return _STAGE_DIRECTION.sub("", text).strip()


END_CONFIRM_WINDOW_S = 30.0  # the user must have spoken this recently for the agent to end the sweep
USER_QUIET_S = 2.5      # wait this long after the user's last words before a notice
NOTICE_MAX_AGE_S = 8.0    # a notice older than this describes frames that are gone; drop it
MAX_AUDIO_BYTES = 64_000
MAX_FRAME_BYTES = 400_000
SESSION_LIMIT_S = 15 * 60


class LiveUnavailable(RuntimeError):
    pass


async def open_live(stack: contextlib.AsyncExitStack, config: types.LiveConnectConfig):
    """Connect to the first (key, model) that accepts a Live session. Returns (session, key_label, model, attempts)."""
    attempts = []
    honour_cooldown = any(not is_missing(m) and not is_cooling(m) for m in settings.live_models)
    for model in settings.live_models:                 # best model first, on every key
        for ki, key in enumerate(google_api_keys()):
            if is_missing(model) or (honour_cooldown and is_cooling(model)):
                break                                   # model-wide problem: other keys won't help
            if is_exhausted(key, model):
                continue
            try:
                live = await stack.enter_async_context(client_for(key).aio.live.connect(model=model, config=config))
                attempts.append(f"{_key_label(ki, key)}/{model}: ok")
                return live, _key_label(ki, key), model, attempts
            except errors.APIError as exc:
                attempts.append(f"{_key_label(ki, key)}/{model}: {getattr(exc, 'code', '?')}")
                if getattr(exc, "code", None) == 429:
                    mark_exhausted(key, model)          # this model on this key only
                elif _classify(exc) == "model_missing":
                    mark_missing(model)                 # does not exist: skip it on every key
                elif _classify(exc) == "model_unavailable":
                    mark_cooling(model)                 # overloaded: next model, not next key
            except Exception as exc:  # websocket handshake errors carry no APIError code
                attempts.append(f"{_key_label(ki, key)}/{model}: {type(exc).__name__}: {str(exc)[:120]}")
    raise LiveUnavailable("; ".join(attempts) or "no GOOGLE_API_KEY configured")


class LiveBridge:
    def __init__(self, ws: WebSocket, session: SweepSession, on_change):
        self.ws = ws
        self.session = session
        self.on_change = on_change  # persists the session and returns UI state
        self.live = None
        self._send_lock = asyncio.Lock()
        self._pending = {"user": "", "agent": ""}
        self.model = ""
        # Notice gating: in sweep 20261128-222015 coaching notices were injected mid-turn
        # and the user's questions went unanswered. Notices now wait until the agent has
        # finished speaking and the user has been quiet for a moment; stale ones are dropped.
        self._agent_speaking = False
        self._last_user_speech = 0.0
        self._deferred: Optional[tuple[str, float]] = None
        self._last_audio_log = 0.0

    # ---- outbound to client -----------------------------------------------------------
    async def send(self, payload: dict) -> None:
        async with self._send_lock:
            with contextlib.suppress(Exception):
                await self.ws.send_json(payload)

    async def push_state(self) -> None:
        await self.send({"type": "state", "state": self.on_change(self.session)})

    # ---- inbound from the app (keyframe coaching) -------------------------------------
    def _conversation_busy(self) -> bool:
        return self._agent_speaking or time.monotonic() - self._last_user_speech < USER_QUIET_S

    async def notify(self, text: str, urgent: bool = False) -> None:
        """Queue an APP NOTICE for the agent. Delivered when the conversation is idle;
        only the latest notice is kept, and it is dropped if it goes stale."""
        await self.send({"type": "notice", "text": text})
        if urgent or not self._conversation_busy():
            await self._deliver(text)
        else:
            self._deferred = (text, time.monotonic())

    async def _deliver(self, text: str) -> None:
        if self.live is None:
            return
        with contextlib.suppress(Exception):
            await self.live.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=f"APP NOTICE: {text}")]),
                turn_complete=True)

    async def _flush_deferred(self) -> None:
        if self._deferred and not self._conversation_busy():
            text, queued = self._deferred
            self._deferred = None
            if time.monotonic() - queued <= NOTICE_MAX_AGE_S:
                await self._deliver(text)

    # ---- tools --------------------------------------------------------------------------
    def run_tool(self, name: str, args: dict[str, Any]) -> dict:
        """Run one tool call and record it in the sweep's tool log."""
        try:
            result = self._dispatch(name, args)
        except Exception as exc:  # a tool bug must not kill the call
            log.exception("tool %s failed", name)
            result = {"ok": False, "error": f"{name} failed: {type(exc).__name__}"}
        ok = result.get("ok", True) is not False
        self.session.tool_log.append({"t_s": self.session.t(), "name": name, "args": args, "ok": ok,
                                      **({"error": result.get("error") or result.get("gaps")} if not ok else {})})
        log.info("sweep %s tool %s(%s) -> %s", self.session.id, name, args, "ok" if ok else result)
        # Phone sweep 20261129-002307: five room items noted in one batch after end_sweep were
        # kept in memory but never written, because the file was only saved after the reply
        # to Gemini, which failed as the session closed. Save after every call instead.
        with contextlib.suppress(Exception):
            self.on_change(self.session)
        return result

    def _dispatch(self, name: str, args: dict[str, Any]) -> dict:
        s = self.session
        if name == "log_shelf":
            return s.log_shelf(str(args.get("shelf", "")), str(args.get("description", "")), args.get("book_estimate"))
        if name == "request_recapture":
            return s.request_recapture(str(args.get("shelf", "")), str(args.get("reason", "")))
        if name == "record_user_fact":
            return s.record_user_fact(str(args.get("kind", "other")), str(args.get("subject", "")), str(args.get("fact", "")))
        if name == "note_sighting":
            return s.note_sighting(str(args.get("kind", "")), str(args.get("label", "")), str(args.get("category", "")))
        if name == "get_sweep_status":
            return s.status()
        if name == "end_sweep":
            # Phone sweep 20261129-001211: the agent ended the sweep on its own while the
            # user was still capturing ("sweep is not finished yet"). Ending now needs the
            # user to have said so, and to have spoken recently.
            # Sweep 20261129-002307: the agent passed user_said_done=true after the user asked
            # "Do you see the table?". The user's latest words must actually say they are done.
            if (not args.get("user_said_done") or not self._user_spoke_within(END_CONFIRM_WINDOW_S)
                    or not self._user_said_done_recently(END_CONFIRM_WINDOW_S)):
                return {"ok": False, "ended": False,
                        "error": "Do not end the sweep yourself. Ask the user whether they are done and wait for "
                                 "their answer; call end_sweep(user_said_done=true) only after they say yes."}
            return s.end(force=bool(args.get("force", False)))
        return {"ok": False, "error": f"unknown tool {name}"}

    def _user_said_done_recently(self, seconds: float) -> bool:
        """Did the user say they are done in any turn within ``seconds``? Checking only the
        latest turn refused "Okay, I'm done." because the user then asked "Do you see
        everything now?" (sweep 20261129-043215), and the agent nagged four more times."""
        if said_done(self._pending["user"]):
            return True
        now = self.session.t()
        return any(t["speaker"] == "user" and now - t["t_s"] <= seconds and said_done(t["text"])
                   for t in self.session.transcript[-10:])

    def _last_user_text(self) -> str:
        if self._pending["user"].strip():
            return self._pending["user"]
        return next((t["text"] for t in reversed(self.session.transcript) if t["speaker"] == "user"), "")

    def _user_spoke_within(self, seconds: float) -> bool:
        if self._pending["user"].strip():
            return True
        now = self.session.t()
        return any(t["speaker"] == "user" and now - t["t_s"] <= seconds for t in self.session.transcript[-6:])

    async def _handle_tool_calls(self, calls) -> None:
        responses = []
        for fc in calls:
            name, args = str(fc.name or ""), dict(fc.args or {})
            started = time.monotonic()
            result = self.run_tool(name, args)
            await self.send({"type": "tool", "name": name, "args": args, "result": result,
                             "ms": int((time.monotonic() - started) * 1000)})
            responses.append(types.FunctionResponse(id=fc.id, name=name, response=result,
                                                    scheduling=TOOL_SCHEDULING.get(name)))
        await self.live.send_tool_response(function_responses=responses)
        await self.push_state()
        if any(fc.name == "end_sweep" for fc in calls) and self.session.ended_at:
            await self.send({"type": "sweep_ended", "duration_s": self.session.duration_s})

    # ---- media diagnostics ----------------------------------------------------------------
    def _count_audio(self, pcm: bytes) -> None:
        """Count mic audio and its loudness, so 'the agent can't hear me' can be told apart:
        nothing arriving, silence arriving (mic blocked), or speech arriving but not heard.
        Phone sweep 20261129-000203 had no user transcript at all."""
        st = self.session.media_stats
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
        st["audio_chunks"] = st.get("audio_chunks", 0) + 1
        st["audio_seconds"] = round(st.get("audio_seconds", 0.0) + samples.size / 16000, 2)
        st["audio_max_rms"] = round(max(st.get("audio_max_rms", 0.0), rms), 1)
        if rms >= SPEECH_RMS:
            st["audio_loud_chunks"] = st.get("audio_loud_chunks", 0) + 1
        now = time.monotonic()
        if now - self._last_audio_log >= 10:
            self._last_audio_log = now
            log.info("sweep %s mic: %s", self.session.id, st)

    # ---- transcripts --------------------------------------------------------------------
    def _finalize(self, who: str) -> Optional[dict]:
        text = self._pending[who].strip()
        if who == "agent":
            text = strip_thoughts(text)
        self._pending[who] = ""
        if not text:
            return None
        turn = {"t_s": self.session.t(), "speaker": who, "text": text}
        self.session.transcript.append(turn)
        return turn

    # ---- loops --------------------------------------------------------------------------
    async def _client_to_gemini(self) -> None:
        while True:
            msg = json.loads(await self.ws.receive_text())
            kind = msg.get("type")
            if kind in ("audio", "frame") and self.session.ended_at:
                # Sweep 20261129-043215: after the end the mic stayed open, and the agent answered
                # "Okay" and background noise ("hesari") minutes later. Once the sweep has ended
                # the agent only speaks the closing line and the read-back, so it stops listening.
                key = "audio_after_end" if kind == "audio" else "frames_after_end"
                self.session.media_stats[key] = self.session.media_stats.get(key, 0) + 1
                continue
            if kind == "audio":
                data = base64.b64decode(msg.get("data", ""))
                if 0 < len(data) <= MAX_AUDIO_BYTES and len(data) % 2 == 0:
                    self._count_audio(data)
                    await self.live.send_realtime_input(audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000"))
                else:
                    self.session.media_stats["audio_rejected"] = self.session.media_stats.get("audio_rejected", 0) + 1
            elif kind == "frame":
                data = base64.b64decode(msg.get("data", ""))
                if 0 < len(data) <= MAX_FRAME_BYTES and data.startswith(b"\xff\xd8\xff"):
                    await self.live.send_realtime_input(video=types.Blob(data=data, mime_type="image/jpeg"))
            elif kind == "text":
                text = str(msg.get("text", ""))[:2000]
                if text.strip():
                    self.session.transcript.append({"t_s": self.session.t(), "speaker": "user", "text": text})
                    await self.live.send_client_content(
                        turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
            elif kind == "end":
                if self.session.ended_at:
                    # Already ended by voice (end_sweep); the agent has said its closing line.
                    # A second notice made it repeat "the packet is being built" (sweep 043215).
                    await self.push_state()
                    await self.send({"type": "sweep_ended", "duration_s": self.session.duration_s})
                    continue
                result = self.session.end(force=True)
                await self.push_state()
                await self.send({"type": "sweep_ended", "duration_s": self.session.duration_s})
                gaps = result.get("gaps_at_end") or []
                await self.notify("The user pressed Finish, so the sweep has ended. Do not ask for any more capture. "
                                  "Say in one sentence that the "
                                  "packet is now being built from the saved frames."
                                  + (f" Mention briefly that these were not captured: {'; '.join(gaps)}." if gaps else ""),
                                  urgent=True)

    async def _gemini_to_client(self) -> None:
        while True:
            async for resp in self.live.receive():
                if resp.tool_call and resp.tool_call.function_calls:
                    await self._handle_tool_calls(resp.tool_call.function_calls)
                content = resp.server_content
                if not content:
                    continue
                if content.interrupted:
                    self._agent_speaking = False
                    await self.send({"type": "interrupted"})
                    turn = self._finalize("agent")
                    if turn:
                        await self.send({"type": "transcript", **turn, "final": True})
                for who, chunk in (("user", content.input_transcription), ("agent", content.output_transcription)):
                    if chunk and chunk.text:
                        if who == "user":
                            self._last_user_speech = time.monotonic()
                        if who == "agent" and self._pending["user"]:
                            turn = self._finalize("user")
                            if turn:
                                await self.send({"type": "transcript", **turn, "final": True})
                        self._pending[who] += chunk.text
                        await self.send({"type": "transcript", "speaker": who, "text": self._pending[who], "final": False})
                if content.model_turn and not content.interrupted:
                    for part in content.model_turn.parts or []:
                        blob = part.inline_data
                        if blob and isinstance(blob.data, bytes) and (blob.mime_type or "").startswith("audio/pcm"):
                            self._agent_speaking = True
                            await self.send({"type": "audio", "data": base64.b64encode(blob.data).decode(),
                                             "mime_type": blob.mime_type})
                if content.turn_complete:
                    self._agent_speaking = False
                    for who in ("user", "agent"):
                        turn = self._finalize(who)
                        if turn:
                            await self.send({"type": "transcript", **turn, "final": True})
                    await self.push_state()
                    await self._flush_deferred()

    async def run(self) -> None:
        cfg = live_config(self.session.country, self.session.currency, settings.voice)
        async with contextlib.AsyncExitStack() as stack:
            try:
                self.live, key_label, self.model, attempts = await open_live(stack, cfg)
            except LiveUnavailable as exc:
                await self.send({"type": "error", "message": f"Could not open a live session: {exc}"})
                return
            self.session.live_model = self.model
            await self.send({"type": "ready", "model": self.model, "key": key_label, "attempts": attempts})
            await self.push_state()
            await self.live.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(
                    text="APP NOTICE: The user has opened the app with the camera on. Start the opening now.")]),
                turn_complete=True)
            tasks = [asyncio.create_task(self._client_to_gemini()), asyncio.create_task(self._gemini_to_client())]
            try:
                done, _ = await asyncio.wait(tasks, timeout=SESSION_LIMIT_S, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    exc = t.exception()
                    if exc and not isinstance(exc, WebSocketDisconnect):
                        log.error("live loop ended: %r", exc)
                        await self.send({"type": "error", "message": f"Live connection ended: {type(exc).__name__}"})
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                for who in ("user", "agent"):
                    self._finalize(who)
                self.live = None
                self.on_change(self.session)
