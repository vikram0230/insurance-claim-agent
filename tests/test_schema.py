import pytest
from pydantic import ValidationError

from claimagent.packet.schema import Book, ClaimPacket, Item
from claimagent.packet.totals import compute_totals, with_computed_totals

SRC = {"source": "Google Shopping via SerpAPI", "url": "https://example.com/p", "retrieved_at": "2026-11-28T10:00:00Z"}
SWEEP = {"id": "s1", "captured_at": "2026-11-28T10:00:00Z", "duration_s": 150, "country": "US", "currency": "USD"}


def book(**kw):
    base = {"id": "b1", "shelf": "A1", "position": 0, "frame_ref": "frames/0001.jpg", "status": "identified", "title": "Dune"}
    return Book(**(base | kw))


def item(**kw):
    base = {"id": "i1", "category": "lamp", "frame_ref": "frames/0100.jpg", "status": "range"}
    return Item(**(base | kw))


def test_empty_packet_validates_and_dumps_contract_keys():
    packet = ClaimPacket(sweep=SWEEP)
    data = packet.model_dump()
    assert set(data) == {"sweep", "room", "books", "items", "totals", "review_queue"}
    assert data["room"]["floor_area_m2"] is None  # unknown stays empty, not 0


def test_unidentified_book_cannot_carry_guessed_title():
    with pytest.raises(ValidationError, match="guessed"):
        book(status="unidentified", title="Probably Dune")


def test_price_without_source_is_rejected():
    with pytest.raises(ValidationError, match="source"):
        book(replacement_cost={"amount": 12.0})


def test_used_value_needs_condition():
    with pytest.raises(ValidationError, match="condition"):
        book(used_value={"amount": 5.0, **SRC})


def test_appraisal_lines_are_not_auto_priced():
    with pytest.raises(ValidationError):
        book(status="needs_appraisal", replacement_cost={"amount": 900.0, **SRC})
    with pytest.raises(ValidationError):
        item(category="framed_art", status="needs_appraisal", replacement_cost={"low": 50, "high": 80, **SRC})


def test_frame_ref_required():
    with pytest.raises(ValidationError):
        book(frame_ref="")


def test_review_queue_must_reference_real_lines():
    with pytest.raises(ValidationError, match="unknown ids"):
        ClaimPacket(sweep=SWEEP, books=[book()], review_queue=[{"ref_id": "nope", "reason": "x"}])


def test_totals_are_computed_from_lines():
    books = [
        book(id="b1", spine_thickness_cm=3.0, replacement_cost={"amount": 18.99, **SRC},
             used_value={"amount": 7.5, "condition_assumed": "good", **SRC}),
        book(id="b2", spine_thickness_cm=2.5, replacement_cost={"amount": 10.01, **SRC}),
        book(id="b3", status="unidentified", title="", spine_thickness_cm=1.5),
        book(id="b4", status="needs_appraisal", title="Signed first edition"),
    ]
    items = [
        item(id="i1", replacement_cost={"low": 40, "high": 90, **SRC}),
        item(id="i2", status="priced", replacement_cost={"low": 199, "high": 199, **SRC}),
        item(id="i3", category="framed_art", status="needs_appraisal"),
    ]
    t = compute_totals(books, items)
    assert (t.book_count, t.books_identified, t.books_unidentified) == (4, 2, 1)
    assert t.shelf_run_m == 0.07
    assert t.books_replacement_cost == 29.0
    assert t.books_used_value == 7.5
    assert (t.items_replacement_cost_low, t.items_replacement_cost_high) == (239, 289)
    assert t.excluded_from_totals == 3  # b3, b4, i3

    packet = with_computed_totals(ClaimPacket(sweep=SWEEP, books=books, items=items, totals={"book_count": 999}))
    assert packet.totals.book_count == 4


def test_converted_price_must_show_original_amount_and_rate():
    with pytest.raises(ValidationError, match="converted"):
        book(used_value={"amount": 22.31, "condition_assumed": "good", "converted": True, "fx_rate": 1.3122, **SRC})
    ok = book(used_value={"amount": 22.31, "condition_assumed": "good", "converted": True, "original_amount": 17.0,
                          "original_currency": "GBP", "fx_rate": 1.3122, "fx_date": "2026-11-27", **SRC})
    assert ok.used_value.model_extra["original_amount"] == 17.0
