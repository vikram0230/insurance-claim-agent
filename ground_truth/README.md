# Ground truth

Collected by hand **before** any tuning, and never edited to match the system's output.
Score a packet against it with:

```bash
uv run python -m claimagent.eval data/sweeps/<id>/claim_packet.json ground_truth/ -v
```

## What to collect

### `books.csv`: one row per physical book, legible or not

| Column | How to fill it |
|---|---|
| `shelf` | Your label for the shelf, e.g. `A1` = unit A, top shelf. Use the same labels when you speak to the agent |
| `position` | 0, 1, 2 … from the left end of that shelf. Stacked books: bottom to top, then continue |
| `legible` | `y` if you can read the title **from the spine alone, standing where the camera was**; otherwise `n` |
| `title`, `author` | As printed on the spine (fill in even when illegible if you know it; it is only used to catch wrong IDs) |
| `spine_height_cm`, `spine_thickness_cm` | Fill for **20 books** (mix of sizes, include at least 2 lying flat). Leave blank for the rest |
| `notes` | e.g. `lying flat`, `signed`, `first edition`, `dust jacket torn` |

The row count is the **true book count**. Do not skip books you think the system will miss.

### `prices.csv`: 15 hand-checked prices

Pick 15 identified books (spread of new, older, paperback, hardback). For each, look the price up yourself **using the same kind of source the system uses** (Google Shopping, US, USD), and record:

| Column | How to fill it |
|---|---|
| `title` | Same title as in `books.csv` |
| `source_type` | e.g. `Google Shopping (new)`, `Google Shopping (used)` |
| `url`, `retrieved_at` | The page you used and the date and time (ISO 8601) |
| `replacement_cost` | Price to buy it new today, in USD |
| `used_value` | Typical used price in good condition, in USD (blank if none found) |

### `items.csv`: every non-book item (at least 8)

`category` must be one of: `shelving`, `furniture`, `lamp`, `framed_art`, `rug`, `electronics`, `appliance`, `decor`, `other`. Dimensions in cm are optional but useful. `brand_model`, `photo` (which reference photo shows it) and `notes` are free text and are not scored.

### `room.json`: tape measurements

Copy `room.example.json` to `room.json` and fill it in:
- `floor_area_m2`: for a non-rectangular room, split it into rectangles and add them up; describe how in `shape_notes`.
- `wall_area_m2`: **gross** wall area = perimeter × ceiling height. Doors and windows are not subtracted, because the brief asks for "total wall area" and gross is what a tape measures directly. Record `doors` and `windows` counts. The packet reports the same gross figure, so the two are compared like for like.
- `shelved_wall_area_m2`: width × height of each shelving unit's face, added up.

## Scoring definitions (where the brief is ambiguous)

| Measure | Definition used |
|---|---|
| Book count | `abs(packet books − true count) / true count` |
| Title identification | Correct = an `identified` packet line whose title matches a legible book (one-to-one, normalised title similarity ≥ 0.85). Confidently wrong = an `identified` line that matches no book on the shelves, including a duplicate claim. Both divided by the number of legible spines |
| Spine dimensions | Mean absolute % error of height and of thickness over the 20 measured spines; a spine the packet did not measure counts as a fail |
| Book prices | Mean absolute % error over the 15 books, replacement and used compared separately; unpriced books are listed |
| Non-book items | Recall by category, one-to-one |
| Floor / wall area | `abs(packet − tape) / tape` |
| Time to packet | `sweep.packet_ready_s`: seconds from sweep end to packet written |

Any measure without enough ground truth is reported as `INCOMPLETE`, never as a pass.
