"""Offline test of the end-to-end pipeline wiring: every stage is faked, no model or API is called.

The stages are tested on their own elsewhere; this catches breaks in how ``run_all`` joins
them (``stages["total_s"]`` was dropped once and every run crashed before writing the packet).
"""

import asyncio
import json
from types import SimpleNamespace

from claimagent import pipeline as pl
from claimagent.config import Settings
from claimagent.packet.schema import ClaimPacket


def test_run_all_writes_packet_and_timings_without_calling_models(tmp_path, monkeypatch):
    sid = "s1"
    sd = tmp_path / sid
    sd.mkdir()
    (sd / "sweep.json").write_text(json.dumps({"id": sid, "ended_at": "2026-11-29T00:00:00+00:00"}))
    monkeypatch.setattr(pl, "settings", Settings(sweeps_dir=tmp_path))

    async def perceive(store, sweep_id, sem):
        return {"frames": ["frames/000001.jpg"], "batch_size": 1, "failures": [],
                "requests": [{"model": "m", "input_tokens": 10, "output_tokens": 5}]}

    async def identify_run(sweep_id, reuse, sem, vision=True):
        return {"timings_s": {}, "books": 0, "identified": 0, "vision_calls": []}

    async def items(store, sweep_id, sem, from_cache_only):
        return {"items": 0, "vision_calls": [], "failures": []}

    monkeypatch.setattr(pl, "run_perceive", perceive)
    monkeypatch.setattr(pl, "identify", SimpleNamespace(run=identify_run))
    monkeypatch.setattr(pl, "run_items", items)
    monkeypatch.setattr(pl, "run_measure", lambda sweep_id: None)
    monkeypatch.setattr(pl, "run_price", lambda *a: {"run": {"serp_searches": 0}})
    monkeypatch.setattr(pl, "build_packet", lambda d: ClaimPacket(sweep={"id": sid, "captured_at": "2026-11-29T00:00:00Z", "duration_s": 150, "country": "US", "currency": "USD"}))
    monkeypatch.setattr("claimagent.report.write_report", lambda d: None)

    res = asyncio.run(pl.run_all(sid))
    run = json.loads((sd / "pipeline_run.json").read_text())
    assert {"vision_s", "measure_s", "price_s", "packet_s", "total_s"} <= set(run["stages"])
    assert res["packet"].sweep.pipeline_s == run["stages"]["total_s"]
    assert json.loads((sd / "claim_packet.json").read_text())["sweep"]["packet_ready_s"] is not None
    assert run["cost"]["vision_calls"] == 1


def test_reuse_run_makes_no_paid_calls(tmp_path, monkeypatch):
    """--reuse: no vision pass, identify must not fall back to reading spines, prices cache-only."""
    sid = "s2"
    (tmp_path / sid).mkdir()
    (tmp_path / sid / "sweep.json").write_text(json.dumps({"id": sid, "ended_at": "2026-11-29T00:00:00+00:00"}))
    monkeypatch.setattr(pl, "settings", Settings(sweeps_dir=tmp_path))
    seen = {}

    async def perceive(*a, **k):
        raise AssertionError("vision pass must not run on --reuse")

    async def identify_run(sweep_id, reuse, sem, vision=True):
        seen["vision"] = vision
        return {"timings_s": {}, "books": 0, "identified": 0, "vision_calls": []}

    async def items(store, sweep_id, sem, from_cache_only):
        seen["items_cache_only"] = from_cache_only
        return {"items": 0, "vision_calls": [], "failures": []}

    def price(sweep_id, c2, cur2, proof, offline=False):
        seen["price_offline"] = offline
        return {"run": {"serp_searches": 0}}

    monkeypatch.setattr(pl, "run_perceive", perceive)
    monkeypatch.setattr(pl, "identify", SimpleNamespace(run=identify_run))
    monkeypatch.setattr(pl, "run_items", items)
    monkeypatch.setattr(pl, "run_measure", lambda sweep_id: None)
    monkeypatch.setattr(pl, "run_price", price)
    monkeypatch.setattr(pl, "build_packet", lambda d: ClaimPacket(sweep={"id": sid, "captured_at": "2026-11-29T00:00:00Z",
                                                                          "duration_s": 150, "country": "US", "currency": "USD"}))
    monkeypatch.setattr("claimagent.report.write_report", lambda d: None)
    asyncio.run(pl.run_all(sid, reuse=True))
    assert seen == {"vision": False, "items_cache_only": True, "price_offline": True}


def test_offline_price_lookup_never_searches():
    import pytest
    from claimagent.price.serp import Serp, SerpUnavailable
    s = Serp(None, api_key="k", offline=True)
    s.client = None                     # any network use would fail loudly
    with pytest.raises(SerpUnavailable, match="no searches"):
        s.shopping("Hooked Nir Eyal", "US", "USD")
    assert s.calls == 0
