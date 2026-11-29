# Ground truth and results

Ground truth is in [`../ground_truth/`](../ground_truth/) (how it was collected: [`SOURCES.md`](../ground_truth/SOURCES.md)). Scored with:

```bash
uv run python -m claimagent.eval data/sweeps/<id>/claim_packet.json ground_truth/ -v
```

**Sweep 20261129-002307-396840:** iPhone 14 Pro, one room, one bookcase, 108 s sweep.

| Measure | Pass bar | Ground truth | System | Result |
|---|---|---|---|---|
| Book count | within 5% | 8 | 8 | **PASS** (0%) |
| Title identification | ≥70% correct, ≤3% confidently wrong | 8 legible spines | 7 correct, 0 wrong | **PASS** (87.5%, 0%) |
| Spine dimensions | within 15% | 8 measured (3 in mm, 5 to 1/4 in) | height 3.8%, thickness 17.6% | **FAIL** (thickness), sample 8/20 |
| Book prices | within 25% | 4 books (6 prices), hand-checked on Google Shopping | 7.5% mean abs error | INCOMPLETE (4/15); Ikigai alone −29% |
| Non-book items | ≥80% found, right category | 24 items | 21 | **PASS** (87.5%) |
| Floor area | within 10% | 11.5 × 10.5 ft = 11.22 m² | 10.24 m² | **PASS** (−8.7%) |
| Wall area | within 15% | 36.79 m² (gross) | 35.63 m² | **PASS** (−3.2%) |
| Time to packet | < 5 min | — | ≈19 min on the free tier | **FAIL** (free tier); not measured on a paid key |

## Honest limits
- **The test space is below the brief's minimum:** 8 books on 1 shelving unit (the brief asks for ≥60 books on ≥2 units). Count and title results are on 8 books only.
- **Floor area:** the ground truth is a rectangle; every RoomPlan scan sees a ~0.63 × 1.22 m notch. If the notch is real, the error is about −2%. RoomPlan floor area across three separate sweeps of the room: 9.96 / 10.16 / 10.24 m² (±1.4%).
- **Prices:** two of seven identified books have no sourced replacement price (only ebook/audiobook offers, or unrelated results); they are left blank and listed for review, not estimated.
- Every number above is from the full packet, with all shelves and items included; nothing was dropped.
