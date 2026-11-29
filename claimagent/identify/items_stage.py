"""Non-book item stage for one sweep: select frames -> detect -> fuse -> size.

Re-uses saved detections per frame (identify/item_detections.json), so re-runs only call
the vision model for frames not read before.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from claimagent.capture.store import KeyframeStore

from .items import (ItemDetection, detect_items, fuse_items, item_record, merge_same_roomplan_object, merge_similar,
                    save, select_room_frames, select_shelf_frames)
from .pipeline import _backfill_center_depth


async def run_items(store: KeyframeStore, sweep_id: str, sem: asyncio.Semaphore | None = None,
                    from_cache_only: bool = False) -> dict:
    """With ``from_cache_only`` (combined vision stage), fuse every frame already read and call no model."""
    sd = store.sweep_dir(sweep_id)
    recs = store.records(sweep_id)
    _backfill_center_depth(store, sweep_id, recs)
    by_ref = {r.frame_ref: r for r in recs}
    sweep = json.loads((sd / "sweep.json").read_text())
    selected = {r.frame_ref: r for r in select_room_frames(recs, 5) + select_shelf_frames(recs, sweep.get("shelves", {}))}
    cache_p = sd / "identify" / "item_detections.json"
    done = {d["meta"]["frame_ref"]: d for d in (json.loads(cache_p.read_text()) if cache_p.exists() else [])}
    sem = sem or asyncio.Semaphore(1)
    failures = []

    async def one(ref, rec):
        async with sem:
            try:
                items, meta = await detect_items(sd, rec)
                done[ref] = {"meta": meta, "items": [i.model_dump() for i in items]}
                save(sd / "identify", "item_detections.json", list(done.values()))   # per-frame progress
            except Exception as exc:
                failures.append(f"{ref}: {type(exc).__name__}: {exc!s:.150}")

    if from_cache_only:
        selected = {ref: by_ref[ref] for ref in done if ref in by_ref}
    else:
        await asyncio.gather(*(one(ref, r) for ref, r in sorted(selected.items()) if ref not in done))
    save(sd / "identify", "item_detections.json", list(done.values()))

    room_p = sd / "room_capture.json"
    room = json.loads(room_p.read_text()) if room_p.exists() else None
    frames = [(by_ref[ref], [ItemDetection.model_validate(i) for i in d["items"]], store.load_depth(sweep_id, by_ref[ref]))
              for ref, d in done.items() if ref in selected]
    items = merge_similar(merge_same_roomplan_object(fuse_items(frames), room))
    records = [item_record(it, room) for it in items]
    save(sd / "identify", "items.json", records)
    calls = [d["meta"] for ref, d in done.items() if ref in selected]
    return {"items": len(records), "frames_read": sorted(selected), "vision_calls": calls, "failures": failures}
