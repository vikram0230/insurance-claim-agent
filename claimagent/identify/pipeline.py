"""Identification pipeline for one sweep: select -> detect -> fuse -> match.

    uv run python -m claimagent.identify <sweep_id> [--frames 6] [--reuse]

Stage outputs (all under data/sweeps/<id>/identify/):
    detections.json      raw per-frame spine detections from the vision model (stage 3b)
    catalog_cache.json   every catalogue response with URL and retrieval time (stage 3d)
    books.json           one record per physical book: shelf, position, frames, reads,
                         status, match evidence, provisional spine size (stage 3c+3d)
    run.json             timing, model calls, tokens, fallbacks (for the cost/latency report)

--reuse skips the vision model and re-fuses the saved detections (no API cost).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time

import numpy as np

from claimagent.capture.store import KeyframeStore
from claimagent.config import settings

from .detect import DetectionResult, detect_spines, load_detections, save_detections
from .frames import select_frames
from .fuse import PhysicalBook, fuse
from claimagent.cache import cache_path

from .match import Catalog, match_book


def _backfill_center_depth(store: KeyframeStore, sweep_id: str, recs) -> None:
    """Older sweeps were saved before centre depth was recorded; compute it from depth."""
    for r in recs:
        if r.center_depth_m is None and r.depth is not None:
            z = store.load_depth(sweep_id, r)
            h, w = z.shape
            c = z[h // 4: 3 * h // 4, w // 4: 3 * w // 4]
            c = c[np.isfinite(c) & (c > 0)]
            r.center_depth_m = float(np.median(c)) if c.size else None


def book_record(b: PhysicalBook, m) -> dict:
    c = b.consensus()
    hs = [o.height_m for o in b.observations if o.height_m]
    ts = [o.thickness_m for o in b.observations if o.thickness_m]
    best_obs = max(b.observations, key=lambda o: (o.detection.legibility == "clear", -(o.depth_m or 9)))
    return {
        "id": b.id, "shelf": b.shelf, "position": b.position, "orientation": b.orientation,
        "frame_ref": best_obs.frame_ref, "frame_refs": [o.frame_ref for o in b.observations],
        "box_2d_upright": best_obs.detection.box_2d,
        "world_center_m": [round(float(v), 3) for v in b.center] if b.center is not None else None,
        "reads": [{"frame_ref": o.frame_ref, "title": o.detection.title, "author": o.detection.author,
                   "spine_text": o.detection.spine_text, "legibility": o.detection.legibility,
                   "box_2d": o.detection.box_2d, "orientation": o.detection.orientation,
                   "depth_m": round(o.depth_m, 3) if o.depth_m else None} for o in b.observations],
        "consensus": c,
        "status": m.status, "title": m.title, "author": m.author, "edition": m.edition, "isbn": m.isbn,
        "id_confidence": m.id_confidence,
        "match": {"source": m.source, "url": m.url, "retrieved_at": m.retrieved_at,
                  "title_sim": m.title_sim, "author_sim": m.author_sim, "reason": m.reason},
        # Provisional: box-based size from the vision model's boxes; refined by the measure stage.
        "provisional_size_cm": {"height": round(float(np.median(hs)) * 100, 1) if hs else None,
                                "thickness": round(float(np.median(ts)) * 100, 1) if ts else None},
    }


async def run(sweep_id: str, n_frames: int = 6, reuse: bool = False, sem: asyncio.Semaphore | None = None,
              vision: bool = True) -> dict:
    """``vision=False``: never call the model; with no saved detections there is nothing to fuse.
    (``reuse=True`` alone still read spines when detections.json was missing.)"""
    store = KeyframeStore(settings.sweeps_dir)
    sweep_dir = store.sweep_dir(sweep_id)
    out = sweep_dir / "identify"
    recs = store.records(sweep_id)
    by_ref = {r.frame_ref: r for r in recs}
    t0 = time.monotonic()
    timings: dict[str, float] = {}

    if reuse and (out / "detections.json").exists():
        results: list[DetectionResult] = load_detections(out / "detections.json")
        selected = [by_ref[d.frame_ref] for d in results]
        timings["select_s"] = 0.0
        timings["detect_s"] = 0.0
    elif not vision:
        results, selected = [], []
        timings["select_s"] = timings["detect_s"] = 0.0
        save_detections(out, results)
    else:
        _backfill_center_depth(store, sweep_id, recs)
        selected = select_frames(recs, limit=n_frames)
        timings["select_s"] = round(time.monotonic() - t0, 2)
        t1 = time.monotonic()
        # Concurrency is a setting: 1 on the free tier (bursts get 429s), higher with a paid key.
        sem = sem or asyncio.Semaphore(1)

        prior = {d.frame_ref: d for d in load_detections(out / "detections.json")} if (out / "detections.json").exists() else {}
        done: dict[str, DetectionResult] = {k: v for k, v in prior.items() if v.books or v.model}

        async def one(r):
            if r.frame_ref in done:                      # finished in an earlier, interrupted run
                return done[r.frame_ref]
            async with sem:
                try:
                    res = await detect_spines(sweep_dir, r)
                except Exception as exc:
                    res = DetectionResult(r.frame_ref, "", "", 0.0, [], attempts=[f"failed: {exc!s:.200}"])
            done[r.frame_ref] = res
            save_detections(out, list(done.values()))   # progress is visible and survives restarts
            return res

        results = list(await asyncio.gather(*(one(r) for r in selected)))
        timings["detect_s"] = round(time.monotonic() - t1, 2)
        save_detections(out, results)

    t2 = time.monotonic()
    usable = [(by_ref[d.frame_ref], d.books, store.load_depth(sweep_id, by_ref[d.frame_ref])) for d in results if d.books]
    books = fuse(usable)
    timings["fuse_s"] = round(time.monotonic() - t2, 3)

    t3 = time.monotonic()
    catalog = Catalog(cache_path("catalog"))   # shared across sweeps (30-day freshness)
    records = [book_record(b, match_book(b.consensus(), catalog)) for b in books]
    timings["match_s"] = round(time.monotonic() - t3, 2)
    (out / "books.json").write_text(json.dumps(records, indent=2, ensure_ascii=False))

    run_info = {
        "sweep_id": sweep_id, "frames_available": len(recs), "frames_read": [r.frame_ref for r in selected],
        "vision_calls": [{"frame_ref": d.frame_ref, "model": d.model, "latency_s": d.latency_s,
                          "input_tokens": d.input_tokens, "output_tokens": d.output_tokens,
                          "books": len(d.books), "attempts": d.attempts} for d in results],
        "catalog_calls": catalog.calls, "catalog_latency_s": round(catalog.latency_s, 2),
        "timings_s": timings, "total_s": round(time.monotonic() - t0, 2),
        "books": len(records), "identified": sum(r["status"] == "identified" for r in records),
        "reused_detections": reuse,
    }
    (out / "run.json").write_text(json.dumps(run_info, indent=2))
    return run_info


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m claimagent.identify")
    ap.add_argument("sweep_id")
    ap.add_argument("--frames", type=int, default=6)
    ap.add_argument("--reuse", action="store_true", help="re-use saved detections (no vision calls)")
    a = ap.parse_args(argv)
    info = asyncio.run(run(a.sweep_id, a.frames, a.reuse))
    books = json.loads((settings.sweeps_dir / a.sweep_id / "identify" / "books.json").read_text())
    for b in books:
        print(f"{b['id']} {b['shelf']}#{b['position']} {b['status']:<12} {b['id_confidence']:<5} "
              f"{(b['title'] or '(unidentified)')[:50]} / {b['author'][:30]}"
              + (f"  [{b['match']['reason']}]" if b["status"] != "identified" else ""))
    print(f"\n{info['books']} books, {info['identified']} identified; timings {info['timings_s']}")
