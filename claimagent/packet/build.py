"""Assemble claim_packet.json from the stage outputs. No model involvement: every value is
copied from a stage output with its evidence, and totals are computed in code.

    uv run python -m claimagent.packet <sweep_id>
"""

from __future__ import annotations

import json
from pathlib import Path

from .from_identify import apply_measurements, books_from_identify
from .schema import ClaimPacket, Dimensions, Item, ItemPrice, ReplacementCost, ReviewEntry, Sweep, UsedValue
from .totals import with_computed_totals


def _load(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _apply_book_prices(sd: Path, books, review) -> None:
    priced = {p["id"]: p for p in _load(sd / "price" / "books.json", [])}
    for b in books:
        p = priced.get(b.id)
        if not p or b.status != "identified":
            continue
        flags = p.get("flags") or {}
        if flags.get("excluded"):
            b.excluded_from_claim = True
            review.append(ReviewEntry(ref_id=b.id, reason="Excluded from the claim: " + "; ".join(flags["excluded"])))
            continue
        if flags.get("needs_appraisal"):
            b.status = "needs_appraisal"
            b.appraisal_reasons = flags["needs_appraisal"]
            review.append(ReviewEntry(ref_id=b.id, reason="Needs appraisal: " + "; ".join(flags["needs_appraisal"])))
            continue
        price = p.get("price") or {}
        r, u = price.get("replacement") or {}, price.get("used") or {}
        if r.get("amount") is not None:
            b.replacement_cost = ReplacementCost(
                amount=r["amount"], source=r["source"], url=r["url"], retrieved_at=r["retrieved_at"],
                converted=r["converted"], original_amount=r.get("original_amount"),
                original_currency=r.get("original_currency"), fx_rate=r.get("fx_rate"), fx_date=r.get("fx_date"),
                fx_source=r.get("fx_source"))
        if u.get("amount") is not None:
            b.used_value = UsedValue(amount=u["amount"], source=u["source"], url=u["url"], retrieved_at=u["retrieved_at"],
                                     condition_assumed=u["condition_assumed"], converted=u["converted"],
                                     original_amount=u.get("original_amount"), original_currency=u.get("original_currency"),
                                     fx_rate=u.get("fx_rate"), fx_date=u.get("fx_date"), fx_source=u.get("fx_source"))
        missing = [k for k, v in (("replacement cost", r), ("used value", u)) if v.get("amount") is None]
        if missing:
            review.append(ReviewEntry(ref_id=b.id, reason=f"No sourced {' or '.join(missing)}: "
                                                          + "; ".join(price.get("notes", [])) + " (excluded from that total)"))
        b.price_queries = price.get("queries", [])


def _items(sd: Path, review) -> list[Item]:
    found = _load(sd / "identify" / "items.json", [])
    prices = {p["id"]: p for p in _load(sd / "price" / "items.json", [])}
    out = []
    for it in found:
        p = prices.get(it["id"], {"status": "unpriced", "notes": ["pricing stage not run"]})
        dims = it.get("dimensions_cm") or {}
        roomplan = str(it.get("dimensions_source", "")).startswith("RoomPlan")
        # Confidence is computed, not asked of a model: more evidence -> higher.
        conf = round(min(0.95, 0.5 + 0.15 * roomplan + 0.15 * bool(it.get("brand_model")) + 0.05 * min(it["observations"], 3)), 2)
        price = ItemPrice()
        if p["status"] in ("priced", "range") and p.get("low") is not None:
            price = ItemPrice(low=p["low"], high=p["high"], source=p["source"], url=p["url"], retrieved_at=p["retrieved_at"],
                              low_offer=p.get("low_offer"), high_offer=p.get("high_offer"), query=p.get("query"))
        status = p["status"] if p["status"] in ("priced", "range", "needs_appraisal") and (p["status"] == "needs_appraisal" or p.get("low") is not None) else "unpriced"
        out.append(Item(id=it["id"], category=it["category"], description=it["description"], brand_model=it.get("brand_model", ""),
                        frame_ref=it["frame_ref"], dimensions_cm=Dimensions(**{k: dims.get(k) for k in ("w", "h", "d")}),
                        status=status, replacement_cost=price, confidence=conf, material=it.get("material", ""),
                        dimensions_source=it.get("dimensions_source", ""), frame_refs=it.get("frame_refs", []),
                        in_retail_box=it.get("in_retail_box", False)))
        if status == "needs_appraisal":
            review.append(ReviewEntry(ref_id=it["id"], reason="Needs appraisal: " + "; ".join(p.get("notes", []))))
        elif status == "unpriced":
            review.append(ReviewEntry(ref_id=it["id"], reason="No sourced price: " + "; ".join(p.get("notes", [])) + " (excluded from totals)"))
        elif p.get("notes"):
            review.append(ReviewEntry(ref_id=it["id"], reason="Price check: " + "; ".join(p["notes"])))
    return out


def build_packet(sweep_dir: Path) -> ClaimPacket:
    sweep = json.loads((sweep_dir / "sweep.json").read_text())
    books, review = books_from_identify(sweep_dir / "identify" / "books.json")
    room = apply_measurements(sweep_dir, books, review)
    _apply_book_prices(sweep_dir, books, review)
    items = _items(sweep_dir, review)
    packet = ClaimPacket(
        sweep=Sweep(id=sweep["id"], captured_at=sweep["captured_at"], device=sweep.get("device", ""),
                    duration_s=sweep.get("duration_s") or 0, country=sweep["country"], currency=sweep["currency"]),
        room=room, books=books, items=items, review_queue=review)
    return with_computed_totals(packet)


def main(argv: list[str] | None = None) -> None:
    import argparse
    from claimagent.config import settings
    ap = argparse.ArgumentParser(prog="python -m claimagent.packet")
    ap.add_argument("sweep_id")
    a = ap.parse_args(argv)
    sd = settings.sweeps_dir / a.sweep_id
    packet = build_packet(sd)
    (sd / "claim_packet.json").write_text(packet.model_dump_json(indent=2))
    print(json.dumps(packet.totals.model_dump(), indent=2))
    print(f"review queue: {len(packet.review_queue)} entries -> {sd / 'claim_packet.json'}")
