"""End-to-end background pipeline for one finished sweep.

    uv run python -m claimagent.pipeline <sweep_id> [--reuse]

identify books -> identify items -> measure -> price -> packet -> report, each timed.
Writes pipeline_run.json (latency per stage, vision calls and tokens, SerpAPI searches,
estimated cost) and stamps ``packet_ready_s`` (seconds from sweep end to packet written)
into the packet. Book and item detection run concurrently; vision-call concurrency is
VISION_CONCURRENCY (default 1 for the free tier; raise it with a paid key).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from datetime import datetime, timezone

from claimagent.capture.store import KeyframeStore
from claimagent.config import settings
from claimagent.identify import pipeline as identify
from claimagent.identify.items_stage import run_items
from claimagent.identify.perceive_stage import run_perceive
from claimagent.measure.__main__ import run as run_measure
from claimagent.packet.build import build_packet
from claimagent.price.__main__ import run as run_price


def _rate(name: str) -> float | None:
    v = os.getenv(name, "").strip()
    return float(v) if v else None


def cost_estimate(vision_calls: list[dict], serp_searches: int) -> dict:
    """Cost from counted usage x configured unit prices. Prices are NOT hard-coded: set
    GEMINI_USD_PER_M_INPUT / GEMINI_USD_PER_M_OUTPUT / SERPAPI_USD_PER_SEARCH from your
    plan's price list. Without them only the usage is reported."""
    tin = sum(c.get("input_tokens", 0) for c in vision_calls)
    tout = sum(c.get("output_tokens", 0) for c in vision_calls)
    pin, pout, ps = _rate("GEMINI_USD_PER_M_INPUT"), _rate("GEMINI_USD_PER_M_OUTPUT"), _rate("SERPAPI_USD_PER_SEARCH")
    out = {"vision_calls": len(vision_calls), "input_tokens": tin, "output_tokens": tout, "serp_searches": serp_searches,
           "note": "Gemini Live audio for the sweep itself is billed separately and not counted here."}
    if pin is not None and pout is not None:
        out["vision_usd"] = round(tin / 1e6 * pin + tout / 1e6 * pout, 4)
    if ps is not None:
        out["serp_usd"] = round(serp_searches * ps, 4)
    if "vision_usd" in out and "serp_usd" in out:
        out["total_usd"] = round(out["vision_usd"] + out["serp_usd"], 4)
    return out


async def run_all(sweep_id: str, reuse: bool = False) -> dict:
    store = KeyframeStore(settings.sweeps_dir)
    sd = store.sweep_dir(sweep_id)
    sem = asyncio.Semaphore(int(os.getenv("VISION_CONCURRENCY", "1")))
    stages: dict[str, float] = {}
    t_all = time.monotonic()

    t = time.monotonic()
    # One combined vision pass (spines + items, VISION_BATCH frames per request), then the
    # unchanged fuse/match steps on its saved outputs. --reuse skips the vision pass.
    perceive = {"frames": [], "batch_size": 0, "requests": [], "failures": []}
    if not reuse:
        perceive = await run_perceive(store, sweep_id, sem)
    stages["vision_s"] = round(time.monotonic() - t, 2)
    t = time.monotonic()
    books_info = await identify.run(sweep_id, reuse=True, sem=sem, vision=False)
    items_info = await run_items(store, sweep_id, sem, from_cache_only=True)
    items_info["failures"] = perceive["failures"]
    stages["fuse_and_match_s"] = round(time.monotonic() - t, 2)
    stages["identify_books_detail_s"] = books_info["timings_s"]

    t = time.monotonic()
    run_measure(sweep_id)
    stages["measure_s"] = round(time.monotonic() - t, 2)

    t = time.monotonic()
    # --reuse makes no paid calls: prices come from the cache only (a miss is left for review).
    price = await asyncio.to_thread(run_price, sweep_id, settings.second_country, settings.second_currency,
                                    os.getenv("LOCALE_PROOF", "0") == "1", reuse)
    stages["price_s"] = round(time.monotonic() - t, 2)

    t = time.monotonic()
    packet = build_packet(sd)
    # A failed stage is incomplete, not zero: final phone sweep 20261129-035600 had all item
    # frames fail on spent quotas and the packet and read-back said "0 other items".
    from claimagent.packet.schema import ReviewEntry
    failed = perceive["failures"]
    if failed:
        packet.items_incomplete = packet.books_incomplete = True
        packet.review_queue.append(ReviewEntry(
            ref_id="sweep", reason=f"Reading failed for {len(failed)} of {len(perceive['frames'])} frames (model quota or "
                                   f"availability); books and items on those frames may be MISSING. Re-run the pipeline "
                                   f"to complete them (only the failed frames are read again)."))

    stages["packet_s"] = round(time.monotonic() - t, 3)
    stages["total_s"] = round(time.monotonic() - t_all, 2)

    sweep = json.loads((sd / "sweep.json").read_text())
    ready_at = datetime.now(timezone.utc)
    ended = datetime.fromisoformat(sweep["ended_at"]) if sweep.get("ended_at") else None
    packet.sweep.packet_ready_at = ready_at.isoformat(timespec="seconds")
    packet.sweep.packet_ready_s = round((ready_at - ended).total_seconds(), 1) if ended and not reuse else None
    packet.sweep.pipeline_s = stages["total_s"]
    calls = perceive["requests"] if not reuse else books_info["vision_calls"] + items_info["vision_calls"]
    run_info = {"sweep_id": sweep_id, "stages": stages,
                "vision": {"frames_read": len(perceive["frames"]), "requests": len(perceive["requests"]),
                           "batch_size": perceive["batch_size"],
                           "models": [r["model"] for r in perceive["requests"]]}, "packet_ready_s": packet.sweep.packet_ready_s,
                "cost": cost_estimate(calls, price["run"]["serp_searches"]),
                "books": books_info["books"], "identified": books_info["identified"], "items": items_info["items"],
                "failures": items_info["failures"] + [c["attempts"][0] for c in books_info["vision_calls"]
                                                      if c["attempts"] and str(c["attempts"][0]).startswith("failed")],
                "reused_cached_stage_outputs": reuse}
    packet.sweep.cost = run_info["cost"]
    (sd / "claim_packet.json").write_text(packet.model_dump_json(indent=2))
    (sd / "pipeline_run.json").write_text(json.dumps(run_info, indent=2))

    from claimagent.report import write_report
    write_report(sd)
    return {"packet": packet, "run": run_info}


def summary_for_voice(packet) -> str:
    """Read-back text, built in code from the packet totals (never from the model)."""
    t, cur = packet.totals, packet.sweep.currency
    r = packet.room
    parts = [f"{t.book_count} books found, {t.books_identified} identified by title"]
    if t.books_unidentified:
        parts.append(f"{t.books_unidentified} could not be read and are listed for review")
    parts.append(f"books replacement cost {t.books_replacement_cost:.0f} {cur}, used value {t.books_used_value:.0f} {cur}")
    if getattr(packet, "items_incomplete", False):
        parts.append(f"the list of other items is incomplete because item detection failed on some frames, "
                     f"so it has been sent for review ({len(packet.items)} items so far)")
    else:
        parts.append(f"{len(packet.items)} other items, replacement {t.items_replacement_cost_low:.0f} to "
                     f"{t.items_replacement_cost_high:.0f} {cur}")
    if getattr(packet, "books_incomplete", False):
        parts.append("some shelf frames could not be read, so the book list may be incomplete")
    if r.floor_area_m2:
        parts.append(f"room floor {r.floor_area_m2:.1f} square metres, walls {r.wall_area_m2:.1f} square metres")
    parts.append(f"{t.excluded_from_totals} lines excluded from totals and {len(packet.review_queue)} items for review")
    return "; ".join(parts) + "."


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m claimagent.pipeline")
    ap.add_argument("sweep_id")
    ap.add_argument("--reuse", action="store_true",
                    help="re-use saved model outputs and cached prices: no vision calls, no price searches")
    a = ap.parse_args(argv)
    res = asyncio.run(run_all(a.sweep_id, a.reuse))
    print(json.dumps(res["run"], indent=2))
    print("\nRead-back:", summary_for_voice(res["packet"]))


if __name__ == "__main__":
    main()
