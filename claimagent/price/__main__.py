"""Pricing stage for one sweep (after identification).

    uv run python -m claimagent.price <sweep_id> [--second-country GB --second-currency GBP]

Reads identify/books.json, identify/items.json and the policyholder's facts from sweep.json.
Writes under data/sweeps/<id>/price/:
    books.json         replacement + used price per book, flags, evidence
    items.json         price or sourced range per item, flags, evidence
    locale_proof.json  the same books priced for a second country (locale is a setting)
    serp_cache.json    every SerpAPI response used (URL, retrieval time)
    fx_cache.json      every exchange rate used (rate, date, source)
    run.json           search count and latency
"""

from __future__ import annotations

import argparse
import json
import time

from claimagent.config import settings

from claimagent.cache import cache_path

from .appraisal import book_flags
from .books import price_book
from .fx import FX
from .items import price_item
from .serp import Serp, SerpUnavailable

LOCALE_PROOF_BOOKS = 10


def run(sweep_id: str, second_country: str, second_currency: str, locale_proof: bool = True,
        offline: bool = False) -> dict:
    sd = settings.sweeps_dir / sweep_id
    out = sd / "price"
    out.mkdir(parents=True, exist_ok=True)
    sweep = json.loads((sd / "sweep.json").read_text())
    country, currency, facts = sweep["country"], sweep["currency"], sweep.get("facts", [])
    books = json.loads((sd / "identify" / "books.json").read_text())
    items_path = sd / "identify" / "items.json"
    items = json.loads(items_path.read_text()) if items_path.exists() else []
    serp, fx = Serp(cache_path("serp"), offline=offline), FX(cache_path("fx"))   # shared across sweeps (7-day / 1-day freshness)
    t0 = time.monotonic()

    priced_books = []
    for b in books:
        rec = {"id": b["id"], "title": b["title"], "status": b["status"], "flags": {}, "price": None}
        if b["status"] == "identified":
            flags = book_flags(b["title"], b["shelf"], facts, None, settings.appraisal_threshold)
            if not flags["excluded"]:
                try:
                    p = price_book(b["title"], b["author"], country, currency, serp, fx)
                except SerpUnavailable as exc:        # leave it unpriced and send it to review; never guess
                    rec["price"] = {"replacement": {}, "used": {}, "notes": [f"price lookup failed: {exc}"]}
                    rec["flags"] = flags
                    priced_books.append(rec)
                    continue
                flags = book_flags(b["title"], b["shelf"], facts, p.replacement.amount, settings.appraisal_threshold)
                rec["price"] = p.to_dict()
            rec["flags"] = flags
        priced_books.append(rec)
    t_books = time.monotonic() - t0

    t1 = time.monotonic()
    def _item(it):
        try:
            return price_item(it, country, currency, serp, fx, facts)
        except SerpUnavailable as exc:
            from .items import ItemPrice
            return ItemPrice("unpriced", notes=[f"price lookup failed: {exc}"])
    priced_items = [{"id": it["id"], **_item(it).to_dict()} for it in items]
    t_items = time.monotonic() - t1

    t2 = time.monotonic()
    proof = []
    # The second-country proof shows locale is a setting; it only needs running once (it is
    # off in the automatic pipeline unless LOCALE_PROOF=1), saving 1-3 searches per book.
    for b in [b for b in books if b["status"] == "identified"][:LOCALE_PROOF_BOOKS] if locale_proof else []:
        local = next(p for p in priced_books if p["id"] == b["id"])
        try:
            second = price_book(b["title"], b["author"], second_country, second_currency, serp, fx)
        except SerpUnavailable:
            continue                              # the proof is shown for the books that could be priced
        proof.append({"id": b["id"], "title": b["title"],
                      country: {"currency": currency, "replacement": (local["price"] or {}).get("replacement", {}).get("amount"),
                                "used": (local["price"] or {}).get("used", {}).get("amount")},
                      second_country: {"currency": second_currency, "replacement": second.replacement.amount,
                                       "replacement_converted": second.replacement.converted,
                                       "replacement_url": second.replacement.url, "used": second.used.amount,
                                       "used_converted": second.used.converted, "notes": second.notes}})
    t_proof = time.monotonic() - t2

    run_info = {"country": country, "currency": currency, "second_country": second_country,
                "serp_searches": serp.calls, "serp_latency_s": round(serp.latency_s, 2),
                "timings_s": {"books": round(t_books, 2), "items": round(t_items, 2), "locale_proof": round(t_proof, 2)}}
    outputs = [("books.json", priced_books), ("items.json", priced_items), ("run.json", run_info)]
    if locale_proof:
        outputs.append(("locale_proof.json", proof))
    for name, obj in outputs:
        (out / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False))
    return {"books": priced_books, "items": priced_items, "proof": proof, "run": run_info}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m claimagent.price")
    ap.add_argument("sweep_id")
    ap.add_argument("--second-country", default=settings.second_country)
    ap.add_argument("--second-currency", default=settings.second_currency)
    ap.add_argument("--no-locale-proof", action="store_true", help="skip pricing the books for the second country")
    a = ap.parse_args(argv)
    r = run(a.sweep_id, a.second_country, a.second_currency, not a.no_locale_proof)
    for b in r["books"]:
        p = b["price"] or {}
        print(f"{b['id']} {(b['title'] or '(unidentified)')[:34]:<34} new={p.get('replacement', {}).get('amount')} "
              f"used={p.get('used', {}).get('amount')} flags={ {k: v for k, v in b['flags'].items() if v} }")
    print(f"items priced: {sum(i['status'] in ('priced', 'range') and i['low'] is not None for i in r['items'])}/{len(r['items'])}")
    print("locale proof:")
    for p in r["proof"]:
        a_, b_ = p[r["run"]["country"]], p[a.second_country]
        print(f"  {p['title'][:34]:<34} {a_['replacement']} {a_['currency']}  |  {b_['replacement']} {b_['currency']}"
              f"{' (converted)' if b_['replacement_converted'] else ''}")
    print(r["run"])


if __name__ == "__main__":
    main()
