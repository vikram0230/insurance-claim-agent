"""Stage 4a: spine height and thickness in centimetres, and shelf run in metres.

Metric scale comes from LiDAR: each spine's distance from the camera is the median ARKit
depth inside its box, and pixels convert to metres by the pinhole model (size = px * z / f)
with the frame's own intrinsics. No model estimates any number here.

The vision model's boxes are loose across the spine (Phase 3: thickness 20-40% high), so
the left/right edges are refined in code: within a small window around the model's edge,
take the image column with the strongest intensity change, i.e. the physical boundary
between two spines. Height uses the model's box (refining top/bottom caught printed
artwork instead; see measure_observation). Per book, the median over all frames.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from statistics import median

import numpy as np
from PIL import Image

from claimagent.capture.store import FrameRecord

INNER_SEARCH = 0.35   # an edge may move this fraction of the box size inwards
OUTER_SEARCH = 0.12   # ...and this fraction outwards
MIN_REFINED_FRACTION = 0.4   # refined thickness below 40% of the box width is treated as a misfire (0.6 rejected Hooked's correct inner-edge width)


@dataclass
class SpineMeasure:
    height_cm: float | None
    thickness_cm: float | None
    n_frames: int
    method: str
    per_frame: list[dict]


def _upright_gray(sweep_dir: Path, rec: FrameRecord, cache: dict) -> np.ndarray:
    if rec.frame_ref not in cache:
        with Image.open(sweep_dir / rec.frame_ref) as im:
            if rec.display_rotation_cw:
                im = im.rotate(-rec.display_rotation_cw, expand=True)
            cache[rec.frame_ref] = np.asarray(im.convert("L"), dtype=np.float32)
    return cache[rec.frame_ref]


INNER_EDGE_FRACTION = 0.6   # an edge "counts" if at least 60% as strong as the strongest in the window


def _best_edge(profile: np.ndarray, lo: int, hi: int, fallback: int, center: float | None = None) -> int:
    """Strongest edge in [lo, hi]; with ``center``, the strong edge NEAREST the spine centre.

    Between two packed spines there is a dark gap with an edge on each side. Taking the
    strongest edge often chose the gap's far side, adding the gap to the spine: on the
    policyholder's measurements thickness was biased +2.8 mm (Sapiens 3.5 vs 3.0 cm,
    Ultralearning 3.2 vs 2.5 cm). Taking the strong edge nearest the centre removed the
    bias (-0.4 mm) and cut mean error from 18.4% to 16.3% (8 books; see MEASURE_NOTES)."""
    lo, hi = max(lo, 0), min(hi, len(profile) - 1)
    if hi <= lo:
        return fallback
    seg = profile[lo:hi + 1]
    if center is None:
        return lo + int(np.argmax(seg))
    strong = np.where(seg >= INNER_EDGE_FRACTION * seg.max())[0] + lo
    return int(strong[np.argmin(np.abs(strong - center))])


def refine_box(gray: np.ndarray, box_2d: list[int]) -> tuple[float, float, float, float]:
    """[ymin, xmin, ymax, xmax] (0-1000, upright) -> refined (x0, x1, y0, y1) in upright pixels."""
    H, W = gray.shape
    y0, x0, y1, x1 = (box_2d[0] / 1000 * H, box_2d[1] / 1000 * W, box_2d[2] / 1000 * H, box_2d[3] / 1000 * W)
    w, h = max(x1 - x0, 2), max(y1 - y0, 2)
    # Column profile of horizontal gradient over the middle 60% of the spine's height.
    ya, yb = int(y0 + 0.2 * h), int(y1 - 0.2 * h)
    gx = np.abs(np.diff(gray[max(ya, 0):max(yb, ya + 1), :], axis=1)).mean(axis=0)
    cx = (x0 + x1) / 2
    left = _best_edge(gx, int(x0 - OUTER_SEARCH * w), int(x0 + INNER_SEARCH * w), int(x0), center=cx)
    right = _best_edge(gx, int(x1 - INNER_SEARCH * w), int(x1 + OUTER_SEARCH * w), int(x1), center=cx)
    # Row profile of vertical gradient over the middle 60% of the refined width.
    xa, xb = int(left + 0.2 * (right - left)), int(right - 0.2 * (right - left))
    gy = np.abs(np.diff(gray[:, max(xa, 0):max(xb, xa + 1)], axis=0)).mean(axis=1)
    top = _best_edge(gy, int(y0 - OUTER_SEARCH * h), int(y0 + INNER_SEARCH * h), int(y0))
    bottom = _best_edge(gy, int(y1 - INNER_SEARCH * h), int(y1 + OUTER_SEARCH * h), int(y1))
    if right - left < 3:
        left, right = x0, x1
    if bottom - top < 3:
        top, bottom = y0, y1
    return float(left), float(right + 1), float(top), float(bottom + 1)


def measure_observation(gray: np.ndarray, rec: FrameRecord, box_2d: list[int], orientation: str,
                        depth_m: float) -> dict:
    """Metric size of one spine in one frame. Upright x = sensor y (fy); upright y = sensor x (fx)."""
    k = rec.intrinsics
    rotated = rec.display_rotation_cw == 90
    f_horiz, f_vert = (k.fy, k.fx) if rotated else (k.fx, k.fy)
    left, right, top, bottom = refine_box(gray, box_2d)
    H, W = gray.shape
    raw_w = (box_2d[3] - box_2d[1]) / 1000 * W
    raw_h = (box_2d[2] - box_2d[0]) / 1000 * H
    width_m, height_m = (right - left) * depth_m / f_horiz, (bottom - top) * depth_m / f_vert
    raw_width_m, raw_height_m = raw_w * depth_m / f_horiz, raw_h * depth_m / f_vert
    if orientation == "vertical":
        refined_t, raw_h_m, raw_t_m = width_m, raw_height_m, raw_width_m
    else:
        refined_t, raw_h_m, raw_t_m = height_m, raw_width_m, raw_height_m
    # Sweep 20261129-002307: refining the top/bottom edges latched onto printed artwork
    # inside the spine (Hooked: 6.6 cm, Ultralearning: 14.7 cm), while the model's box
    # height was plausible. Thickness refinement was consistent across frames. So: height
    # from the box, thickness from refined edges unless refinement shrank it implausibly.
    thickness = refined_t if refined_t >= MIN_REFINED_FRACTION * raw_t_m else raw_t_m
    return {"frame_ref": rec.frame_ref, "depth_m": round(depth_m, 3),
            "height_cm": round(raw_h_m * 100, 1), "thickness_cm": round(thickness * 100, 1),
            "thickness_source": "refined edges" if thickness == refined_t else "model box (refinement rejected)",
            "raw_box_thickness_cm": round(raw_t_m * 100, 1), "refined_thickness_cm": round(refined_t * 100, 1)}


def measure_book(observations: list[tuple[FrameRecord, list[int], str, float | None]],
                 sweep_dir: Path, cache: dict) -> SpineMeasure:
    per = []
    for rec, box, orientation, depth_m in observations:
        if depth_m is None or rec.intrinsics is None:
            continue
        per.append(measure_observation(_upright_gray(sweep_dir, rec, cache), rec, box, orientation, depth_m))
    if not per:
        return SpineMeasure(None, None, 0, "no depth for any observation", [])
    return SpineMeasure(round(median(p["height_cm"] for p in per), 1), round(median(p["thickness_cm"] for p in per), 1),
                        len(per), "LiDAR depth; height from the model box, thickness from refined image edges; "
                                  "median over frames", per)


def shelf_runs(books: list[dict]) -> dict[str, float]:
    """Shelf run (m) per shelf = sum of measured thicknesses of the books on it."""
    runs: dict[str, float] = {}
    for b in books:
        t = (b.get("measure") or {}).get("thickness_cm")
        if b.get("shelf") and t:
            runs[b["shelf"]] = runs.get(b["shelf"], 0.0) + t / 100
    return {k: round(v, 3) for k, v in sorted(runs.items())}
