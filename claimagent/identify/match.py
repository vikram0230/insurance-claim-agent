"""Stage 3d: resolve a spine read to a real work (and edition when the evidence supports it).

All decisions here are code, not model:
- Catalogue lookups: Open Library first, Google Books as fallback. Free, no keys. Every
  response is cached with its URL and retrieval time, so an adjuster can re-open it.
- A book is ``identified`` only if
    (a) the title was read the same way in at least MIN_AGREEING_READS frames, and
    (b) a catalogue record matches the read title (>= TITLE_MIN) and author (>= AUTHOR_MIN).
  Otherwise it stays ``unidentified`` with an empty title: a confident wrong title is worse
  than a blank (the brief penalises it harder).
- Edition / ISBN are filled only when the publisher printed on the spine matches a specific
  edition; otherwise the work is identified without an edition.
- ``id_confidence`` is computed from those similarities, not asked of the model.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

import httpx

from claimagent.cache import is_fresh
from claimagent.eval.match import normalise_title

USER_AGENT = "LibrarySweepClaimAgent/0.1 (insurance inventory prototype)"
TITLE_MIN = 0.85
AUTHOR_MIN = 0.80
MIN_AGREEING_READS = 2
TIMEOUT_S = 15.0


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", s)).strip()


def _squash(s: str) -> str:
    """'I K I G A I' -> 'ikigai' (spines often letter-space titles)."""
    return _norm(s).replace(" ", "")


def title_score(read: str, catalog_title: str, subtitle: str = "") -> float:
    a = normalise_title(read)
    cands = [catalog_title, f"{catalog_title}: {subtitle}" if subtitle else ""]
    best = 0.0
    for c in filter(None, cands):
        b = normalise_title(c)
        best = max(best, SequenceMatcher(None, a, b).ratio(), SequenceMatcher(None, _squash(read), _squash(c.split(":")[0])).ratio())
    return best


def author_score(read: str, catalog_authors: list[str]) -> float:
    """Best match of any read author name against any catalogue author (surname-aware)."""
    if not read or not catalog_authors:
        return 0.0
    # Split on "&" / "and" / "," BEFORE normalising (normalising drops "&").
    read_names = [_norm(n) for n in re.split(r"\s*(?:&|\band\b|,)\s*", read, flags=re.IGNORECASE) if _norm(n)]
    best = 0.0
    for r in read_names:
        r_tokens = r.split()
        for c in catalog_authors:
            c_norm = _norm(c)
            s = SequenceMatcher(None, r.strip(), c_norm).ratio()
            if r_tokens and c_norm.split() and r_tokens[-1] == c_norm.split()[-1]:
                s = max(s, 0.9)          # same surname
            best = max(best, s)
    return best


@dataclass
class CatalogHit:
    source: str
    url: str
    retrieved_at: str
    work_key: str
    title: str
    subtitle: str
    authors: list[str]
    first_publish_year: Optional[int] = None
    isbns: list[str] = field(default_factory=list)
    publishers: list[str] = field(default_factory=list)


@dataclass
class MatchResult:
    status: str                      # identified | unidentified
    title: str = ""
    author: str = ""
    edition: str = ""
    isbn: str = ""
    id_confidence: float = 0.0
    title_sim: float = 0.0
    author_sim: float = 0.0
    source: str = ""
    url: str = ""
    retrieved_at: str = ""
    reason: str = ""


class Catalog:
    """Open Library + Google Books with an on-disk cache (also the evidence trail)."""

    def __init__(self, cache_path: Path | None = None, max_age_days: float = 30):
        self.cache_path = cache_path
        self.max_age_days = max_age_days
        self.cache: dict = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}
        self.client = httpx.Client(timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
        self.calls = 0
        self.latency_s = 0.0

    def _get(self, url: str, params: dict) -> tuple[dict, str, str]:
        full = str(httpx.URL(url, params=params))
        if full in self.cache and is_fresh(self.cache[full].get("retrieved_at", ""), self.max_age_days):
            c = self.cache[full]
            return c["body"], full, c["retrieved_at"]
        t0 = time.monotonic()
        r = self.client.get(url, params=params)
        self.latency_s += time.monotonic() - t0
        self.calls += 1
        r.raise_for_status()
        body = r.json()
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.cache[full] = {"retrieved_at": at, "body": body}
        if self.cache_path:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self.cache, ensure_ascii=False))
        return body, full, at

    def open_library(self, title: str, author: str) -> list[CatalogHit]:
        params = {"title": title, "limit": 5,
                  "fields": "key,title,subtitle,author_name,isbn,publisher,first_publish_year"}
        if author:
            params["author"] = author
        body, url, at = self._get("https://openlibrary.org/search.json", params)
        return [CatalogHit("Open Library", url, at, d.get("key", ""), d.get("title", ""), d.get("subtitle", ""),
                           d.get("author_name", []), d.get("first_publish_year"), d.get("isbn", [])[:200],
                           d.get("publisher", [])[:200]) for d in body.get("docs", [])]

    def google_books(self, title: str, author: str) -> list[CatalogHit]:
        q = f'intitle:"{title}"' + (f' inauthor:"{author}"' if author else "")
        body, url, at = self._get("https://www.googleapis.com/books/v1/volumes", {"q": q, "maxResults": 5})
        hits = []
        for item in body.get("items", []):
            v = item.get("volumeInfo", {})
            isbns = [i["identifier"] for i in v.get("industryIdentifiers", []) if i.get("type", "").startswith("ISBN")]
            year = int(v["publishedDate"][:4]) if v.get("publishedDate", "")[:4].isdigit() else None
            hits.append(CatalogHit("Google Books", url, at, item.get("id", ""), v.get("title", ""), v.get("subtitle", ""),
                                   v.get("authors", []), year, isbns, [v["publisher"]] if v.get("publisher") else []))
        return hits


def _clean_title(t: str) -> str:
    # Spines often space out letters ("I K I G A I") or shout; catalogues want plain words.
    if re.fullmatch(r"(?:\w\s)+\w", t.strip()):
        t = t.replace(" ", "")
    return t.strip()


def match_book(read: dict, catalog: Catalog) -> MatchResult:
    title, author = _clean_title(read.get("title", "")), read.get("author", "").strip()
    if not title:
        return MatchResult("unidentified", reason="no title could be read from the spine")
    if read.get("agreeing_reads", 0) < MIN_AGREEING_READS:
        return MatchResult("unidentified", reason=f"title read in only {read.get('agreeing_reads', 0)} frame(s); "
                                                   f"needs {MIN_AGREEING_READS} agreeing reads")
    hits: list[CatalogHit] = []
    errors = []
    # Search with the first author only: "Al Ries & Jack Trout" returned nothing from Open
    # Library, and the title-only fallback ranked a Korean edition first.
    first_author = re.split(r"\s*(?:&|\band\b|,)\s*", author)[0].strip() if author else ""
    for lookup in (catalog.open_library, catalog.google_books):
        try:
            hits = lookup(title, first_author) or lookup(title, "")
        except httpx.HTTPError as exc:
            errors.append(f"{lookup.__name__}: {type(exc).__name__}")
            hits = []
        if hits:
            break
    if not hits:
        return MatchResult("unidentified", reason="no catalogue record found" + (f" ({'; '.join(errors)})" if errors else ""))

    scored = sorted(((title_score(title, h.title, h.subtitle), author_score(author, h.authors), h) for h in hits),
                    key=lambda x: (x[0] + x[1]), reverse=True)
    t_sim, a_sim, hit = scored[0]
    base = MatchResult("unidentified", title_sim=round(t_sim, 3), author_sim=round(a_sim, 3),
                       source=hit.source, url=hit.url, retrieved_at=hit.retrieved_at)
    if t_sim < TITLE_MIN:
        base.reason = f"best catalogue title '{hit.title}' only {t_sim:.2f} similar to the read title"
        return base
    if not author:
        base.reason = "title matches but no author was read from the spine to confirm it"
        return base
    if a_sim < AUTHOR_MIN:
        base.reason = f"author read '{author}' does not match catalogue authors {hit.authors[:3]}"
        return base

    edition, isbn = "", ""
    pub = _norm(read.get("publisher", ""))
    if pub:
        for p in hit.publishers:
            if pub and (pub in _norm(p) or _norm(p) in pub):
                edition = f"{p} edition"
                break
    full_title = f"{hit.title}: {hit.subtitle}" if hit.subtitle else hit.title
    conf = round(0.5 * t_sim + 0.3 * a_sim + 0.2 * min(read.get("agreeing_reads", 0) / 3, 1.0), 3)
    return MatchResult("identified", title=full_title, author=", ".join(hit.authors[:3]), edition=edition, isbn=isbn,
                       id_confidence=conf, title_sim=base.title_sim, author_sim=base.author_sim,
                       source=hit.source, url=hit.url, retrieved_at=hit.retrieved_at,
                       reason="" if edition else "work identified; edition not determinable from the spine")
