"""Smoke test for the Gemini Live bridge: connect with key/model fallback, hear the
opening, send one typed turn, and check that the agent calls log_shelf.

    uv run python scripts/live_smoke.py

Uses one Live session. Prints the transcript, tool calls, and timings.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

from google.genai import types

from claimagent.app.live import open_live
from claimagent.app.prompts import TOOL_SCHEDULING, live_config
from claimagent.app.session import SweepSession
from claimagent.config import settings


async def main() -> None:
    s = SweepSession.new(settings.country, settings.currency, "smoke-test")
    t0 = time.monotonic()
    async with contextlib.AsyncExitStack() as stack:
        live, key, model, attempts = await open_live(stack, live_config(s.country, s.currency, settings.voice))
        print(f"connected in {time.monotonic() - t0:.1f}s  key={key} model={model}\n  attempts: {attempts}")
        turns = [
            "APP NOTICE: The user has opened the app with the camera on. Start the opening now.",
            "Yes, US dollars is right. I'm pointing the camera at the top shelf of my only bookcase now.",
        ]
        tools_seen: list[str] = []
        for text in turns:
            t1 = time.monotonic()
            await live.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
            print(f"\n> {text}")
            said, audio_bytes, first_audio = "", 0, None
            async for resp in live.receive():
                if resp.tool_call and resp.tool_call.function_calls:
                    out = []
                    for fc in resp.tool_call.function_calls:
                        args = dict(fc.args or {})
                        result = {"log_shelf": lambda: s.log_shelf(str(args.get("shelf", "")), str(args.get("description", ""))),
                                  "get_sweep_status": s.status}.get(fc.name, lambda: {"ok": True})()
                        tools_seen.append(fc.name)
                        print(f"  [tool] {fc.name}({args}) -> {result}")
                        out.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result,
                                                          scheduling=TOOL_SCHEDULING.get(fc.name)))
                    await live.send_tool_response(function_responses=out)
                c = resp.server_content
                if not c:
                    continue
                if c.output_transcription and c.output_transcription.text:
                    said += c.output_transcription.text
                if c.model_turn:
                    for p in c.model_turn.parts or []:
                        if p.inline_data and p.inline_data.data:
                            audio_bytes += len(p.inline_data.data)
                            first_audio = first_audio or time.monotonic() - t1
                if c.turn_complete:
                    break
            print(f"  agent: {said.strip()}")
            print(f"  audio: {audio_bytes / 48000:.1f}s of speech, first audio after "
                  f"{first_audio:.1f}s" if first_audio else "  audio: none")
        print(f"\ntools called: {tools_seen}  shelves logged: {sorted(s.shelves)}")


if __name__ == "__main__":
    asyncio.run(main())
