"""Frame quality checks that run on every keyframe, in code, before any model sees it.

These numbers drive the live agent's "slow down / step closer / tilt away from the
light" prompts, so they must be cheap (a few ms per frame) and explainable:

- sharpness: variance of the Laplacian on a fixed-width grayscale copy. Motion blur and
  defocus remove high-frequency detail, which lowers the variance.
- glare: fraction of pixels at or near full white. Glossy dust jackets and the sun
  through a window blow out spine text.
- brightness: mean luminance, to catch dark corners.

Thresholds are measured on a copy resized to ``ANALYSIS_WIDTH`` so a 4K keyframe and a
512 px live frame are judged on the same scale.

Calibration note (2026-11-28, 5 phone photos + 12 frames of a shelf video): sharp
frames scored 125-1060. Sharpness depends on scene content as well as blur: a sharp
close-up of a few plain spines scored 144 while a sharp wide shelf scored 1060. So
``MIN_SHARPNESS`` is only a floor for gross blur. The live agent should compare a frame
with recent frames of the same shelf (a sudden drop means motion blur) rather than rely
on this absolute number.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

ANALYSIS_WIDTH = 640
MIN_SHARPNESS = 60.0
MAX_GLARE_FRACTION = 0.08
MIN_BRIGHTNESS = 45.0
GLARE_LEVEL = 250


@dataclass
class FrameQuality:
    sharpness: float
    glare_fraction: float
    brightness: float
    width: int
    height: int
    issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


def _gray(img: Image.Image) -> np.ndarray:
    img = img.convert("L")
    if img.width > ANALYSIS_WIDTH:
        img = img.resize((ANALYSIS_WIDTH, round(img.height * ANALYSIS_WIDTH / img.width)), Image.BILINEAR)
    return np.asarray(img, dtype=np.float32)


def laplacian_variance(gray: np.ndarray) -> float:
    """Variance of the 4-neighbour Laplacian, computed on the interior pixels."""
    c = gray[1:-1, 1:-1]
    lap = gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:] - 4.0 * c
    return float(lap.var())


def assess_image(img: Image.Image) -> FrameQuality:
    gray = _gray(img)
    q = FrameQuality(
        sharpness=round(laplacian_variance(gray), 1),
        glare_fraction=round(float((gray >= GLARE_LEVEL).mean()), 4),
        brightness=round(float(gray.mean()), 1),
        width=img.width,
        height=img.height,
    )
    if q.sharpness < MIN_SHARPNESS:
        q.issues.append("blur")
    if q.glare_fraction > MAX_GLARE_FRACTION:
        q.issues.append("glare")
    if q.brightness < MIN_BRIGHTNESS:
        q.issues.append("dark")
    return q


def assess_jpeg(data: bytes) -> FrameQuality:
    with Image.open(io.BytesIO(data)) as img:
        img.load()
        return assess_image(img)
