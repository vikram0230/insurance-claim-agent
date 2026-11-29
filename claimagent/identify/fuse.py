"""Stage 3c: turn per-frame spine detections into one record per physical book.

Each detection is placed in the room (world coordinates, metres) using the frame's LiDAR
depth, intrinsics and ARKit camera pose. Detections of the same book seen from different
frames land at the same place and are merged; two detections in the SAME frame are always
different books. Shelves come from the books' real heights (not from when the voice agent
called log_shelf, which lagged the camera in every sweep so far), and position along the
shelf from the camera's left-to-right direction.

Reads are kept per observation. A title counts as corroborated when two frames read the
same text, which guards against a single confident misread (sweep 20261129-002307: the
Tamil spine "இந்தியாவில் சாதிகள்" was read as "மகாபாரதம் சபாபர்வம்", marked clear).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import numpy as np

from claimagent.capture.store import FrameRecord
from claimagent.eval.match import normalise_title
from claimagent.measure.geometry import PixelBox, backproject, depth_in_box, metric_extent, upright_box_to_sensor

from .detect import SpineDetection

MERGE_RADIUS_M = 0.06        # same book if centres within 6 cm across frames
SHELF_GAP_M = 0.12           # book bottoms more than 12 cm apart vertically -> different shelf
UNIT_GAP_M = 1.0             # books more than 1 m apart horizontally -> different shelving unit
LEGIBILITY_RANK = {"clear": 2, "partial": 1, "none": 0}


@dataclass
class Observation:
    frame_ref: str
    detection: SpineDetection
    box: PixelBox
    depth_m: float | None
    world: np.ndarray | None
    height_m: float | None = None       # along the spine's long axis
    thickness_m: float | None = None    # across the spine
    right: np.ndarray | None = None     # camera's right vector in world (for left-to-right order)


@dataclass
class PhysicalBook:
    id: str
    observations: list[Observation] = field(default_factory=list)
    shelf: str = ""
    position: int = 0

    @property
    def center(self) -> np.ndarray | None:
        pts = [o.world for o in self.observations if o.world is not None]
        return np.mean(pts, axis=0) if pts else None

    def best_read(self) -> tuple[SpineDetection, int]:
        """The most legible read, and how many observations agree with its title."""
        obs = sorted(self.observations, key=lambda o: (LEGIBILITY_RANK[o.detection.legibility],
                                                       len(o.detection.spine_text)), reverse=True)
        best = obs[0].detection
        key = normalise_title(best.title)
        agree = sum(1 for o in self.observations
                    if key and SequenceMatcher(None, normalise_title(o.detection.title), key).ratio() >= 0.85)
        return best, agree

    def consensus(self) -> dict:
        """Title from the best read; author and publisher from the most common non-empty
        reads across observations (one frame may catch the author, another may not)."""
        best, agree = self.best_read()

        def common(attr: str) -> str:
            vals = [getattr(o.detection, attr).strip() for o in self.observations if getattr(o.detection, attr).strip()]
            return Counter(vals).most_common(1)[0][0] if vals else ""

        return {"title": best.title.strip(), "author": common("author"), "publisher": common("publisher"),
                "spine_text": best.spine_text, "language": best.language, "legibility": best.legibility,
                "agreeing_reads": agree, "observations": len(self.observations)}

    @property
    def orientation(self) -> str:
        return Counter(o.detection.orientation for o in self.observations).most_common(1)[0][0]


def observe(rec: FrameRecord, det: SpineDetection, depth: np.ndarray | None) -> Observation:
    box = upright_box_to_sensor(det.box_2d, rec)
    z = depth_in_box(depth, box, rec) if depth is not None else None
    world = right = None
    h = t = None
    if z is not None and rec.intrinsics is not None and rec.camera_to_world is not None:
        world = backproject(*box.center, z, rec)
        # "Right" as the user saw it. With the phone upright (image stored rotated 90°),
        # screen-right is the camera's +Y axis, not +X. Using +X sorted books by height
        # (first Phase 3 run: tallest books came first).
        m = np.asarray(rec.camera_to_world, dtype=float)
        right = m[:3, 1] if rec.display_rotation_cw == 90 else m[:3, 0]
        w_s, h_s = metric_extent(box, z, rec)        # extents along sensor x and y
        # Upright vertical = sensor x when the image is stored rotated by 90 degrees.
        up_vertical, up_horizontal = (w_s, h_s) if rec.display_rotation_cw == 90 else (h_s, w_s)
        if det.orientation == "vertical":
            h, t = up_vertical, up_horizontal
        else:
            h, t = up_horizontal, up_vertical
    return Observation(rec.frame_ref, det, box, z, world, h, t, right)


def _text_sim(a: SpineDetection, b: SpineDetection) -> float:
    ta, tb = normalise_title(a.title or a.spine_text), normalise_title(b.title or b.spine_text)
    if not ta or not tb:
        return 0.5   # unknown: neither for nor against
    return SequenceMatcher(None, ta, tb).ratio()


def fuse(frames: list[tuple[FrameRecord, list[SpineDetection], np.ndarray | None]]) -> list[PhysicalBook]:
    books: list[PhysicalBook] = []
    for rec, dets, depth in frames:
        obs = [observe(rec, d, depth) for d in dets]
        pairs = []
        for i, o in enumerate(obs):
            if o.world is None:
                continue
            for j, b in enumerate(books):
                c = b.center
                if c is None:
                    continue
                dist = float(np.linalg.norm(o.world - c))
                if dist < MERGE_RADIUS_M:
                    sim = max(_text_sim(o.detection, x.detection) for x in b.observations)
                    pairs.append((dist + 0.05 * (1 - sim), i, j))
        used_o, used_b = set(), set()
        for _, i, j in sorted(pairs):              # one-to-one within this frame
            if i in used_o or j in used_b:
                continue
            books[j].observations.append(obs[i])
            used_o.add(i)
            used_b.add(j)
        for i, o in enumerate(obs):
            if i not in used_o:
                books.append(PhysicalBook(id="", observations=[o]))
    _assign_shelves(books)
    return books


def _assign_shelves(books: list[PhysicalBook]) -> None:
    located = [b for b in books if b.center is not None]
    # Shelving units: group by horizontal (x, z) position.
    located.sort(key=lambda b: (b.center[0], b.center[2]))
    units: list[list[PhysicalBook]] = []
    for b in located:
        if units and min(np.linalg.norm(b.center[[0, 2]] - o.center[[0, 2]]) for o in units[-1]) < UNIT_GAP_M:
            units[-1].append(b)
        else:
            units.append([b])
    n = 0
    for ui, unit in enumerate(units):
        letter = chr(ord("A") + ui)

        def bottom(b: PhysicalBook) -> float:
            hs = [o.height_m for o in b.observations if o.height_m]
            half = (np.median(hs) / 2) if hs and b.orientation == "vertical" else 0.0
            return b.center[1] - half

        unit.sort(key=bottom, reverse=True)          # top shelf first
        shelves: list[list[PhysicalBook]] = []
        for b in unit:
            if shelves and bottom(shelves[-1][-1]) - bottom(b) < SHELF_GAP_M:
                shelves[-1].append(b)
            else:
                shelves.append([b])
        for si, shelf in enumerate(shelves):
            rights = [o.right for b in shelf for o in b.observations if o.right is not None]
            right = np.mean(rights, axis=0) if rights else np.array([1.0, 0, 0])
            shelf.sort(key=lambda b: float(np.dot(b.center, right)))
            for pos, b in enumerate(shelf):
                b.shelf, b.position = f"{letter}{si + 1}", pos
    for b in books:
        if b.center is None:
            b.shelf, b.position = "", 0
    ordered = sorted(books, key=lambda b: (b.shelf or "~", b.position))
    for b in ordered:
        n += 1
        b.id = f"bk{n:03d}"
    books[:] = ordered
