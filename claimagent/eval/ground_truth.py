"""Load hand-collected ground truth from a folder of CSV files and one JSON file.

Layout (see ground_truth/README.md for how to fill it in):

    books.csv   one row per physical book on the shelves, legible or not
    prices.csv  hand-checked prices for a sample of identified books (15 for the pass bar)
    items.csv   one row per non-book item in the room
    room.json   tape measurements of the room

Every number here comes from a person with a tape measure or a browser, never a model.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def _blank_to_none(v):
    return None if isinstance(v, str) and not v.strip() else v


class GTBook(BaseModel):
    shelf: str
    position: int = Field(ge=0)
    legible: bool
    title: str = ""
    author: str = ""
    spine_height_cm: Optional[float] = Field(default=None, gt=0)
    spine_thickness_cm: Optional[float] = Field(default=None, gt=0)
    notes: str = ""

    _blanks = field_validator("spine_height_cm", "spine_thickness_cm", mode="before")(_blank_to_none)

    @field_validator("legible", mode="before")
    @classmethod
    def _yes_no(cls, v):
        if isinstance(v, str):
            s = v.strip().lower()
            if s in {"y", "yes", "true", "1"}:
                return True
            if s in {"n", "no", "false", "0"}:
                return False
            raise ValueError(f"legible must be y or n, got {v!r}")
        return v

    @property
    def measured(self) -> bool:
        return self.spine_height_cm is not None and self.spine_thickness_cm is not None


class GTPrice(BaseModel):
    title: str
    source_type: str
    url: str
    retrieved_at: str
    replacement_cost: Optional[float] = Field(default=None, ge=0)
    used_value: Optional[float] = Field(default=None, ge=0)

    _blanks = field_validator("replacement_cost", "used_value", mode="before")(_blank_to_none)


class GTItem(BaseModel):
    category: str
    description: str = ""
    w_cm: Optional[float] = None
    h_cm: Optional[float] = None
    d_cm: Optional[float] = None

    _blanks = field_validator("w_cm", "h_cm", "d_cm", mode="before")(_blank_to_none)


class GTRoom(BaseModel):
    """Tape measurements. Anything not yet measured stays null and scores as INCOMPLETE."""

    length_m: Optional[float] = Field(default=None, gt=0)
    width_m: Optional[float] = Field(default=None, gt=0)
    height_m: Optional[float] = Field(default=None, gt=0)
    floor_area_m2: Optional[float] = Field(default=None, gt=0)
    wall_area_m2: Optional[float] = Field(default=None, gt=0, description="Gross wall area minus doors and windows")
    shelved_wall_area_m2: Optional[float] = Field(default=None, ge=0)
    windows: Optional[int] = Field(default=None, ge=0)
    doors: Optional[int] = Field(default=None, ge=0)
    shape_notes: str = ""


class GroundTruth(BaseModel):
    books: list[GTBook]
    prices: list[GTPrice] = []
    items: list[GTItem] = []
    room: Optional[GTRoom] = None

    @property
    def book_count(self) -> int:
        return len(self.books)

    @property
    def legible_books(self) -> list[GTBook]:
        return [b for b in self.books if b.legible and b.title]


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if any((v or "").strip() for v in r.values())]
    return rows


def load_ground_truth(folder: str | Path) -> GroundTruth:
    folder = Path(folder)
    books_csv = folder / "books.csv"
    if not books_csv.exists():
        raise FileNotFoundError(f"{books_csv} is required")
    room_json = folder / "room.json"
    return GroundTruth(
        books=[GTBook(**r) for r in _read_csv(books_csv)],
        prices=[GTPrice(**r) for r in _read_csv(folder / "prices.csv")],
        items=[GTItem(**r) for r in _read_csv(folder / "items.csv")],
        room=GTRoom(**json.loads(room_json.read_text())) if room_json.exists() else None,
    )
