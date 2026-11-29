"""Stage 3a: pick the keyframes worth sending to the vision model.

A sweep saves a keyframe every 1.5 s (60-120 per sweep). Reading all of them would cost
too much and repeat the same spines many times. We keep frames that are:
- sharp (no blur flag) and taken close to the subject (LiDAR centre depth), because
  spine text is only legible up close (sweep 20261129-002307: all 8 spines legible at
  0.39 m, thin ones not at 0.72 m);
- spread out in space: a frame is skipped if another selected frame was taken from
  almost the same camera position and direction, since it shows the same spines.

Pure code, no model.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from claimagent.capture.store import FrameRecord

MAX_SHELF_DISTANCE_M = 1.1     # farther than this, spines are not readable (measured above)
MIN_SEPARATION_M = 0.20        # camera moved at least this far, or
MIN_TURN_DEG = 20.0            # turned at least this much, to count as a new view


@dataclass
class Candidate:
    record: FrameRecord
    score: float


def _pose(rec: FrameRecord) -> tuple[np.ndarray, np.ndarray] | None:
    if not rec.camera_to_world:
        return None
    m = np.asarray(rec.camera_to_world, dtype=float)
    return m[:3, 3], -m[:3, 2]          # ARKit cameras look down -Z


def score(rec: FrameRecord) -> float | None:
    """Higher is better; None if the frame should not be read at all."""
    if "blur" in rec.issues or "dark" in rec.issues or rec.depth is None:
        return None
    d = rec.center_depth_m
    if d is None or d > MAX_SHELF_DISTANCE_M:
        return None
    # Closer is better (more pixels per spine); sharpness breaks ties.
    return (1.0 / max(d, 0.25)) * 100 + min(rec.sharpness, 600) / 60


def select_frames(records: list[FrameRecord], limit: int = 6) -> list[FrameRecord]:
    cands = sorted((Candidate(r, s) for r in records if (s := score(r)) is not None),
                   key=lambda c: -c.score)
    chosen: list[FrameRecord] = []
    for c in cands:
        pose = _pose(c.record)
        duplicate = False
        for other in chosen:
            op = _pose(other)
            if pose is None or op is None:
                continue
            dist = float(np.linalg.norm(pose[0] - op[0]))
            cosang = float(np.clip(np.dot(pose[1], op[1]) / (np.linalg.norm(pose[1]) * np.linalg.norm(op[1])), -1, 1))
            if dist < MIN_SEPARATION_M and np.degrees(np.arccos(cosang)) < MIN_TURN_DEG:
                duplicate = True
                break
        if not duplicate:
            chosen.append(c.record)
        if len(chosen) >= limit:
            break
    return sorted(chosen, key=lambda r: r.seq)


def _same_view(a: FrameRecord, b: FrameRecord, dist_m: float = 0.3, turn_deg: float = 25.0) -> bool:
    pa, pb = _pose(a), _pose(b)
    if pa is None or pb is None:
        return False
    cos = float(np.clip(np.dot(pa[1], pb[1]) / (np.linalg.norm(pa[1]) * np.linalg.norm(pb[1])), -1, 1))
    return float(np.linalg.norm(pa[0] - pb[0])) < dist_m and np.degrees(np.arccos(cos)) < turn_deg


def select_combined(records: list[FrameRecord], shelves: dict, spine_frames: int = 6, room_frames: int = 4) -> list[FrameRecord]:
    """Frames for the combined spine+item pass, with as few frames as coverage allows.

    - up to ``spine_frames`` close, sharp, distinct shelf frames (so each spine can be read
      in two frames, as identification requires two agreeing reads);
    - plus one frame for each logged shelf not yet covered (appliances and decor on shelves
      without books, which the separate item pass used to read);
    - plus ``room_frames`` room-pan frames that do not repeat a view already chosen.
    Previously: 6 spine frames + 5 room frames + 1 per shelf, read in two separate passes.
    """
    from claimagent.identify.items import select_room_frames, select_shelf_frames
    chosen = select_frames(records, limit=spine_frames)
    chosen_refs = {r.frame_ref for r in chosen}
    for label, shelf in shelves.items():
        if label == "ROOM" or chosen_refs & set(shelf.get("keyframes", [])):
            continue
        extra = select_shelf_frames(records, {label: shelf})
        if extra and extra[0].frame_ref not in chosen_refs:
            chosen.append(extra[0])
            chosen_refs.add(extra[0].frame_ref)
    room = [r for r in select_room_frames(records, limit=room_frames + 3) if not any(_same_view(r, c) for c in chosen)]
    chosen += room[:room_frames]
    return sorted({r.frame_ref: r for r in chosen}.values(), key=lambda r: r.seq)
