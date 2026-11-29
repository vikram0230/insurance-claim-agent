"""Stage 5a: price identified books in the policyholder's market (code decides every number).

For each identified book:
- replacement cost = robust median of NEW offers that pass ``offer_matches`` in the local
  market; the sourced offer closest to that median is cited (seller, URL, retrieval time).
- used value = robust median of second-hand offers, condition assumed "good (median of
  pre-owned listings)".
- no local offer: use the fallback market, convert with a dated ECB rate, mark converted.
- no offer anywhere: amounts stay empty; the line is excluded from totals and reviewed.
Prices never come from a language model.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Optional

from .fx import FX
from .serp import Offer, Serp, drop_collector_listings, offer_matches, robust_median

FALLBACK_MARKET = {"US": ("GB", "GBP")}
DEFAULT_FALLBACK = ("US", "USD")


@dataclass
class PricePoint:
    amount: Optional[float] = None
    source: str = ""
    url: str = ""
    retrieved_at: str = ""
    converted: bool = False
    original_amount: Optional[float] = None
    original_currency: str = ""
    fx_rate: Optional[float] = None
    fx_date: str = ""
    fx_source: str = ""
    offers_used: int = 0
    condition_assumed: str = ""


@dataclass
class BookPrice:
    replacement: PricePoint = field(default_factory=PricePoint)
    used: PricePoint = field(default_factory=PricePoint)
    queries: list[str] = field(default_factory=list)
    offers_seen: int = 0
    offers_rejected: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


MIN_OFFERS = 2
# Replacement cost = buying a new copy from a retailer. Marketplace/auction listings marked
# "new" (Whatnot $4.00, eBay $9.99 for Sapiens in the final phone sweep) are not that; they
# still count towards used value.
MARKETPLACE = re.compile(r"ebay|whatnot|mercari|poshmark|facebook|offerup|depop|biblio|abebooks|alibris|"
                         r"thriftbooks|half price|pangobooks|amazon\.\w+ ?- ?seller|seller", re.IGNORECASE)


def queries_for(title: str, author: str) -> list[str]:
    """Query wordings, most specific first. Short queries ("Hooked Eyal book") returned
    unrelated books from Google Shopping; the full title with the author's full name works
    better, so it is tried first and shorter forms only if too few offers match."""
    # Measured (sweep 20261129-002307): "Hooked Nir Eyal", "Ultralearning Scott Young" and
    # "Sapiens A Brief History of Humankind Yuval Noah Harari paperback" returned the book;
    # wordings with a colon or ending in "book" returned unrelated mysteries and gift books.
    main, _, sub = title.partition(":")
    main, sub = main.strip(), sub.strip().rstrip("!.")
    first_author = author.split(",")[0].strip()
    out = [f"{main} {first_author}", f"{main} {sub} {first_author}" if sub else "", f"{main} {first_author} paperback"]
    return [q.strip() for q in dict.fromkeys(out) if q.strip()]


def _point(offers: list[Offer], target_currency: str, fx: FX, condition: str = "") -> PricePoint:
    if not offers:
        return PricePoint()
    prices = drop_collector_listings([o.price for o in offers])   # collector/first editions out
    offers = [o for o in offers if o.price in prices]
    med = robust_median(prices)
    cite = min(offers, key=lambda o: abs(o.price - med))
    p = PricePoint(amount=round(med, 2), source=f"{cite.source} via Google Shopping (SerpAPI); median of {len(offers)} offers",
                   url=cite.url, retrieved_at=cite.retrieved_at, offers_used=len(offers), condition_assumed=condition)
    cur = cite.currency
    if cur != target_currency:
        rate = fx.rate(cur, target_currency)
        p.converted, p.original_amount, p.original_currency = True, p.amount, cur
        p.amount = round(p.amount * rate.rate, 2)
        p.fx_rate, p.fx_date, p.fx_source = rate.rate, rate.date, f"Frankfurter (ECB) {rate.url}"
    return p


def _accepted(offers: list[Offer], title: str, author: str, currency: str, result: BookPrice) -> list[Offer]:
    keep = []
    for o in offers:
        ok, why = offer_matches(o, title, author)
        if ok and o.currency != currency:
            ok, why = False, f"currency {o.currency}"
        if ok:
            keep.append(o)
        else:
            key = why.split(" (")[0].split("'")[0].strip()
            result.offers_rejected[key] = result.offers_rejected.get(key, 0) + 1
    return keep


def price_book(title: str, author: str, country: str, currency: str, serp: Serp, fx: FX) -> BookPrice:
    result = BookPrice()
    markets = [(country, currency), FALLBACK_MARKET.get(country.upper(), DEFAULT_FALLBACK)]
    new_pts, used_pts = None, None
    for i, (mkt, cur) in enumerate(markets):
        new, used = [], []
        for q in queries_for(title, author):
            offers = serp.shopping(q, mkt, cur)
            result.queries.append(f"{q} [{mkt}]")
            result.offers_seen += len(offers)
            ok = _accepted(offers, title, author, cur, result)
            seen = {(o.source, o.price, o.title) for o in new + used}
            ok = [o for o in ok if (o.source, o.price, o.title) not in seen]
            new += [o for o in ok if not o.used and not MARKETPLACE.search(o.source)]
            used += [o for o in ok if o.used]
            if len(new) >= MIN_OFFERS:
                break
        # A replacement price needs at least two matching new offers: a single listing set
        # Ikigai at $2.68 in the final phone sweep.
        if new_pts is None and len(new) >= MIN_OFFERS:
            new_pts = _point(new, currency, fx)
            if i:
                result.notes.append(f"no matching new offer in {country}; replacement converted from {mkt}")
        if used_pts is None and used:
            used_pts = _point(used, currency, fx, condition="good (median of pre-owned listings)")
            if i:
                result.notes.append(f"no matching used offer in {country}; used value converted from {mkt}")
        if new_pts and used_pts:
            break
    result.replacement = new_pts or PricePoint()
    result.used = used_pts or PricePoint()
    if not new_pts:
        result.notes.append("no matching new offer in any market searched")
    if not used_pts:
        result.notes.append("no matching used offer in any market searched")
    return result
