"""Build the books section of a claim packet from the identification stage output.

Prices, items and room come from later stages; until then this produces a partial packet
that the ground-truth scorer can already grade for book count and titles.
"""

from __future__ import annotations

import json
from pathlib import Path

from .schema import Book, ClaimPacket, ReviewEntry, Room, Sweep
from .totals import with_computed_totals


def books_from_identify(books_json: Path) -> tuple[list[Book], list[ReviewEntry]]:
    books, review = [], []
    for r in json.loads(Path(books_json).read_text()):
        identified = r["status"] == "identified"
        books.append(Book(
            id=r["id"], shelf=r["shelf"], position=r["position"], frame_ref=r["frame_ref"],
            status="identified" if identified else "unidentified",
            title=r["title"] if identified else "", author=r["author"] if identified else "",
            edition=r["edition"] if identified else "", isbn=r["isbn"] if identified else "",
            id_confidence=r["id_confidence"],
            evidence={"frame_refs": r["frame_refs"], "reads": r["reads"], "match": r["match"]},
        ))
        if not identified:
            review.append(ReviewEntry(ref_id=r["id"], reason=f"Unidentified book: {r['match']['reason']}"))
    return books, review


def apply_measurements(sweep_dir: Path, books: list[Book], review: list[ReviewEntry]) -> Room:
    """Fill spine sizes and the room from the measurement stage outputs, if present."""
    spines_path, room_path = sweep_dir / "measure" / "spines.json", sweep_dir / "measure" / "room.json"
    if spines_path.exists():
        by_id = {s["id"]: s for s in json.loads(spines_path.read_text())["spines"]}
        for b in books:
            s = by_id.get(b.id)
            if s and s["height_cm"] and s["thickness_cm"]:
                b.spine_height_cm, b.spine_thickness_cm = s["height_cm"], s["thickness_cm"]
            else:
                review.append(ReviewEntry(ref_id=b.id, reason="Spine not measured: no LiDAR depth in any frame that saw it"))
    if not room_path.exists():
        review.append(ReviewEntry(ref_id="room", reason="Room not measured: no measurement stage output"))
        return Room()
    r = json.loads(room_path.read_text())
    if "error" in r:
        review.append(ReviewEntry(ref_id="room", reason=f"Room not measured: {r['error']}"))
        return Room()
    room = Room(length_m=r["length_m"], width_m=r["width_m"], height_m=r["height_m"],
                floor_area_m2=r["floor_area_m2"], wall_area_m2=r["wall_area_m2"],
                shelved_wall_area_m2=r["shelved_wall_area_m2"], scale_method=r["scale_method"],
                confidence=r["confidence"], floor_area_ft2=r["floor_area_ft2"], wall_area_ft2=r["wall_area_ft2"],
                shelved_wall_area_ft2=r["shelved_wall_area_ft2"], shape=r["shape"],
                wall_area_definition="gross: sum of wall width x height; doors and windows not subtracted",
                wall_area_net_of_openings_m2=r["wall_area_net_of_openings_m2"],
                doors=r["doors"], windows=r["windows"], evidence="room_capture.json")
    if r["confidence"] < 0.7:
        review.append(ReviewEntry(ref_id="room", reason=f"RoomPlan confidence {r['confidence']} below 0.7"))
    return room


def partial_packet(sweep_dir: Path) -> ClaimPacket:
    sweep = json.loads((sweep_dir / "sweep.json").read_text())
    books, review = books_from_identify(sweep_dir / "identify" / "books.json")
    room = apply_measurements(sweep_dir, books, review)
    packet = ClaimPacket(
        sweep=Sweep(id=sweep["id"], captured_at=sweep["captured_at"], device=sweep.get("device", ""),
                    duration_s=sweep.get("duration_s") or 0, country=sweep["country"], currency=sweep["currency"]),
        room=room, books=books, review_queue=review,
    )
    return with_computed_totals(packet)
