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
