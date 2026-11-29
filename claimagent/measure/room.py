"""Stage 4b: room dimensions and areas from the RoomPlan scan taken during the same sweep.

RoomPlan (iPhone LiDAR) exports walls, doors, windows, floor polygon and furniture boxes in
metres. Everything below is computed from that export in code:
- floor area: shoelace area of the floor polygon (handles L-shaped / non-rectangular rooms)
- wall area: gross area = sum of wall width x height (doors and windows are reported
  separately and not subtracted; see ground_truth/README.md for why)
- length x width: the floor polygon's bounding dimensions; height: median wall height
- shelved wall area: front face (width x height) of storage units that hold identified
  books. RoomPlan and ARKit share coordinates (verified: all 8 books of sweep
  20261129-002307 fall inside RoomPlan's bookcase box), so a storage box counts as
  shelving only if book centres fall inside it; wardrobes and drawer carts are excluded.
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median

import numpy as np

M2_TO_FT2 = 10.7639
CONFIDENCE = {"high": 0.9, "medium": 0.7, "low": 0.4}


def _matrix(flat) -> np.ndarray:
    """RoomPlan encodes simd_float4x4 column-major as 16 numbers."""
    return np.asarray(flat, dtype=float).reshape(4, 4).T


def _confidence(item: dict) -> float:
    c = item.get("confidence") or {}
    return CONFIDENCE.get(next(iter(c), ""), 0.5)


def _category(item: dict) -> str:
    c = item.get("category") or {}
    return next(iter(c), "") if isinstance(c, dict) else str(c)


def polygon_area(points: list[list[float]]) -> float:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    n = len(xs)
    return abs(sum(xs[i] * ys[(i + 1) % n] - xs[(i + 1) % n] * ys[i] for i in range(n))) / 2


def storage_holding_books(room: dict, book_centers: list[list[float]], margin_m: float = 0.05) -> list[dict]:
    pts = np.array(book_centers, dtype=float) if book_centers else np.zeros((0, 3))
    out = []
    for o in room.get("objects", []):
        if _category(o) != "storage" or not len(pts):
            continue
        m, d = _matrix(o["transform"]), np.asarray(o["dimensions"], dtype=float)
        local = (np.linalg.inv(m) @ np.c_[pts, np.ones(len(pts))].T).T[:, :3]
        inside = int(np.all(np.abs(local) <= d / 2 + margin_m, axis=1).sum())
        if inside:
            out.append({"dimensions_m": [round(float(x), 3) for x in d], "books_inside": inside,
                        "face_area_m2": round(float(d[0] * d[1]), 3), "confidence": _confidence(o)})
    return out


def measure_room(room_json: Path, book_centers: list[list[float]] | None = None) -> dict:
    room = json.loads(Path(room_json).read_text())
    walls, floors = room.get("walls", []), room.get("floors", [])
    if not walls or not floors:
        return {"error": "room scan has no walls or no floor", "walls": len(walls), "floors": len(floors)}

    floor_area = sum(polygon_area(f["polygonCorners"]) for f in floors if f.get("polygonCorners"))
    corners = sum(len(f.get("polygonCorners", [])) for f in floors)
    dims = floors[0]["dimensions"]
    length, width = max(dims[0], dims[1]), min(dims[0], dims[1])
    heights = [w["dimensions"][1] for w in walls]
    wall_area = sum(w["dimensions"][0] * w["dimensions"][1] for w in walls)
    openings = [("door", o) for o in room.get("doors", [])] + [("window", o) for o in room.get("windows", [])] + \
               [("opening", o) for o in room.get("openings", [])]
    opening_area = sum(o["dimensions"][0] * o["dimensions"][1] for _, o in openings)
    shelving = storage_holding_books(room, book_centers or [])
    shelved = sum(s["face_area_m2"] for s in shelving)
    conf = min([_confidence(w) for w in walls] + [_confidence(f) for f in floors])

    shape = "rectangular (4 corners)" if corners == 4 else (
        f"non-rectangular floor ({corners} corners): area from the floor polygon, length x width are its bounding box")
    return {
        "length_m": round(length, 3), "width_m": round(width, 3), "height_m": round(median(heights), 3),
        "floor_area_m2": round(floor_area, 2), "floor_area_ft2": round(floor_area * M2_TO_FT2, 1),
        "wall_area_m2": round(wall_area, 2), "wall_area_ft2": round(wall_area * M2_TO_FT2, 1),
        "wall_area_net_of_openings_m2": round(wall_area - opening_area, 2),
        "shelved_wall_area_m2": round(shelved, 2), "shelved_wall_area_ft2": round(shelved * M2_TO_FT2, 1),
        "perimeter_m": round(sum(w["dimensions"][0] for w in walls), 2),
        "walls": len(walls), "doors": len(room.get("doors", [])), "windows": len(room.get("windows", [])),
        "openings_area_m2": round(opening_area, 2), "shape": shape,
        "shelving_units": shelving,
        "objects": [{"category": _category(o), "dimensions_m": [round(float(x), 3) for x in o["dimensions"]],
                     "confidence": _confidence(o)} for o in room.get("objects", [])],
        "scale_method": "iPhone LiDAR via Apple RoomPlan (metric walls, floor polygon, objects) captured in the same sweep",
        "confidence": conf,
    }
