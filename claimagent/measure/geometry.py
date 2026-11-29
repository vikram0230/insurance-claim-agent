"""Pixel <-> metric geometry for iOS keyframes (pure code, no model).

Conventions
- Keyframes are stored in sensor orientation (landscape, e.g. 1920x1440). Intrinsics
  (fx, fy, cx, cy) and the 256x192 LiDAR depth map refer to that orientation.
- The vision model sees the image rotated upright (``display_rotation_cw`` = 90) and
  returns boxes in upright coordinates, 0-1000.
- ARKit camera space: x right, y up, z towards the viewer (the camera looks down -z);
  image y grows downwards.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from claimagent.capture.store import FrameRecord


@dataclass
class PixelBox:
    """Box in sensor pixel coordinates."""
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2


def upright_box_to_sensor(box_2d: list[int], rec: FrameRecord) -> PixelBox:
    """[ymin, xmin, ymax, xmax] in 0-1000 upright coords -> sensor pixel box."""
    ymin, xmin, ymax, xmax = (v / 1000 for v in box_2d)
    W, H = rec.width, rec.height                      # sensor size, e.g. 1920 x 1440
    if rec.display_rotation_cw == 90:
        uw, uh = H, W                                 # upright size, e.g. 1440 x 1920
        # upright (u, v) -> sensor (x, y):  x = v,  y = H - 1 - u
        xs = [ymin * uh, ymax * uh]
        ys = [H - 1 - xmax * uw, H - 1 - xmin * uw]
    elif rec.display_rotation_cw == 0:
        xs = [xmin * W, xmax * W]
        ys = [ymin * H, ymax * H]
    else:
        raise ValueError(f"unsupported rotation {rec.display_rotation_cw}")
    return PixelBox(min(xs), min(ys), max(xs), max(ys))


def depth_in_box(depth: np.ndarray, box: PixelBox, rec: FrameRecord, inner: float = 0.4) -> float | None:
    """Median LiDAR depth (m) over the central ``inner`` fraction of the box."""
    dh, dw = depth.shape
    sx, sy = dw / rec.width, dh / rec.height
    cx, cy = box.center
    hw, hh = (box.x1 - box.x0) * inner / 2, (box.y1 - box.y0) * inner / 2
    x0, x1 = int(max(0, (cx - hw) * sx)), int(min(dw, np.ceil((cx + hw) * sx)))
    y0, y1 = int(max(0, (cy - hh) * sy)), int(min(dh, np.ceil((cy + hh) * sy)))
    patch = depth[y0:max(y1, y0 + 1), x0:max(x1, x0 + 1)]
    patch = patch[np.isfinite(patch) & (patch > 0)]
    return float(np.median(patch)) if patch.size else None


def backproject(x: float, y: float, z: float, rec: FrameRecord) -> np.ndarray:
    """Sensor pixel + depth -> world point (m), using intrinsics and the camera pose."""
    k = rec.intrinsics
    cam = np.array([(x - k.cx) * z / k.fx, -(y - k.cy) * z / k.fy, -z, 1.0])
    return (np.asarray(rec.camera_to_world, dtype=float) @ cam)[:3]


def metric_extent(box: PixelBox, z: float, rec: FrameRecord) -> tuple[float, float]:
    """(width_m, height_m) of a box in SENSOR axes at depth z (pinhole, fronto-parallel)."""
    k = rec.intrinsics
    return (box.x1 - box.x0) * z / k.fx, (box.y1 - box.y0) * z / k.fy
