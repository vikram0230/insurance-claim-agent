"""On-disk store for sweep keyframes. Every ``frame_ref`` in a packet points into here.

Layout, one folder per sweep:

    data/sweeps/<sweep_id>/
        frames/000012.jpg          full-resolution camera image
        frames/000012.json         FrameRecord: time, intrinsics, pose, depth layout, quality
        frames/000012.depth.f32    LiDAR depth in metres, float32 little-endian, row-major (optional)
        frames/000012.conf.u8      ARKit depth confidence 0/1/2, uint8 (optional)

``frame_ref`` is the image path relative to the sweep folder, e.g. ``frames/000012.jpg``,
so a packet plus its sweep folder can be opened anywhere.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Optional

import numpy as np
from pydantic import BaseModel, Field

from .quality import assess_jpeg

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class Intrinsics(BaseModel):
    """Pinhole intrinsics in pixels of the stored image (ARKit ``camera.intrinsics``)."""

    fx: float = Field(gt=0)
    fy: float = Field(gt=0)
    cx: float
    cy: float


class DepthLayout(BaseModel):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    has_confidence: bool = False


class FrameMeta(BaseModel):
    """What the phone sends with each keyframe."""

    t_s: float = Field(ge=0, description="Seconds since sweep start")
    captured_at: str
    intrinsics: Optional[Intrinsics] = None
    camera_to_world: Optional[list[list[float]]] = Field(default=None, description="4x4 ARKit camera transform, row-major")
    tracking_state: str = ""
    depth: Optional[DepthLayout] = None
    display_rotation_cw: int = Field(default=0, description="Degrees to rotate the stored image clockwise to view it upright "
                                                            "(iOS keyframes are stored in sensor orientation: 90)")
    faces_redacted: int = Field(default=0, ge=0, description="Faces blurred on device before upload")


class FrameRecord(FrameMeta):
    seq: int
    frame_ref: str
    width: int
    height: int
    sharpness: float
    glare_fraction: float
    brightness: float
    issues: list[str] = Field(default_factory=list)
    center_depth_m: Optional[float] = Field(default=None, description="Median LiDAR depth of the central half of the frame")


class KeyframeStore:
    def __init__(self, root: str | Path = "data/sweeps"):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._next: dict[str, int] = {}

    def sweep_dir(self, sweep_id: str) -> Path:
        if not _SAFE_ID.match(sweep_id):
            raise ValueError(f"invalid sweep id {sweep_id!r}")
        return self.root / sweep_id

    def _allocate(self, sweep_id: str) -> int:
        with self._lock:
            if sweep_id not in self._next:
                frames = self.sweep_dir(sweep_id) / "frames"
                existing = [int(p.stem) for p in frames.glob("*.jpg")] if frames.exists() else []
                self._next[sweep_id] = max(existing, default=0) + 1
            seq = self._next[sweep_id]
            self._next[sweep_id] += 1
            return seq

    def save(
        self,
        sweep_id: str,
        jpeg: bytes,
        meta: FrameMeta,
        depth: Optional[bytes] = None,
        confidence: Optional[bytes] = None,
    ) -> FrameRecord:
        if not jpeg.startswith(b"\xff\xd8\xff"):
            raise ValueError("keyframe must be a JPEG")
        if (depth is None) != (meta.depth is None):
            raise ValueError("depth bytes and depth layout must be sent together")
        if meta.depth is not None:
            n = meta.depth.width * meta.depth.height
            if len(depth) != 4 * n:
                raise ValueError(f"depth must be {4 * n} bytes of float32, got {len(depth)}")
            if meta.depth.has_confidence and (confidence is None or len(confidence) != n):
                raise ValueError(f"confidence must be {n} bytes of uint8")
        quality = assess_jpeg(jpeg)
        center_depth = None
        if depth is not None:
            z = np.frombuffer(depth, dtype="<f4").reshape(meta.depth.height, meta.depth.width)
            h, w = z.shape
            c = z[h // 4: 3 * h // 4, w // 4: 3 * w // 4]
            c = c[np.isfinite(c) & (c > 0)]
            center_depth = round(float(np.median(c)), 3) if c.size else None
        seq = self._allocate(sweep_id)
        frames = self.sweep_dir(sweep_id) / "frames"
        frames.mkdir(parents=True, exist_ok=True)
        stem = f"{seq:06d}"
        (frames / f"{stem}.jpg").write_bytes(jpeg)
        if depth is not None:
            (frames / f"{stem}.depth.f32").write_bytes(depth)
            if meta.depth.has_confidence:
                (frames / f"{stem}.conf.u8").write_bytes(confidence)
        record = FrameRecord(
            **meta.model_dump(),
            seq=seq,
            frame_ref=f"frames/{stem}.jpg",
            width=quality.width,
            height=quality.height,
            sharpness=quality.sharpness,
            glare_fraction=quality.glare_fraction,
            brightness=quality.brightness,
            issues=quality.issues,
            center_depth_m=center_depth,
        )
        (frames / f"{stem}.json").write_text(record.model_dump_json(indent=2))
        return record

    def records(self, sweep_id: str) -> list[FrameRecord]:
        frames = self.sweep_dir(sweep_id) / "frames"
        if not frames.exists():
            return []
        return [FrameRecord.model_validate_json(p.read_text()) for p in sorted(frames.glob("*.json"))]

    def load_depth(self, sweep_id: str, record: FrameRecord) -> Optional[np.ndarray]:
        """Depth in metres as an (h, w) float32 array, or None if the frame has no depth."""
        if record.depth is None:
            return None
        path = self.sweep_dir(sweep_id) / record.frame_ref.replace(".jpg", ".depth.f32")
        return np.fromfile(path, dtype="<f4").reshape(record.depth.height, record.depth.width)
