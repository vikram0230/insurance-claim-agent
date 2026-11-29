"""Combined vision stage for one sweep: select frames, read them (batched), save outputs.

Writes identify/detections.json (spines) and identify/item_detections.json (items) in the
existing formats. Re-runs read only frames not already read.
"""

from __future__ import annotations

import asyncio
import json
import os

from claimagent.capture.store import KeyframeStore

from .detect import DetectionResult, load_detections, save_detections
from .frames import select_combined
from .items import save
from .perceive import perceive_batch, to_stage_outputs
from .pipeline import _backfill_center_depth


def batch_size() -> int:
    return max(1, int(os.getenv("VISION_BATCH", "1")))


async def run_perceive(store: KeyframeStore, sweep_id: str, sem: asyncio.Semaphore | None = None,
                       batch: int | None = None) -> dict:
    sd = store.sweep_dir(sweep_id)
    out = sd / "identify"
    recs = store.records(sweep_id)
    _backfill_center_depth(store, sweep_id, recs)
    sweep = json.loads((sd / "sweep.json").read_text())
    frames = select_combined(recs, sweep.get("shelves", {}))
    batch = batch or batch_size()

    spine_done = {d.frame_ref: d for d in (load_detections(out / "detections.json") if (out / "detections.json").exists() else [])
                  if d.model}
    item_p = out / "item_detections.json"
    item_done = {d["meta"]["frame_ref"]: d for d in (json.loads(item_p.read_text()) if item_p.exists() else []) if d["meta"].get("model")}
    todo = [r for r in frames if r.frame_ref not in spine_done or r.frame_ref not in item_done]
    groups = [todo[i:i + batch] for i in range(0, len(todo), batch)]
    sem = sem or asyncio.Semaphore(1)
    calls, failures = [], []

    async def one(group):
        async with sem:
            try:
                results, meta = await perceive_batch(sd, group)
            except Exception as exc:
                failures.append(f"{[r.frame_ref for r in group]}: {type(exc).__name__}: {exc!s:.150}")
                return
        calls.append(meta)
        for r in group:
            det, item_entry = to_stage_outputs(r, results.get(r.frame_ref), meta)
            if r.frame_ref not in results:
                failures.append(f"{r.frame_ref}: missing from batch response")
                continue
            spine_done[r.frame_ref], item_done[r.frame_ref] = det, item_entry
        save_detections(out, list(spine_done.values()))          # per-call progress
        save(out, "item_detections.json", list(item_done.values()))

    await asyncio.gather(*(one(g) for g in groups))
    save_detections(out, list(spine_done.values()))
    save(out, "item_detections.json", list(item_done.values()))
    return {"frames": [r.frame_ref for r in frames], "batch_size": batch, "requests": calls, "failures": failures}
