"""Totals are computed here, in code, from the line items. Never by a language model.

Rules:
- Book money totals include only books whose price amount is present.
- Item totals include only items with a low/high range present.
- ``excluded_from_totals`` counts lines (books + items) that contribute no money:
  unidentified, needs_appraisal, or no price found.
- ``shelf_run_m`` sums measured spine thickness; books without a thickness add nothing
  and are reported in the review queue by the measurement stage.
"""

from __future__ import annotations

from .schema import Book, ClaimPacket, Item, Totals


def _r(x: float) -> float:
    return round(x, 2)


def _book_contributes(book: Book) -> bool:
    return book.replacement_cost.amount is not None or book.used_value.amount is not None


def _item_contributes(item: Item) -> bool:
    return item.replacement_cost.low is not None


def compute_totals(books: list[Book], items: list[Item]) -> Totals:
    return Totals(
        book_count=len(books),
        books_identified=sum(b.status == "identified" for b in books),
        books_unidentified=sum(b.status == "unidentified" for b in books),
        shelf_run_m=round(sum(b.spine_thickness_cm or 0 for b in books) / 100, 3),
        books_replacement_cost=_r(sum(b.replacement_cost.amount or 0 for b in books)),
        books_used_value=_r(sum(b.used_value.amount or 0 for b in books)),
        items_replacement_cost_low=_r(sum(i.replacement_cost.low or 0 for i in items)),
        items_replacement_cost_high=_r(sum(i.replacement_cost.high or 0 for i in items)),
        excluded_from_totals=sum(not _book_contributes(b) for b in books)
        + sum(not _item_contributes(i) for i in items),
    )


def with_computed_totals(packet: ClaimPacket) -> ClaimPacket:
    """Return a copy of the packet whose totals are recomputed from its lines."""
    return packet.model_copy(update={"totals": compute_totals(packet.books, packet.items)})
