"""Offline tests for the measurement stage."""

import json

import numpy as np
import pytest

from claimagent.capture.store import FrameRecord, Intrinsics
from claimagent.measure.room import measure_room, polygon_area, storage_holding_books
from claimagent.measure.spines import measure_observation, refine_box, shelf_runs


def test_refine_box_snaps_loose_box_to_real_spine_edges():
    img = np.full((400, 400), 200, dtype=np.float32)
    img[100:300, 180:220] = 40                       # a dark spine 40 px wide
    left, right, top, bottom = refine_box(img, [230, 425, 770, 575])   # loose box: x 170-230 px
    assert abs(left - 180) <= 1 and abs(right - 220) <= 1


def test_measure_observation_uses_depth_and_intrinsics():
    rec = FrameRecord(t_s=0, captured_at="x", seq=1, frame_ref="f.jpg", width=1920, height=1440, sharpness=1,
                      glare_fraction=0, brightness=1, intrinsics=Intrinsics(fx=1000, fy=1000, cx=960, cy=720),
                      display_rotation_cw=90)
    gray = np.full((1920, 1440), 200, dtype=np.float32)   # upright image: 1440 wide, 1920 tall
    gray[600:1000, 700:760] = 30                           # spine: 60 px wide, 400 px tall
    box = [int(600 / 1920 * 1000), int(700 / 1440 * 1000), int(1000 / 1920 * 1000), int(760 / 1440 * 1000)]
    m = measure_observation(gray, rec, box, "vertical", depth_m=0.5)
    assert m["thickness_cm"] == pytest.approx(3.0, abs=0.15)   # 60 px * 0.5 m / 1000 px
    assert m["height_cm"] == pytest.approx(20.0, abs=0.3)      # 400 px * 0.5 m / 1000 px


def test_shelf_runs_sum_thickness_per_shelf():
    books = [{"shelf": "A1", "measure": {"thickness_cm": 2.5}}, {"shelf": "A1", "measure": {"thickness_cm": 3.5}},
             {"shelf": "A2", "measure": {"thickness_cm": 1.0}}, {"shelf": "A2", "measure": {"thickness_cm": None}}]
    assert shelf_runs(books) == {"A1": 0.06, "A2": 0.01}


def _flat(m):
    return np.asarray(m, dtype=float).T.reshape(-1).tolist()   # matrix -> column-major 16 numbers


def test_l_shaped_floor_area():
    l_shape = [[0, 0, 0], [3, 0, 0], [3, 1, 0], [1, 1, 0], [1, 3, 0], [0, 3, 0]]
    assert polygon_area(l_shape) == pytest.approx(5.0)


def test_measure_room_and_shelving_detection(tmp_path):
    bookcase = np.eye(4)
    bookcase[:3, 3] = [1.0, 0.7, -2.0]
    wardrobe = np.eye(4)
    wardrobe[:3, 3] = [-1.0, 1.0, -2.0]
    room = {
        "walls": [{"dimensions": [3.0, 2.5, 0], "confidence": {"high": {}}}] * 2
                 + [{"dimensions": [4.0, 2.5, 0], "confidence": {"high": {}}}] * 2,
        "floors": [{"dimensions": [4.0, 3.0, 0], "confidence": {"high": {}},
                    "polygonCorners": [[0, 0, 0], [4, 0, 0], [4, 3, 0], [0, 3, 0]]}],
        "doors": [{"dimensions": [0.8, 2.0, 0]}], "windows": [{"dimensions": [1.0, 1.0, 0]}], "openings": [],
        "objects": [{"category": {"storage": {}}, "dimensions": [0.8, 1.5, 0.35], "transform": _flat(bookcase),
                     "confidence": {"high": {}}},
                    {"category": {"storage": {}}, "dimensions": [0.8, 2.0, 0.6], "transform": _flat(wardrobe),
                     "confidence": {"medium": {}}}],
    }
    p = tmp_path / "room.json"
    p.write_text(json.dumps(room))
    r = measure_room(p, book_centers=[[1.0, 1.2, -2.0], [1.1, 1.2, -2.0]])
    assert (r["length_m"], r["width_m"], r["height_m"]) == (4.0, 3.0, 2.5)
    assert r["floor_area_m2"] == 12.0 and r["floor_area_ft2"] == pytest.approx(129.2, abs=0.1)
    assert r["wall_area_m2"] == 35.0 and r["wall_area_net_of_openings_m2"] == pytest.approx(32.4)   # 35 - (0.8 x 2.0 door + 1.0 x 1.0 window)
    assert r["shelved_wall_area_m2"] == 1.2                       # only the bookcase, not the wardrobe
    assert len(r["shelving_units"]) == 1 and r["shelving_units"][0]["books_inside"] == 2
    assert r["shape"].startswith("rectangular")
    assert storage_holding_books(room, []) == []
