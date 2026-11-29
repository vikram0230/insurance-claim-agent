"""Stage 5d: price non-book items at local replacement cost (code decides every number).

- Brand/model legible -> ``priced``: robust median of matching new offers (low == high).
- Brand unknown -> ``range``: lower and upper quartile of matching new offers for the
  description, each end citing the offer it came from.
- Art / portraits -> ``needs_appraisal`` unless the policyholder said it is a print.
- No matching offer -> no amount; excluded from totals and sent to review.
An offer must name the item's head noun (chair, lamp, heater...) and must not be a part or
accessory for it.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Optional

from .appraisal import art_status
from .fx import FX
from .serp import Offer, Serp, drop_collector_listings

ACCESSORY = re.compile(r"\b(replacement|cover|slipcover|cushion|part|parts|filter|filters|bulb|bulbs|cable|charger|"
                       r"sleeve|bag|backpack|keyboard|mouse|dock|adapter|hub|screen protector|arm|riser|tray|"
                       r"case|skin|sticker|decal|mount|bracket|caster|casters|wheel|wheels|leg|legs|knob|manual|"
                       r"protector|refill|cartridge|pad|repair|kit|for (?:a|an|the)?\s?\w+)\b", re.IGNORECASE)
HEAD_SYNONYMS = {"cart": {"cart", "drawers", "drawer", "storage"}, "unit": {"shelf", "shelving", "bookcase", "bookshelf", "rack"},
                 "cabinet": {"wardrobe", "cabinet", "armoire", "closet"}, "mattress": {"bed", "mattress"},
                 "sign": {"sign"}, "container": {"jar", "container", "vase"}, "pitcher": {"pitcher", "filter"},
                 "box": {"box", "shrine"}, "light": {"lamp", "light"}}
WIDE_RANGE = 3.0


@dataclass
class ItemPrice:
    status: str                          # priced | range | needs_appraisal | unpriced
    low: Optional[float] = None
    high: Optional[float] = None
    source: str = ""
    url: str = ""
    retrieved_at: str = ""
    low_offer: dict = field(default_factory=dict)
    high_offer: dict = field(default_factory=dict)
    query: str = ""
    offers_seen: int = 0
    offers_used: int = 0
    converted: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# Item types, most specific first. The head noun is the first of these in the description;
# taking the description's last word failed ("desk with black metal legs" -> "legs",
# "steam iron in retail box" -> "box").
ITEM_NOUNS = ["office chair", "armchair", "humidifier", "heater", "iron", "pitcher", "wardrobe", "cabinet", "bookcase",
              "shelving", "shelf", "cart", "desk", "table", "bed", "sofa", "chair", "lamp", "rug", "mat", "monitor",
              "laptop", "speaker", "headphones", "controller", "television", "tv", "clock", "figurine", "vase", "mirror",
              "sign", "calendar", "jar", "container", "shrine", "kettle", "fan", "printer"]


def head_nouns(description: str) -> set[str]:
    d = description.lower()
    head = next((n for n in ITEM_NOUNS if re.search(rf"\b{re.escape(n)}s?\b", d)), "")
    if not head:
        words = re.findall(r"[a-z]+", d)
        head = words[-1] if words else ""
    nouns = {head} | HEAD_SYNONYMS.get(head, set())
    if head == "office chair":
        nouns |= {"office chair", "desk chair", "task chair", "ergonomic chair"}
    if head in ("shelving", "shelf"):
        nouns |= HEAD_SYNONYMS["unit"]
    return {n for n in nouns if n}


def query_for(item: dict) -> str:
    desc = re.sub(r"\b(in (its )?retail box|in box|boxed)\b", "", item["description"], flags=re.IGNORECASE).strip()
    brand = item.get("brand_model", "").strip()
    if brand and brand.lower() not in desc.lower():
        return f"{brand} {desc}"
    return desc


def _offer_ok(o: Offer, nouns: set[str], currency: str) -> bool:
    t = o.title.lower()
    return (not o.used and o.currency == currency and any(re.search(rf"\b{re.escape(n)}s?\b", t) for n in nouns)
            and not ACCESSORY.search(o.title))


def _cite(o: Offer) -> dict:
    return {"price": o.price, "source": o.source, "title": o.title[:120], "url": o.url, "retrieved_at": o.retrieved_at}


def price_item(item: dict, country: str, currency: str, serp: Serp, fx: FX, facts: list[dict]) -> ItemPrice:
    if item["category"] == "framed_art":
        status, why = art_status(item["description"], facts)
        if status == "needs_appraisal":
            return ItemPrice("needs_appraisal", notes=[why])
    q = query_for(item)
    offers = serp.shopping(q, country, currency)
    nouns = head_nouns(item["description"])
    ok = [o for o in offers if _offer_ok(o, nouns, currency)]
    res = ItemPrice("unpriced", query=f"{q} [{country}]", offers_seen=len(offers))
    prices = sorted(drop_collector_listings([o.price for o in ok]))
    ok = sorted([o for o in ok if o.price in prices], key=lambda o: o.price)
    res.offers_used = len(ok)
    if not ok:
        res.notes.append("no matching new offer found")
        return res
    branded = bool(item.get("brand_model"))
    if branded:
        mid = ok[len(ok) // 2]
        res.status, res.low, res.high = "priced", mid.price, mid.price
        res.source = f"{mid.source} via Google Shopping (SerpAPI); median of {len(ok)} matching offers"
        res.url, res.retrieved_at = mid.url, mid.retrieved_at
        res.low_offer = res.high_offer = _cite(mid)
    else:
        lo, hi = ok[(len(ok) - 1) // 4], ok[(3 * (len(ok) - 1)) // 4]
        mid = ok[len(ok) // 2]
        res.status, res.low, res.high = "range", lo.price, hi.price
        res.source = f"Google Shopping (SerpAPI): interquartile range of {len(ok)} matching new offers; brand/model not legible"
        res.url, res.retrieved_at = mid.url, mid.retrieved_at
        res.low_offer, res.high_offer = _cite(lo), _cite(hi)
        if hi.price > WIDE_RANGE * lo.price:
            res.notes.append(f"wide range ({lo.price:.0f}-{hi.price:.0f}): brand/model needed for a tighter price")
    if len(ok) < 3:
        res.notes.append(f"only {len(ok)} matching offer(s)")
    return res
