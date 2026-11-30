"""SerpAPI Google Shopping client and the offer filter (pure code).

Lessons from hand-checking prices (ground_truth/SOURCES.md): Google Shopping results for
books are noisy, with ebooks, audiobooks, summaries, bulk "25+ copies" packs, foreign-language
editions and signed copies mixed in, and some queries return unrelated items entirely. So
every offer must pass ``offer_matches`` before it can become a price.

Every response is cached on disk with its URL (key redacted) and retrieval time; the cache
doubles as the evidence trail an adjuster can re-open.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

from claimagent.cache import is_fresh
from claimagent.eval.match import normalise_title

ENDPOINT = "https://serpapi.com/search.json"
GL = {"US": "us", "GB": "uk", "UK": "uk", "IN": "in", "CA": "ca", "AU": "au", "DE": "de", "FR": "fr"}
CURRENCY_SYMBOL = {"$": "USD", "£": "GBP", "€": "EUR", "₹": "INR", "C$": "CAD", "A$": "AUD", "CA$": "CAD", "AU$": "AUD"}

# Offers that are not a physical copy of the same book.
REJECT_WORDS = re.compile(
    r"\b(e-?book|kindle|nook|audio ?book|audible|audio cd|mp3|summary|summaries|workbook|study guide|"
    r"\d+\+? copies|bulk|lot of|set of|books? set|collection|box ?set|bundle|signed|autographed|"
    r"spanish|french|german|italian|portuguese|korean|chinese|japanese|hindi|farsi|arabic|russian|"
    r"edici[oó]n|ausgabe|[ée]dition fran|em portugu[eê]s|poster|t-?shirt|mug|journal|planner|notebook|"
    r"cliffs ?notes|sparknotes|large print|braille)\b", re.IGNORECASE)
REJECT_SOURCES = re.compile(r"audible|audiobooks\.com|google play|vitalsource|chirp|libro\.fm|kobo|scribd|redbubble|etsy|"
                            r"elevenreader|everand|storytel|speechify|blinkist|spotify|apple books",
                            re.IGNORECASE)


@dataclass
class Offer:
    title: str
    source: str
    price: float
    currency: str
    condition: str            # "new" or the second_hand_condition text (e.g. "pre-owned")
    url: str
    retrieved_at: str
    query_url: str

    @property
    def used(self) -> bool:
        return self.condition != "new"


def currency_of(price_text: str, default: str) -> str:
    t = (price_text or "").strip()
    for sym in sorted(CURRENCY_SYMBOL, key=len, reverse=True):
        if t.startswith(sym):
            return CURRENCY_SYMBOL[sym]
    m = re.search(r"\b(USD|GBP|EUR|INR|CAD|AUD)\b", t)
    return m.group(1) if m else default


class SerpUnavailable(RuntimeError):
    """A SerpAPI request failed (quota, auth, network). The message never contains the key."""


class Serp:
    def __init__(self, cache_path: Path | None = None, api_key: str | None = None, max_age_days: float = 7,
                 offline: bool = False):
        self.offline = offline      # cache only: a miss raises SerpUnavailable instead of spending a search
        self.cache_path = cache_path
        self.max_age_days = max_age_days
        self.cache: dict = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}
        self.api_key = api_key or os.getenv("SERPAPI_API_KEY", "")
        self.client = httpx.Client(timeout=30)
        self.calls = 0
        self.latency_s = 0.0

    def shopping(self, query: str, country: str, currency: str) -> list[Offer]:
        params = {"engine": "google_shopping", "q": query, "gl": GL.get(country.upper(), country.lower()), "hl": "en"}
        public_url = str(httpx.URL(ENDPOINT, params=params))          # never store the key
        if public_url in self.cache and is_fresh(self.cache[public_url].get("retrieved_at", ""), self.max_age_days):
            entry = self.cache[public_url]
        else:
            if self.offline:
                raise SerpUnavailable(f"not in the price cache, and this run makes no searches (--reuse): {public_url}")
            if not self.api_key or self.api_key == "replace-me":
                raise RuntimeError("SERPAPI_API_KEY is not set")
            t0 = time.monotonic()
            try:
                r = self.client.get(ENDPOINT, params={**params, "api_key": self.api_key})
            except httpx.HTTPError as exc:      # the exception text can include the request URL and key
                raise SerpUnavailable(f"SerpAPI request failed ({type(exc).__name__}) for {public_url}") from None
            self.latency_s += time.monotonic() - t0
            self.calls += 1
            if r.status_code != 200:
                why = {429: "search quota spent or rate limited", 401: "invalid API key"}.get(r.status_code, "error")
                raise SerpUnavailable(f"SerpAPI HTTP {r.status_code} ({why}) for {public_url}")
            body = r.json()
            body.pop("search_parameters", None)
            body.get("search_metadata", {}).pop("json_endpoint", None)
            entry = {"retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "results": body.get("shopping_results", []), "error": body.get("error", "")}
            self.cache[public_url] = entry
            if self.cache_path:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(json.dumps(self.cache, ensure_ascii=False))
        offers = []
        for x in entry["results"]:
            if x.get("extracted_price") is None:
                continue
            offers.append(Offer(title=x.get("title", ""), source=x.get("source", ""), price=float(x["extracted_price"]),
                                currency=currency_of(x.get("price", ""), currency),
                                condition=(x.get("second_hand_condition") or "new").lower(),
                                url=x.get("product_link") or x.get("link") or public_url,
                                retrieved_at=entry["retrieved_at"], query_url=public_url))
        return offers


LANG_EDITION = re.compile(r"\(\s*([a-z]+)\s+(edition|version|language)\s*\)|\b(version|edi[çc][aã]o|edici[oó]n)\b", re.IGNORECASE)
OK_EDITION_WORDS = {"english", "revised", "anniversary", "international", "paperback", "hardcover", "reprint",
                    "illustrated", "updated", "expanded", "us", "uk", "new", "first", "second", "special"}
# Outside ASCII + Latin-1 letters (e.g. Hungarian "Fűzött", Cyrillic, Devanagari, CJK).
NON_LATIN = re.compile(r"[^\x00-\x7FÀ-ÿ‘-‟–—]")
# Function words that mark a non-English edition title ("Sapiens. de Animales a Dioses").
# Sellers of other-language editions whose listing titles look English (final phone sweep
# 20261129-035600: "Online Persian Store" $54.77, "Raniim's Library - مكتبة رَنيّم" $9.00,
# diamondbooks.in $2.68 for Ikigai).
FOREIGN_SELLER = re.compile(r"persian|armenian|arabic|hebrew|farsi|kannada|hindi|tamil|telugu|marathi|gujarati|bengali|"
                            r"urdu|korean|japanese|chinese|russian|turkish|spanish|libros|librer|livraria|buscalibre|"
                            r"diamondbooks|pashoshim", re.IGNORECASE)
FOREIGN_WORDS = {"de", "la", "el", "los", "las", "del", "y", "und", "der", "die", "das", "le", "les", "des", "du",
                 "une", "un", "para", "por", "con", "uma", "um", "och", "het", "een", "di", "il", "per", "zu", "mit"}


def _tokens(s: str) -> set[str]:
    return {t for t in re.sub(r"[^a-z0-9 ]+", " ", s.lower()).split() if len(t) > 2}


def offer_matches(offer: Offer, title: str, author: str = "") -> tuple[bool, str]:
    """Is this offer a physical copy of the same book, in the same language? (ok, reason)

    Measured on sweep 20261129-002307: a containment-only rule accepted "Ikigai for Teens
    (Gujarati Edition)", Kannada/Hebrew/Portuguese editions and "The 22 Immutable Laws of
    Marketing (For Indie Authors)". So: no foreign-language editions; and for the offer to
    count it must carry the main title AND (be exactly that title, or name the author, or
    share most of the subtitle).
    """
    if REJECT_SOURCES.search(offer.source):
        return False, f"non-physical seller {offer.source}"
    if NON_LATIN.search(offer.source) or FOREIGN_SELLER.search(offer.source):
        return False, f"foreign-language bookseller {offer.source}"
    m = REJECT_WORDS.search(offer.title)
    if m:
        return False, f"rejected word '{m.group(0)}'"
    lang = LANG_EDITION.search(offer.title)
    if lang and (lang.group(1) or "").lower() not in OK_EDITION_WORDS:
        return False, f"other-language edition '{lang.group(0)}'"
    if NON_LATIN.search(offer.title) and not NON_LATIN.search(title):
        return False, "other script"
    foreign = (set(re.findall(r"[a-záéíóúñçàèùâêîôûäöü]+", offer.title.lower())) & FOREIGN_WORDS) - \
              set(re.findall(r"[a-z]+", title.lower()))
    if foreign:
        return False, f"other-language words {sorted(foreign)}"
    main_raw, _, sub = title.partition(":")
    main, got = normalise_title(main_raw), normalise_title(offer.title)
    full_got = re.sub(r"[^a-z0-9 ]+", " ", offer.title.lower())
    if not main or not got:
        return False, "empty title"
    if not (got.startswith(main) or f" {main} " in f" {got} "):
        return False, "title mismatch"
    surname = author.split(",")[0].strip().split()[-1].lower() if author.strip() else ""
    names_author = bool(surname) and surname in full_got.split()
    sub_t = _tokens(sub)
    sub_share = len(sub_t & _tokens(offer.title)) / len(sub_t) if sub_t else 0.0
    # An offer with its OWN, different subtitle is a different book even if the main title
    # is identical ("Hooked: A Thriller About Love", "Hooked: SciFi Romance", and the French
    # "Hooked : comment créer un produit" all passed an exact-main-title rule).
    offer_main, colon, offer_sub = offer.title.partition(":")
    offer_sub_t = _tokens(offer_sub) - {"paperback", "hardcover", "edition", "book", "new", "used"}
    conflicting_sub = bool(colon and offer_sub_t) and bool(sub_t) and len(offer_sub_t & sub_t) / len(sub_t) < 0.5
    conflicting_sub = conflicting_sub or (bool(colon and offer_sub_t) and not sub_t and not names_author)
    exact = normalise_title(offer_main) == main and not offer_sub_t
    if conflicting_sub and not (names_author and not sub_t):
        return False, "different subtitle (a different book or another language)"
    if not (exact or names_author or sub_share >= 0.5):
        return False, "not confirmed as the same book (no author, subtitle or exact title)"
    return True, ""


def drop_collector_listings(prices: list[float], factor: float = 3.0) -> list[float]:
    """Offers priced above ``factor`` x the lower-quartile price are treated as collector or
    first editions, not the cost of an ordinary copy. Measured: 22 Laws had a $132 "royal
    edition" next to $19.73; Thinking, Fast and Slow had used first editions at
    GBP 458-1,145 next to GBP 3.74-5.45. Anchoring on the minimum failed when the cheapest
    listing was itself an outlier, so the anchor is the lower quartile."""
    if len(prices) < 2:
        return list(prices)
    v = sorted(prices)
    q1 = v[(len(v) - 1) // 4]
    return [p for p in prices if p <= factor * q1]


def robust_median(values: list[float]) -> Optional[float]:
    """Median after dropping outliers more than 3 MADs away (collector copies, bulk)."""
    if not values:
        return None
    v = sorted(values)
    med = v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2
    mad = sorted(abs(x - med) for x in v)[len(v) // 2] or 0.0
    kept = [x for x in v if mad == 0 or abs(x - med) <= 3 * mad] or v
    k = sorted(kept)
    return k[len(k) // 2] if len(k) % 2 else (k[len(k) // 2 - 1] + k[len(k) // 2]) / 2
