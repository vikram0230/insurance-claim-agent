import csv
import json

from claimagent.eval.__main__ import main
from claimagent.eval.ground_truth import load_ground_truth
from claimagent.eval.match import match_titles, normalise_title
from claimagent.eval.score import score_packet
from claimagent.packet.schema import ClaimPacket

SRC = {"source": "Google Shopping via SerpAPI", "url": "https://example.com/p", "retrieved_at": "2026-11-28T10:00:00Z"}
SWEEP = {"id": "s1", "captured_at": "2026-11-28T10:00:00Z", "duration_s": 150, "country": "US", "currency": "USD"}

TITLES = [f"Book Number {i:02d}" for i in range(22)] + ["Sapiens", "Ikigai"]


def _write_gt(folder, n_measured=20, n_prices=15, items=None):
    rows = []
    for i, t in enumerate(TITLES):
        legible = t not in ("Book Number 21",)  # one illegible spine
        rows.append({"shelf": "A1" if i < 12 else "A2", "position": i % 12, "legible": "y" if legible else "n",
                     "title": t, "author": "", "notes": "",
                     "spine_height_cm": 20.0 if i < n_measured else "", "spine_thickness_cm": 2.0 if i < n_measured else ""})
    with (folder / "books.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with (folder / "prices.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["title", "source_type", "url", "retrieved_at", "replacement_cost", "used_value"])
        w.writeheader()
        for t in TITLES[:n_prices]:
            w.writerow({"title": t, "source_type": "Google Shopping (new)", "url": "https://x", "retrieved_at": "2026-11-28",
                        "replacement_cost": 20.0, "used_value": ""})
    with (folder / "items.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["category", "description", "w_cm", "h_cm", "d_cm"])
        w.writeheader()
        for c in items or ["lamp", "lamp", "rug", "shelving", "electronics"]:
            w.writerow({"category": c, "description": "", "w_cm": "", "h_cm": "", "d_cm": ""})
    (folder / "room.json").write_text(json.dumps({"length_m": 4, "width_m": 3, "height_m": 2.5, "floor_area_m2": 12.0,
                                                  "wall_area_m2": 30.0, "shelved_wall_area_m2": 3.0}))


def _good_packet(**room):
    books = []
    for i, t in enumerate(TITLES):
        books.append({"id": f"b{i}", "shelf": "A1" if i < 12 else "A2", "position": i % 12,
                      "frame_ref": "frames/1.jpg", "status": "identified", "title": t, "id_confidence": 0.9,
                      "spine_height_cm": 21.0, "spine_thickness_cm": 2.1,
                      "replacement_cost": {"amount": 22.0, **SRC}})
    items = [{"id": f"i{k}", "category": c, "frame_ref": "frames/2.jpg", "status": "range"}
             for k, c in enumerate(["lamp", "lamp", "rug", "shelving", "electronics"])]
    room = {"floor_area_m2": 12.5, "wall_area_m2": 32.0} | room
    return ClaimPacket(sweep=SWEEP | {"packet_ready_s": 120}, books=books, items=items, room=room)


def _by_name(results):
    return {r.measure: r for r in results}


def test_normalise_title():
    assert normalise_title("The Hobbit: or There and Back Again") == "hobbit"
    assert normalise_title("Sapiens!") == "sapiens"


def test_match_is_one_to_one():
    assert match_titles(["Sapiens", "Sapiens"], ["Sapiens"]) == {0: 0}


def test_all_pass_on_good_packet(tmp_path):
    _write_gt(tmp_path)
    res = _by_name(score_packet(_good_packet(), load_ground_truth(tmp_path)))
    assert {r.status for r in res.values()} == {"PASS"}, {k: (r.status, r.measured) for k, r in res.items()}
    assert res["Title identification"].measured.startswith("23/23")  # illegible one read anyway: counts, not penalised


def test_wrong_and_duplicate_titles_count_as_confidently_wrong(tmp_path):
    _write_gt(tmp_path)
    p = _good_packet()
    p.books[0].title = "Totally Different Novel"
    p.books[1].title = "Sapiens"  # duplicate claim of a book already matched by b22
    r = _by_name(score_packet(p, load_ground_truth(tmp_path)))["Title identification"]
    assert r.status == "FAIL"
    assert "2 confidently wrong" in r.measured


def test_spines_and_prices_outside_bar_fail(tmp_path):
    _write_gt(tmp_path)
    p = _good_packet()
    for b in p.books:
        b.spine_thickness_cm = 3.0  # 50% off
        b.replacement_cost.amount = 40.0  # 100% off
    res = _by_name(score_packet(p, load_ground_truth(tmp_path)))
    assert res["Spine dimensions"].status == "FAIL"
    assert res["Book prices"].status == "FAIL"


def test_unidentified_book_measured_via_shelf_position(tmp_path):
    _write_gt(tmp_path)
    p = _good_packet()
    b = p.books[3]
    p.books[3] = b.model_copy(update={"status": "unidentified", "title": "", "replacement_cost": {}})
    res = _by_name(score_packet(p, load_ground_truth(tmp_path)))
    assert "0 missing" in res["Spine dimensions"].measured


def test_small_samples_are_incomplete_not_pass(tmp_path):
    _write_gt(tmp_path, n_measured=5, n_prices=3)
    res = _by_name(score_packet(_good_packet(), load_ground_truth(tmp_path)))
    assert res["Spine dimensions"].status == "INCOMPLETE"
    assert res["Book prices"].status == "INCOMPLETE"


def test_blank_room_figure_fails_and_missing_items_fail(tmp_path):
    _write_gt(tmp_path, items=["lamp", "lamp", "rug", "shelving", "electronics", "framed_art", "rug", "decor"])
    p = _good_packet(floor_area_m2=None)
    res = _by_name(score_packet(p, load_ground_truth(tmp_path)))
    assert res["Floor area"].status == "FAIL"
    assert res["Non-book items"].measured.startswith("5/8")


def test_cli_exit_code_and_json(tmp_path, capsys):
    _write_gt(tmp_path)
    pk = tmp_path / "packet.json"
    pk.write_text(_good_packet().model_dump_json())
    out = tmp_path / "results.json"
    assert main([str(pk), str(tmp_path), "--json", str(out)]) == 0
    assert len(json.loads(out.read_text())) == 8
    assert "PASS" in capsys.readouterr().out
