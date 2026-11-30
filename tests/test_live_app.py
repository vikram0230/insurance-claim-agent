import asyncio
import io
import json

import pytest
from fastapi.testclient import TestClient
from google.genai import errors
from PIL import Image, ImageFilter

from claimagent import llm
from claimagent.app import session as session_mod
from claimagent.app.live import LiveBridge
from claimagent.app.prompts import TOOL_SCHEDULING, system_instruction, tool_declarations
from claimagent.app.session import SweepSession
from claimagent.capture.store import FrameRecord
from tests.test_capture import _spines


def rec(sharp: float, issues=(), ref="frames/000001.jpg") -> FrameRecord:
    return FrameRecord(t_s=1, captured_at="x", seq=1, frame_ref=ref, width=10, height=10,
                       sharpness=sharp, glare_fraction=0, brightness=100, issues=list(issues))


# ---- session -----------------------------------------------------------------------------

def test_keyframes_attach_to_current_shelf_and_relative_blur_is_caught():
    s = SweepSession.new("us", "usd")
    s.log_shelf("a1")
    for _ in range(6):
        assert s.on_keyframe(rec(800)) is None
    assert s.on_keyframe(rec(150)) is None  # one blurred frame between sharp ones: no prompt
    note = s.on_keyframe(rec(150))          # a second in a row: above the absolute floor, but an 80% drop
    assert note and note.kind == "blur" and "A1" in note.message
    shelf = s.shelves["A1"]
    assert len(shelf.keyframes) == 8 and shelf.good_keyframes == 6 and shelf.quality_issues == {"blur": 2}


def test_single_bad_frame_does_not_coach_and_run_resets():
    s = SweepSession.new("US", "USD")
    assert s.on_keyframe(rec(10, ["blur"])) is None
    assert s.on_keyframe(rec(500)) is None        # sharp frame resets the run
    assert s.on_keyframe(rec(10, ["blur"])) is None


def test_coaching_has_a_cooldown(monkeypatch):
    s = SweepSession.new("US", "USD")
    clock = [100.0]
    monkeypatch.setattr(session_mod.time, "monotonic", lambda: clock[0])
    s.on_keyframe(rec(10, ["blur"]))
    assert s.on_keyframe(rec(10, ["blur"])) is not None
    clock[0] += 2
    assert s.on_keyframe(rec(10, ["blur"])) is None
    clock[0] += session_mod.COACH_COOLDOWN_S
    assert s.on_keyframe(rec(10, ["blur"])) is not None


def test_questions_are_not_recorded_as_facts():
    s = SweepSession.new("US", "USD")
    assert not s.record_user_fact("art_status", "A2", "Is that an original or a print?")["ok"]
    assert not s.record_user_fact("art_status", "A2", "is it signed")["ok"]
    assert s.record_user_fact("art_status", "A2", "print")["ok"]
    assert [f.fact for f in s.facts] == ["print"]


def test_end_refuses_with_gaps_until_forced_or_covered():
    s = SweepSession.new("US", "USD")
    r = s.end()
    assert not r["ended"] and any("panned" in g for g in r["gaps"]) and s.ended_at is None
    s.log_shelf("A1")
    s.on_keyframe(rec(500))
    s.log_shelf("ROOM")
    for _ in range(session_mod.MIN_ROOM_KEYFRAMES):
        s.on_keyframe(rec(500))
    assert s.status()["room_pan"]["done"]
    assert s.end()["ended"]
    s2 = SweepSession.new("US", "USD")
    forced = s2.end(force=True)
    assert forced["ended"] and forced["gaps_at_end"]


def test_exclusion_and_sightings_and_status_never_claims_totals():
    s = SweepSession.new("US", "USD")
    s.log_shelf("A2", book_estimate=30)
    s.record_user_fact("exclusion", "a2", "not mine, borrowed")
    assert s.shelves["A2"].excluded
    assert s.note_sighting("book", "Sapiens")["ok"]
    assert s.note_sighting("book", "sapiens")["duplicate"]
    assert not s.note_sighting("thing", "x")["ok"]
    st = s.status()
    assert st["provisional_sightings"] == {"books": 1, "items": 0}
    assert "not started" in st["packet_status"]
    assert "price" not in json.dumps(st["shelves"])


def test_recapture_requires_known_shelf_and_end_is_idempotent():
    s = SweepSession.new("US", "USD")
    assert not s.request_recapture("B1", "blur")["ok"]
    s.log_shelf("B1")
    assert s.request_recapture("B1", "glare")["ok"]
    first = s.end(force=True)["duration_s"]
    assert first is not None and s.end()["duration_s"] == first


# ---- prompts and tools -------------------------------------------------------------------

def test_every_tool_has_scheduling_and_prompt_carries_locale():
    names = {f.name for t in tool_declarations() for f in t.function_declarations}
    assert names == set(TOOL_SCHEDULING)
    text = system_instruction("US", "USD")
    assert "US / USD" in text and "Never state totals" in text


def test_bridge_routes_every_tool():
    s = SweepSession.new("US", "USD")
    b = LiveBridge(ws=None, session=s, on_change=lambda x: {})
    assert b.run_tool("log_shelf", {"shelf": "a1"})["current_shelf"] == "A1"
    assert b.run_tool("note_sighting", {"kind": "item", "label": "floor lamp", "category": "lamp"})["ok"]
    assert b.run_tool("record_user_fact", {"kind": "art_status", "subject": "Ganesha picture", "fact": "print"})["ok"]
    assert b.run_tool("get_sweep_status", {})["current_shelf"] == "A1"
    assert not b.run_tool("end_sweep", {"force": True})["ended"]   # the user never said they were done
    s.transcript.append({"t_s": s.t(), "speaker": "user", "text": "Do you see the table?"})
    assert not b.run_tool("end_sweep", {"user_said_done": True, "force": True})["ended"]   # a question isn't "done"
    s.transcript.append({"t_s": s.t(), "speaker": "user", "text": "I'm done"})
    assert not b.run_tool("end_sweep", {"user_said_done": True})["ended"]   # gaps: no sharp frames, no room pan
    assert b.run_tool("end_sweep", {"user_said_done": True, "force": True})["ended"]
    assert any(not t["ok"] for t in s.tool_log) and s.tool_log[-1]["name"] == "end_sweep"
    assert not b.run_tool("nope", {})["ok"]


class _FakeLive:
    def __init__(self):
        self.sent = []

    async def send_client_content(self, turns, turn_complete):
        self.sent.append(turns.parts[0].text)


class _FakeWS:
    def __init__(self):
        self.msgs = []

    async def send_json(self, m):
        self.msgs.append(m)


def test_notices_wait_while_conversation_is_busy(monkeypatch):
    from claimagent.app import live as live_mod
    clock = [1000.0]
    monkeypatch.setattr(live_mod.time, "monotonic", lambda: clock[0])
    b = LiveBridge(ws=_FakeWS(), session=SweepSession.new("US", "USD"), on_change=lambda x: {})
    b.live = _FakeLive()
    b._agent_speaking = True
    asyncio.run(b.notify("slow down"))
    assert b.live.sent == []                                  # held while the agent talks
    b._agent_speaking = False
    asyncio.run(b._flush_deferred())
    assert b.live.sent == ["APP NOTICE: slow down"]           # delivered when idle
    b._last_user_speech = clock[0]
    asyncio.run(b.notify("glare"))
    clock[0] += live_mod.NOTICE_MAX_AGE_S + 1
    asyncio.run(b._flush_deferred())
    assert b.live.sent == ["APP NOTICE: slow down"]           # stale notice dropped
    asyncio.run(b.notify("finished", urgent=True))
    assert b.live.sent[-1] == "APP NOTICE: finished"


# ---- key / model fallback ----------------------------------------------------------------

def _err(code, message="x"):
    return (errors.ClientError if code < 500 else errors.ServerError)(code, {"error": {"code": code, "message": message}})


def test_fallback_prefers_best_model_on_every_key_and_tracks_quota_per_model():
    llm.reset_exhausted()
    calls = []
    daily = "Quota exceeded for metric GenerateRequestsPerDayPerProjectPerModel"

    async def call(client, model):
        key = next(k for k, c in llm._clients.items() if c is client)
        calls.append((key, model))
        if model == "m1" and key in ("k1", "k2"):
            raise _err(429, daily)          # m1's daily quota spent on k1 and k2
        return f"{key}:{model}"

    res = asyncio.run(llm.with_fallback(["m1", "m2"], call, keys=["k1", "k2", "k3"]))
    assert res.value == "k3:m1" and res.key == "GOOGLE_API_KEY3"      # best model on the third key
    assert calls == [("k1", "m1"), ("k2", "m1"), ("k3", "m1")]
    # k1 is still usable for m2: only (k1, m1) is spent, not the whole key
    calls.clear()
    res2 = asyncio.run(llm.with_fallback(["m2"], call, keys=["k1", "k2", "k3"]))
    assert res2.value == "k1:m2" and calls == [("k1", "m2")]
    # a later m1 call skips the spent pairs without calling them
    calls.clear()
    res3 = asyncio.run(llm.with_fallback(["m1"], call, keys=["k1", "k2", "k3"]))
    assert calls == [("k3", "m1")] and [a.outcome.split(":")[0] for a in res3.attempts][:2] == ["skipped", "skipped"]
    llm.reset_exhausted()


def test_overloaded_model_falls_back_to_next_model():
    llm.reset_exhausted()

    async def call(client, model):
        if model == "m1":
            raise _err(503)
        return model

    assert asyncio.run(llm.with_fallback(["m1", "m2"], call, keys=["k1"])).value == "m2"


def test_fallback_raises_on_bad_request():
    llm.reset_exhausted()

    async def call(client, model):
        raise _err(400)

    with pytest.raises(errors.ClientError):
        asyncio.run(llm.with_fallback(["m1"], call, keys=["k1"]))


# ---- HTTP API ----------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    from claimagent.app import server
    monkeypatch.setattr(server, "store", server.KeyframeStore(tmp_path))
    monkeypatch.setattr(server, "settings", server.Settings(sweeps_dir=tmp_path))
    server.sessions.clear()
    return TestClient(server.app)


def _jpeg(img):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def test_sweep_keyframe_frame_ref_and_end(client, tmp_path):
    sid = client.post("/api/sweeps", json={"device": "test"}).json()["sweep_id"]
    meta = json.dumps({"t_s": 0.5, "captured_at": "2026-11-28T00:00:00Z"})
    r = client.post(f"/api/sweeps/{sid}/keyframes", files={"image": ("k.jpg", _jpeg(_spines()), "image/jpeg")}, data={"meta": meta})
    assert r.status_code == 200, r.text
    ref = r.json()["frame_ref"]
    assert client.get(f"/api/sweeps/{sid}/{ref.replace('frames/', 'frames/')}").status_code == 200
    blurred = _jpeg(_spines().filter(ImageFilter.GaussianBlur(10)))
    r2 = client.post(f"/api/sweeps/{sid}/keyframes", files={"image": ("k.jpg", blurred, "image/jpeg")}, data={"meta": meta})
    assert "blur" in r2.json()["issues"] and r2.json()["coaching"] is None   # one bad frame: no prompt
    r3 = client.post(f"/api/sweeps/{sid}/keyframes", files={"image": ("k.jpg", blurred, "image/jpeg")}, data={"meta": meta})
    assert r3.json()["coaching"]                                              # two in a row: prompt
    assert client.post(f"/api/sweeps/{sid}/end").json()["ended"]
    assert client.post(f"/api/sweeps/{sid}/keyframes", files={"image": ("k.jpg", blurred, "image/jpeg")}, data={"meta": meta}).status_code == 409
    saved = json.loads((tmp_path / sid / "sweep.json").read_text())
    assert saved["keyframe_count"] == 3 and saved["ended_at"]


def test_room_export_is_stored(client, tmp_path):
    sid = client.post("/api/sweeps", json={}).json()["sweep_id"]
    room = {"walls": [{"dimensions": [3.05, 2.74, 0]}] * 4, "floors": [], "objects": [{"category": {"storage": {}}}]}
    r = client.post(f"/api/sweeps/{sid}/room", content=json.dumps(room), headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and r.json()["walls"] == 4
    assert (tmp_path / sid / "room_capture.json").exists()
    assert client.post(f"/api/sweeps/{sid}/room", content=b"{}").status_code == 422
    assert client.post(f"/api/sweeps/{sid}/room", content=b"not json").status_code == 422


def test_ios_frame_meta_fields_round_trip(client):
    sid = client.post("/api/sweeps", json={}).json()["sweep_id"]
    meta = {"t_s": 1.0, "captured_at": "x", "display_rotation_cw": 90, "faces_redacted": 1,
            "intrinsics": {"fx": 1450.1, "fy": 1450.1, "cx": 959.5, "cy": 719.5},
            "camera_to_world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}
    r = client.post(f"/api/sweeps/{sid}/keyframes", files={"image": ("k.jpg", _jpeg(_spines()), "image/jpeg")},
                    data={"meta": json.dumps(meta)})
    assert r.status_code == 200, r.text
    from claimagent.app import server
    rec = server.store.records(sid)[0]
    assert rec.display_rotation_cw == 90 and rec.faces_redacted == 1 and rec.intrinsics.fx == 1450.1


def test_bad_inputs_are_rejected(client):
    sid = client.post("/api/sweeps", json={}).json()["sweep_id"]
    r = client.post(f"/api/sweeps/{sid}/keyframes", files={"image": ("k.jpg", b"not a jpeg", "image/jpeg")},
                    data={"meta": json.dumps({"t_s": 0, "captured_at": "x"})})
    assert r.status_code == 422
    assert client.get(f"/api/sweeps/{sid}/frames/..%2F..%2Fetc").status_code in (400, 404)
    assert client.get("/api/sweeps/nope").status_code == 404


def test_far_from_shelf_coaches_step_closer_but_not_in_room_pan():
    s = SweepSession.new("US", "USD")
    s.log_shelf("A1")
    far = rec(500).model_copy(update={"center_depth_m": 0.95})
    assert s.on_keyframe(far) is None
    note = s.on_keyframe(far)
    assert note and note.kind == "far" and s.shelves["A1"].good_keyframes == 0
    s.log_shelf("ROOM")
    assert s.on_keyframe(rec(500).model_copy(update={"center_depth_m": 2.0})) is None
    assert s.shelves["ROOM"].good_keyframes == 1


def test_thoughts_are_stripped_and_language_is_pinned():
    from claimagent.app.live import strip_thoughts
    from claimagent.app.prompts import live_config
    leaked = "Is that right? We'll start at the left.嬌thought\nThe user needs to confirm.*Awaiting user response...*"
    assert strip_thoughts(leaked) == "Is that right? We'll start at the left."
    assert strip_thoughts("I thought so too.") == "I thought so too."
    cfg = live_config("US", "USD", "Kore")
    assert cfg.speech_config.language_code == "en-US"
    assert cfg.input_audio_transcription.language_codes == ["en-US"]


def test_store_records_center_depth(tmp_path):
    import numpy as np
    from claimagent.capture.store import DepthLayout, FrameMeta, KeyframeStore
    store = KeyframeStore(tmp_path)
    meta = FrameMeta(t_s=0, captured_at="x", depth=DepthLayout(width=8, height=8))
    z = np.full((8, 8), 0.6, dtype="<f4")
    z[0, :] = 3.0  # edges don't count
    rec_ = store.save("s", _jpeg(_spines(64, 64)), meta, z.tobytes())
    assert rec_.center_depth_m == 0.6


def test_said_done_phrases():
    from claimagent.app.live import said_done
    for yes in ["I'm done", "that's all", "Yes, I'm finished.", "that's it", "we're good, end the sweep"]:
        assert said_done(yes), yes
    for no in ["Do you set the table?", "You got the whole picture?", "Okay.", "", "are you done?"]:
        assert not said_done(no), no


def test_every_tool_call_is_persisted():
    saved = []
    s = SweepSession.new("US", "USD")
    b = LiveBridge(ws=None, session=s, on_change=lambda x: saved.append(len(x.sightings)))
    b.run_tool("note_sighting", {"kind": "item", "label": "desk", "category": "furniture"})
    b.run_tool("note_sighting", {"kind": "item", "label": "lamp", "category": "lamp"})
    assert saved == [1, 2]


def test_per_minute_rate_limit_waits_and_retries(monkeypatch):
    llm.reset_exhausted()
    slept, calls = [], []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(llm.asyncio, "sleep", fake_sleep)

    async def call(client, model):
        calls.append(model)
        if len(calls) == 1:
            raise _err(429, "Quota exceeded for metric GenerateRequestsPerMinutePerProjectPerModel")
        return "ok"

    res = asyncio.run(llm.with_fallback(["m1"], call, keys=["k1"]))
    assert res.value == "ok" and slept == [llm.RATE_LIMIT_RETRY_S] and calls == ["m1", "m1"]
    assert not llm.is_exhausted("k1", "m1")


def test_sweep_end_starts_pipeline_once_and_reads_back_code_summary(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from claimagent.app import server
    import claimagent.pipeline as pl
    monkeypatch.setattr(server, "store", server.KeyframeStore(tmp_path))
    monkeypatch.setattr(server, "settings", server.Settings(sweeps_dir=tmp_path))
    server.sessions.clear(); server.pipelines.clear(); server.bridges.clear()
    calls = []

    async def fake_run_all(sweep_id, reuse=False):
        calls.append(sweep_id)
        return {"packet": SimpleNamespace(sweep=SimpleNamespace(packet_ready_s=42.0))}

    monkeypatch.setattr(pl, "run_all", fake_run_all)
    monkeypatch.setattr(pl, "summary_for_voice", lambda p: "8 books found, 7 identified")

    class FakeBridge:
        def __init__(self):
            self.sent, self.notes = [], []

        async def push_state(self):
            pass

        async def send(self, m):
            self.sent.append(m)

        async def notify(self, text, urgent=False):
            self.notes.append((text, urgent))

    async def scenario():
        s = SweepSession.new("US", "USD", device="test browser")
        server.sessions[s.id] = s
        bridge = server.bridges[s.id] = FakeBridge()
        s.end(force=True)
        server.ui_state(s)
        server.ui_state(s)                         # a second state push must not start it again
        await server.pipelines[s.id]
        return s, bridge

    s, bridge = asyncio.run(scenario())
    assert calls == [s.id] and s.packet_state == "ready"
    assert "ready: 8 books found" in s.status()["packet_status"]
    assert any(m["type"] == "packet_ready" and m["report_url"].endswith("/report.html") for m in bridge.sent)
    assert bridge.notes and "8 books found, 7 identified" in bridge.notes[-1][0] and bridge.notes[-1][1]


def test_second_leak_form_is_stripped_and_capture_stops_after_end():
    from claimagent.app.live import strip_thoughts
    leaked = ("Hello! To start, are your settings set to US and USD?---\n*The assistant speaks in a friendly tone.*\n\n"
              "Hello! To start, are your settings set to US and")
    assert strip_thoughts(leaked) == "Hello! To start, are your settings set to US and USD?"
    s = SweepSession.new("US", "USD")
    s.log_shelf("A1")
    s.end(force=True)
    assert not s.request_recapture("A1", "blur")["ok"]
    assert not s.log_shelf("A2")["ok"]


def test_key_order_setting(monkeypatch):
    from claimagent import config
    monkeypatch.setenv("GOOGLE_API_KEY", "aaa"); monkeypatch.setenv("GOOGLE_API_KEY2", "bbb"); monkeypatch.setenv("GOOGLE_API_KEY3", "ccc")
    monkeypatch.setenv("GOOGLE_API_KEY_ORDER", "3,1")
    keys = config.google_api_keys()
    assert keys[:3] == ["ccc", "aaa", "bbb"]
    assert config.key_label("ccc") == "GOOGLE_API_KEY3"


def test_done_said_recently_counts_even_if_a_question_followed():
    s = SweepSession.new("US", "USD")
    b = LiveBridge(ws=None, session=s, on_change=lambda x: {})
    s.transcript += [{"t_s": s.t(), "speaker": "user", "text": "Okay, I'm done."},
                     {"t_s": s.t(), "speaker": "user", "text": "Do you see everything now?"}]
    assert b.run_tool("end_sweep", {"user_said_done": True, "force": True})["ended"]


def test_server_error_and_timeout_fall_through_to_next_model():
    import httpx
    llm.reset_exhausted()
    seen = []

    async def call(client, model):
        seen.append(model)
        if model == "m1":
            raise _err(500)
        if model == "m2":
            raise httpx.ReadTimeout("hung")
        return model

    res = asyncio.run(llm.with_fallback(["m1", "m2", "m3"], call, keys=["k1"]))
    assert res.value == "m3" and seen == ["m1", "m2", "m3"]
    assert [a.outcome.split(" ")[0] for a in res.attempts] == ["model_unavailable", "model_unavailable", "ok"]


def test_missing_model_is_skipped_on_every_key_and_later_calls():
    llm.reset_exhausted()
    seen = []

    async def call(client, model):
        key = next(k for k, c in llm._clients.items() if c is client)
        seen.append((key, model))
        if model == "gone":
            raise _err(404, "models/gone is not found for API version v1beta")
        return model

    assert asyncio.run(llm.with_fallback(["gone", "m2"], call, keys=["k1", "k2"])).value == "m2"
    assert seen == [("k1", "gone"), ("k1", "m2")]          # not retried on k2
    seen.clear()
    asyncio.run(llm.with_fallback(["gone", "m2"], call, keys=["k1", "k2"]))
    assert seen == [("k1", "m2")]                            # not called again at all
    llm.reset_exhausted()


def test_overloaded_model_goes_to_next_model_not_next_key_and_cools_down():
    llm.reset_exhausted()
    seen = []

    async def call(client, model):
        key = next(k for k, c in llm._clients.items() if c is client)
        seen.append((key, model))
        if model == "busy":
            raise _err(503)
        return model

    keys = ["k1", "k2", "k3"]
    assert asyncio.run(llm.with_fallback(["busy", "m2"], call, keys=keys)).value == "m2"
    assert seen == [("k1", "busy"), ("k1", "m2")]           # not retried on k2, k3
    seen.clear()
    asyncio.run(llm.with_fallback(["busy", "m2"], call, keys=keys))
    assert seen == [("k1", "m2")]                             # skipped while cooling down
    seen.clear()
    with pytest.raises(llm.NoModelAvailable):                 # all cooling: still tried, not skipped
        asyncio.run(llm.with_fallback(["busy"], call, keys=keys))
    assert seen == [("k1", "busy")]
    llm.reset_exhausted()


def test_after_end_agent_stops_listening_and_finish_does_not_repeat_the_end_notice():
    import base64, json as _json

    class Live(_FakeLive):
        def __init__(self):
            super().__init__()
            self.media = []

        async def send_realtime_input(self, **kw):
            self.media.append(next(iter(kw)))

    class WS(_FakeWS):
        def __init__(self, incoming):
            super().__init__()
            self.incoming = list(incoming)

        async def receive_text(self):
            if not self.incoming:
                raise EOFError
            return self.incoming.pop(0)

    pcm = base64.b64encode(b"\x00\x01" * 160).decode()
    jpg = base64.b64encode(b"\xff\xd8\xff" + b"0" * 10).decode()
    msgs = [_json.dumps({"type": "audio", "data": pcm}), _json.dumps({"type": "frame", "data": jpg})]
    s = SweepSession.new("US", "USD")
    b = LiveBridge(ws=WS(msgs + [_json.dumps({"type": "end"})] + msgs + [_json.dumps({"type": "end"})]),
                   session=s, on_change=lambda x: {})
    b.live = Live()
    with pytest.raises(EOFError):
        asyncio.run(b._client_to_gemini())
    assert b.live.media == ["audio", "video"]                     # only before the end
    assert s.media_stats["audio_after_end"] == 1 and s.media_stats["frames_after_end"] == 1
    assert sum("sweep has ended" in t for t in b.live.sent) == 1  # second Finish: no repeat notice
