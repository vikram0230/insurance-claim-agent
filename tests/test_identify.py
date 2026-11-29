"""Offline tests for the identification stages (no model or network calls)."""

import numpy as np
import pytest

from claimagent.capture.store import FrameRecord, Intrinsics
from claimagent.identify.detect import SpineDetection
from claimagent.identify.frames import select_frames
from claimagent.identify.fuse import fuse
from claimagent.identify.match import CatalogHit, author_score, match_book, title_score
from claimagent.measure.geometry import backproject, upright_box_to_sensor

K = Intrinsics(fx=1340.0, fy=1340.0, cx=960.0, cy=720.0)


def pose(tx=0.0, ty=0.0, tz=0.0):
    """Camera at (tx, ty, tz) looking down world -Z, phone held upright: the camera's +Y
    axis (screen right when the image is rotated 90°) points along world +X."""
    m = np.eye(4)
    m[:3, 0] = [0, -1, 0]   # camera x (sensor right) = world down
    m[:3, 1] = [1, 0, 0]    # camera y (sensor up)    = world +X (screen right)
    m[:3, 2] = [0, 0, 1]
    m[:3, 3] = [tx, ty, tz]
    return m.tolist()


def frame(seq, depth=0.5, sharp=300.0, issues=(), tx=0.0, rot=90):
    return FrameRecord(t_s=seq, captured_at="x", seq=seq, frame_ref=f"frames/{seq:06d}.jpg", width=1920, height=1440,
                       sharpness=sharp, glare_fraction=0, brightness=100, issues=list(issues), intrinsics=K,
                       camera_to_world=pose(tx=tx), depth={"width": 256, "height": 192}, center_depth_m=depth,
                       display_rotation_cw=rot)


def test_select_prefers_close_sharp_and_skips_duplicates():
    frames = [frame(1, 0.4), frame(2, 0.42), frame(3, 0.9, tx=0.5), frame(4, 1.5, tx=1.0),
              frame(5, 0.3, issues=["blur"]), frame(6, 0.5, tx=0.3)]
    chosen = [f.seq for f in select_frames(frames, limit=6)]
    assert 5 not in chosen and 4 not in chosen          # blurred; too far to read
    assert not (1 in chosen and 2 in chosen)            # same viewpoint: keep one
    assert 3 in chosen and 6 in chosen


def test_upright_box_maps_back_to_sensor_and_center_backprojects_in_front():
    rec = frame(1)
    box = upright_box_to_sensor([400, 500, 600, 520], rec)   # a thin vertical spine, centre of the image
    assert box.x1 - box.x0 > box.y1 - box.y0                 # upright-vertical = sensor x
    p = backproject(*box.center, 0.5, rec)
    assert p[2] == pytest.approx(-0.5, abs=1e-6)             # in front of the camera


def det(title, x0, author="A", legibility="clear"):
    return SpineDetection(box_2d=[300, x0, 700, x0 + 40], orientation="vertical", spine_text=title,
                          title=title, author=author, legibility=legibility)


def test_fuse_merges_across_frames_keeps_same_frame_books_apart_and_orders_left_to_right():
    depth = np.full((192, 256), 0.5, dtype=np.float32)
    f1, f2 = frame(1), frame(2, tx=0.01)                     # camera moved 1 cm to the right
    d1 = [det("Alpha", 300), det("Beta", 360), det("Gamma", 420)]
    d2 = [det("Alpha", 290), det("Beta", 350), det("Gamma", 410)]
    books = fuse([(f1, d1, depth), (f2, d2, depth)])
    assert len(books) == 3
    assert [b.consensus()["title"] for b in books] == ["Alpha", "Beta", "Gamma"]
    assert all(len(b.observations) == 2 for b in books)
    assert {b.shelf for b in books} == {"A1"} and [b.position for b in books] == [0, 1, 2]
    h = [o.height_m for b in books for o in b.observations]
    assert all(0.2 < x < 0.32 for x in h)                    # 400/1000 of 1920 px at 0.5 m ~ 0.29 m


def test_title_and_author_scoring():
    assert title_score("I K I G A I", "Ikigai", "The Japanese Secret") > 0.95
    assert title_score("The 22 Immutable Laws of MARKETING", "The 22 immutable laws of marketing", "violate them") > 0.95
    assert author_score("Al Ries & Jack Trout", ["Al Ries"]) > 0.9
    assert author_score("Scott H. Young", ["Scott Young"]) >= 0.8
    assert author_score("Dale Carnegie", ["Yuval Noah Harari"]) < 0.5


class FakeCatalog:
    def __init__(self, hits):
        self.hits = hits

    def open_library(self, title, author):
        return self.hits

    def google_books(self, title, author):
        return []


HIT = CatalogHit("Open Library", "https://openlibrary.org/search.json?title=x", "2026-11-29T00:00:00+00:00",
                 "/works/1", "Sapiens", "A Brief History of Humankind", ["Yuval Noah Harari"], 2011, [], ["Vintage"])


def test_match_requires_agreement_title_and_author():
    cat = FakeCatalog([HIT])
    ok = match_book({"title": "Sapiens", "author": "Yuval Noah Harari", "publisher": "VINTAGE", "agreeing_reads": 3}, cat)
    assert ok.status == "identified" and ok.title.startswith("Sapiens") and ok.edition == "Vintage edition"
    assert ok.url and ok.retrieved_at and 0 < ok.id_confidence <= 1
    once = match_book({"title": "Sapiens", "author": "Yuval Noah Harari", "agreeing_reads": 1}, cat)
    assert once.status == "unidentified" and once.title == ""          # a single read is not enough
    no_author = match_book({"title": "Sapiens", "author": "", "agreeing_reads": 3}, cat)
    assert no_author.status == "unidentified"
    wrong = match_book({"title": "Sapiens", "author": "Dale Carnegie", "agreeing_reads": 3}, cat)
    assert wrong.status == "unidentified" and "does not match" in wrong.reason
    assert match_book({"title": "", "agreeing_reads": 3}, cat).status == "unidentified"
