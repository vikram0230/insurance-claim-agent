"""Pydantic models for claim_packet.json.

Field names follow the output contract in the brief exactly; extra fields are allowed
on top. Unknown values are ``None`` (serialised as ``null``): an empty field is correct
when the system does not know, and a filled field without evidence is a defect.

The validators here enforce the evidence rules that can be checked from the packet
alone. Checks that need the filesystem (does ``frame_ref`` open?) live in the builder.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

BookStatus = Literal["identified", "unidentified", "needs_appraisal"]
# "unpriced" is an addition to the brief's enum: an item was found but no matching offer
# exists. It carries no amount, is excluded from totals and goes to the review queue.
ItemStatus = Literal["priced", "range", "needs_appraisal", "unpriced"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow", validate_assignment=True)


class Sweep(_Model):
    id: str
    captured_at: str
    device: str = ""
    duration_s: float = Field(ge=0)
    country: str = Field(min_length=2, max_length=2, description="ISO 3166-1 alpha-2")
    currency: str = Field(min_length=3, max_length=3, description="ISO 4217")


class Room(_Model):
    length_m: Optional[float] = Field(default=None, gt=0)
    width_m: Optional[float] = Field(default=None, gt=0)
    height_m: Optional[float] = Field(default=None, gt=0)
    floor_area_m2: Optional[float] = Field(default=None, gt=0)
    wall_area_m2: Optional[float] = Field(default=None, gt=0)
    shelved_wall_area_m2: Optional[float] = Field(default=None, ge=0)
    scale_method: str = ""
    confidence: float = Field(default=0, ge=0, le=1)


class BookPrice(_Model):
    """A sourced price. ``amount`` requires ``source``, ``url`` and ``retrieved_at``."""

    amount: Optional[float] = Field(default=None, ge=0)
    source: str = ""
    url: str = ""
    retrieved_at: str = ""
    converted: bool = False

    @model_validator(mode="after")
    def _sourced(self):
        if self.amount is not None and not (self.source and self.url and self.retrieved_at):
            raise ValueError("a price amount needs source, url and retrieved_at")
        if self.amount is not None and self.converted:
            extra = self.model_extra or {}
            if not (extra.get("original_amount") is not None and extra.get("original_currency") and extra.get("fx_rate")):
                raise ValueError("a converted price needs original_amount, original_currency and fx_rate")
        return self


class ReplacementCost(BookPrice):
    pass


class UsedValue(BookPrice):
    condition_assumed: str = ""

    @model_validator(mode="after")
    def _condition(self):
        if self.amount is not None and not self.condition_assumed:
            raise ValueError("a used value needs condition_assumed")
        return self


class Book(_Model):
    id: str
    shelf: str
    position: int = Field(ge=0)
    frame_ref: str = Field(min_length=1)
    status: BookStatus
    title: str = ""
    author: str = ""
    edition: str = ""
    isbn: str = ""
    spine_height_cm: Optional[float] = Field(default=None, gt=0)
    spine_thickness_cm: Optional[float] = Field(default=None, gt=0)
    id_confidence: float = Field(default=0, ge=0, le=1)
    replacement_cost: ReplacementCost = Field(default_factory=ReplacementCost)
    used_value: UsedValue = Field(default_factory=UsedValue)

    @model_validator(mode="after")
    def _evidence_rules(self):
        if self.status == "unidentified" and (self.title or self.author or self.isbn):
            raise ValueError("an unidentified book must not carry a guessed title, author or ISBN")
        if self.status == "identified" and not self.title:
            raise ValueError("an identified book needs a title")
        if self.status != "identified" and (
            self.replacement_cost.amount is not None or self.used_value.amount is not None
        ):
            raise ValueError("only identified books are auto-priced")
        return self


class ItemPrice(_Model):
    low: Optional[float] = Field(default=None, ge=0)
    high: Optional[float] = Field(default=None, ge=0)
    source: str = ""
    url: str = ""
    retrieved_at: str = ""

    @model_validator(mode="after")
    def _sourced(self):
        if (self.low is None) != (self.high is None):
            raise ValueError("low and high are set together")
        if self.low is not None:
            if self.low > self.high:
                raise ValueError("low must not exceed high")
            if not (self.source and self.url and self.retrieved_at):
                raise ValueError("an item price needs source, url and retrieved_at")
        return self


class Dimensions(_Model):
    w: Optional[float] = Field(default=None, gt=0)
    h: Optional[float] = Field(default=None, gt=0)
    d: Optional[float] = Field(default=None, gt=0)


class Item(_Model):
    id: str
    category: str
    description: str = ""
    brand_model: str = ""
    frame_ref: str = Field(min_length=1)
    dimensions_cm: Dimensions = Field(default_factory=Dimensions)
    status: ItemStatus
    replacement_cost: ItemPrice = Field(default_factory=ItemPrice)
    confidence: float = Field(default=0, ge=0, le=1)

    @model_validator(mode="after")
    def _status_rules(self):
        price = self.replacement_cost
        if self.status == "needs_appraisal" and price.low is not None:
            raise ValueError("items needing appraisal are not auto-priced")
        if self.status == "priced" and price.low is not None and price.low != price.high:
            raise ValueError("a 'priced' item has a single figure (low == high); use 'range'")
        return self


class Totals(_Model):
    book_count: int = 0
    books_identified: int = 0
    books_unidentified: int = 0
    shelf_run_m: float = 0
    books_replacement_cost: float = 0
    books_used_value: float = 0
    items_replacement_cost_low: float = 0
    items_replacement_cost_high: float = 0
    excluded_from_totals: int = 0


class ReviewEntry(_Model):
    ref_id: str
    reason: str = Field(min_length=1)


class ClaimPacket(_Model):
    sweep: Sweep
    room: Room = Field(default_factory=Room)
    books: list[Book] = Field(default_factory=list)
    items: list[Item] = Field(default_factory=list)
    totals: Totals = Field(default_factory=Totals)
    review_queue: list[ReviewEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [b.id for b in self.books] + [i.id for i in self.items]
        dupes = {x for x in ids if ids.count(x) > 1}
        if dupes:
            raise ValueError(f"duplicate line ids: {sorted(dupes)}")
        known = set(ids) | {"room", "sweep"}
        unknown = [r.ref_id for r in self.review_queue if r.ref_id not in known]
        if unknown:
            raise ValueError(f"review_queue refers to unknown ids: {unknown}")
        return self
