"""Build the books section of a claim packet from the identification stage output.

Prices, items and room come from later stages; until then this produces a partial packet
that the ground-truth scorer can already grade for book count and titles.
"""

from __future__ import annotations

import json
from pathlib import Path

from .schema import Book, ClaimPacket, ReviewEntry, Sweep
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


def partial_packet(sweep_dir: Path) -> ClaimPacket:
    sweep = json.loads((sweep_dir / "sweep.json").read_text())
    books, review = books_from_identify(sweep_dir / "identify" / "books.json")
    packet = ClaimPacket(
        sweep=Sweep(id=sweep["id"], captured_at=sweep["captured_at"], device=sweep.get("device", ""),
                    duration_s=sweep.get("duration_s") or 0, country=sweep["country"], currency=sweep["currency"]),
        books=books, review_queue=review,
    )
    return with_computed_totals(packet)
