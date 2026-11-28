"""Score a claim packet against ground truth, one result per pass bar in the brief.

Each result is PASS, FAIL, or INCOMPLETE (ground truth or packet lacks the data needed,
for example fewer than 20 measured spines). INCOMPLETE is never silently counted as PASS.

Definitions chosen where the brief is ambiguous (also listed in ground_truth/README.md):
- Title identification: denominator is the number of human-legible spines. "Correct" means
  an ``identified`` packet line whose title matches that book (one-to-one). "Confidently
  wrong" means an ``identified`` packet line whose title matches no book on the shelves,
  including a second line claiming an already-matched book.
- Spine dimensions and prices: mean absolute percentage error over the sample, with the
  per-line errors listed so outliers are visible.
- Non-book items: recall by category, matched one-to-one (a lamp in the packet can satisfy
  one lamp in the ground truth).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from statistics import mean
from typing import Literal, Optional

from claimagent.packet.schema import Book, ClaimPacket

from .ground_truth import GroundTruth
from .match import match_titles

Status = Literal["PASS", "FAIL", "INCOMPLETE"]

SPINE_SAMPLE = 20
PRICE_SAMPLE = 15


@dataclass
class Result:
    measure: str
    bar: str
    measured: str
    status: Status
    details: list[str] = field(default_factory=list)


def _pct_err(pred: float, true: float) -> float:
    return abs(pred - true) / true


def _fmt_pct(x: Optional[float]) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def score_book_count(p: ClaimPacket, gt: GroundTruth) -> Result:
    true, pred = gt.book_count, len(p.books)
    if true == 0:
        return Result("Book count", "within 5%", f"{pred} vs 0", "INCOMPLETE", ["no books in ground truth"])
    err = _pct_err(pred, true)
    return Result("Book count", "within 5%", f"{pred} vs {true} ({_fmt_pct(err)} off)",
                  "PASS" if err <= 0.05 else "FAIL")


def _identified(p: ClaimPacket) -> list[Book]:
    return [b for b in p.books if b.status == "identified"]


def score_titles(p: ClaimPacket, gt: GroundTruth) -> Result:
    legible = gt.legible_books
    bar = ">=70% of legible correct, <=3% confidently wrong"
    if not legible:
        return Result("Title identification", bar, "no legible spines in ground truth", "INCOMPLETE")
    ident = _identified(p)
    all_titled = [b for b in gt.books if b.title]
    m_all = match_titles([b.title for b in ident], [b.title for b in all_titled])
    legible_ids = {id(b) for b in legible}
    correct = sum(1 for j in m_all.values() if id(all_titled[j]) in legible_ids)
    wrong = [ident[i] for i in range(len(ident)) if i not in m_all]
    rate, wrong_rate = correct / len(legible), len(wrong) / len(legible)
    details = [f"confidently wrong: {b.id} '{b.title}' (conf {b.id_confidence})" for b in wrong]
    ok = rate >= 0.70 and wrong_rate <= 0.03
    return Result("Title identification", bar,
                  f"{correct}/{len(legible)} correct ({_fmt_pct(rate)}), {len(wrong)} confidently wrong ({_fmt_pct(wrong_rate)})",
                  "PASS" if ok else "FAIL", details)


def _find_packet_book(gt_book, p: ClaimPacket, title_map: dict[int, int], ident: list[Book],
                      gt_titled_index: dict[int, int]) -> Optional[Book]:
    j = gt_titled_index.get(id(gt_book))
    if j is not None:
        for i, jj in title_map.items():
            if jj == j:
                return ident[i]
    for b in p.books:  # unidentified books: fall back to the same shelf label and position
        if b.shelf == gt_book.shelf and b.position == gt_book.position:
            return b
    return None


def score_spines(p: ClaimPacket, gt: GroundTruth) -> Result:
    bar = f"within 15% on {SPINE_SAMPLE} hand-measured spines (mean abs % error, height and thickness)"
    measured = [b for b in gt.books if b.measured]
    ident = _identified(p)
    titled = [b for b in gt.books if b.title]
    tmap = match_titles([b.title for b in ident], [b.title for b in titled])
    tindex = {id(b): j for j, b in enumerate(titled)}
    h_err, t_err, details, missing = [], [], [], 0
    for g in measured:
        pb = _find_packet_book(g, p, tmap, ident, tindex)
        if pb is None or pb.spine_height_cm is None or pb.spine_thickness_cm is None:
            missing += 1
            details.append(f"no measurement in packet for {g.shelf}#{g.position} '{g.title}'")
            continue
        eh, et = _pct_err(pb.spine_height_cm, g.spine_height_cm), _pct_err(pb.spine_thickness_cm, g.spine_thickness_cm)
        h_err.append(eh)
        t_err.append(et)
        details.append(f"{g.shelf}#{g.position} '{g.title}': height {_fmt_pct(eh)}, thickness {_fmt_pct(et)}")
    mh, mt = (mean(h_err) if h_err else None), (mean(t_err) if t_err else None)
    measured_str = f"height {_fmt_pct(mh)}, thickness {_fmt_pct(mt)} over {len(h_err)} spines ({missing} missing)"
    if len(measured) < SPINE_SAMPLE or not h_err:
        return Result("Spine dimensions", bar, measured_str, "INCOMPLETE",
                      [f"ground truth has {len(measured)} measured spines, needs {SPINE_SAMPLE}"] + details)
    ok = mh <= 0.15 and mt <= 0.15 and missing == 0
    return Result("Spine dimensions", bar, measured_str, "PASS" if ok else "FAIL", details)


def score_prices(p: ClaimPacket, gt: GroundTruth) -> Result:
    bar = f"within 25% on {PRICE_SAMPLE} hand-checked prices (mean abs % error)"
    ident = _identified(p)
    m = match_titles([g.title for g in gt.prices], [b.title for b in ident])
    errs, details, missing = [], [], 0
    for gi, g in enumerate(gt.prices):
        pb = ident[m[gi]] if gi in m else None
        pairs = [("replacement", g.replacement_cost, pb.replacement_cost.amount if pb else None),
                 ("used", g.used_value, pb.used_value.amount if pb else None)]
        compared = False
        for label, true, pred in pairs:
            if true is None:
                continue
            if pred is None:
                details.append(f"'{g.title}' {label}: no price in packet")
                continue
            e = _pct_err(pred, true) if true else (0.0 if pred == 0 else 1.0)
            errs.append(e)
            compared = True
            details.append(f"'{g.title}' {label}: {pred} vs {true} ({_fmt_pct(e)})")
        missing += not compared
    m_err = mean(errs) if errs else None
    measured_str = f"{_fmt_pct(m_err)} over {len(errs)} prices ({missing} of {len(gt.prices)} books unpriced)"
    if len(gt.prices) < PRICE_SAMPLE or not errs:
        return Result("Book prices", bar, measured_str, "INCOMPLETE",
                      [f"ground truth has {len(gt.prices)} checked prices, needs {PRICE_SAMPLE}"] + details)
    return Result("Book prices", bar, measured_str, "PASS" if m_err <= 0.25 else "FAIL", details)


def score_items(p: ClaimPacket, gt: GroundTruth) -> Result:
    bar = ">=80% of items found with correct category"
    if not gt.items:
        return Result("Non-book items", bar, "no items in ground truth", "INCOMPLETE")
    have = Counter(i.category.strip().lower() for i in p.items)
    need = Counter(i.category.strip().lower() for i in gt.items)
    found = sum(min(n, have[c]) for c, n in need.items())
    details = [f"{c}: {min(n, have[c])}/{n}" for c, n in sorted(need.items())]
    extra = {c: n - need[c] for c, n in have.items() if n > need[c]}
    if extra:
        details.append(f"in packet but not in ground truth: {extra}")
    rate = found / len(gt.items)
    return Result("Non-book items", bar, f"{found}/{len(gt.items)} ({_fmt_pct(rate)})",
                  "PASS" if rate >= 0.80 else "FAIL", details)


def _score_area(name: str, bar_pct: float, pred: Optional[float], true: Optional[float]) -> Result:
    bar = f"within {int(bar_pct * 100)}% of tape-measured area"
    if true is None:
        return Result(name, bar, "no tape measurement", "INCOMPLETE")
    if pred is None:
        return Result(name, bar, f"packet blank vs {true} m2", "FAIL", ["packet has no figure"])
    e = _pct_err(pred, true)
    return Result(name, bar, f"{pred} vs {true} m2 ({_fmt_pct(e)} off)", "PASS" if e <= bar_pct else "FAIL")


def score_time(p: ClaimPacket) -> Result:
    bar = "under 300 s after the sweep ends"
    t = getattr(p.sweep, "packet_ready_s", None)
    if t is None:
        return Result("Time to packet", bar, "not recorded (sweep.packet_ready_s)", "INCOMPLETE")
    return Result("Time to packet", bar, f"{t:.0f} s", "PASS" if t < 300 else "FAIL")


def score_packet(p: ClaimPacket, gt: GroundTruth) -> list[Result]:
    return [
        score_book_count(p, gt),
        score_titles(p, gt),
        score_spines(p, gt),
        score_prices(p, gt),
        score_items(p, gt),
        _score_area("Floor area", 0.10, p.room.floor_area_m2, gt.room.floor_area_m2 if gt.room else None),
        _score_area("Wall area", 0.15, p.room.wall_area_m2, gt.room.wall_area_m2 if gt.room else None),
        score_time(p),
    ]


def results_as_dicts(results: list[Result]) -> list[dict]:
    return [asdict(r) for r in results]
