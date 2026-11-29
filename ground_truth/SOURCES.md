# How this ground truth was collected

| Step | By | Date | Status |
|---|---|---|---|
| 5 reference photos of the room (wardrobe, bookshelf, bed, desk, shelf close-up) | Policyholder | 2026-11-28 | Done |
| First draft of `books.csv` and `items.csv`, read from those photos | Claude (assistant), **not** the system under test | 2026-11-28 | **Draft: every row needs a human check** |
| Titles and authors checked against the physical books | Policyholder | 2026-11-28 | Done (draft markers removed from `books.csv`) |
| Approximate spine size classes (see below) | Policyholder | 2026-11-28 | Recorded; **not** per-book tape measurements |
| Spines measured one by one | Policyholder | 2026-11-29 | 8 of 20 done. Heights to 1/4 in; thicknesses given as 1, 1/2 or 1/4 in (see note below) |
| 15 prices looked up by hand | Claude, at the policyholder's request | 2026-11-28 | 4 of 15 (see price log); verify |
| Room size | Policyholder | 2026-11-29 | **11.5 ft × 10.5 ft** (3.505 × 3.200 m, 11.22 m² floor, 36.79 m² gross walls), measured as a rectangle; replaces the earlier round 10 × 10 ft. RoomPlan sees a ~0.63 × 1.22 m notch that has not been confirmed |
| Ceiling height and door count | Policyholder | 2026-11-28 | 9 ft (2.743 m), 1 door. Gross wall area 33.45 m² (360 ft²) |
| Door and window sizes | Policyholder | | Optional (wall area is gross) |

`items.csv` rows are still the photo draft and haven't been checked against the real objects.

## Approximate spine sizes (policyholder, 2026-11-28)

| Class | Thickness | Height |
|---|---|---|
| Big books | 1–1.5 in (2.5–3.8 cm) | 9 in (22.9 cm) |
| Small books | about 0.5 in (1.3 cm) | 8 in (20.3 cm) |

At the policyholder's request, these classes are now written into `books.csv`:
- Big books get 22.9 cm × 3.2 cm (thickness is the midpoint of 1–1.5 in).
- Small books get 20.3 cm × 1.3 cm.
- Claude assigned each book to a class from the shelf close-up: big = Hooked, Sapiens, Thinking Fast and Slow, When to Jump, Ultralearning; small = Ikigai, The 22 Immutable Laws of Marketing, the Tamil book.

**Caveat:** these are class estimates, not per-book tape measurements (each row's `notes` says so). A thickness range of 1–1.5 in is already ±20% around its midpoint, wider than the 15% bar. Spine scores against these values show whether the system is in the right size range, not whether it meets the bar. Replace them with tape measurements before reporting final results.
Remove the marker once you've checked a row. No dimension or price was estimated from a photo: those columns stay blank until measured or looked up.

## Price lookup log (2026-11-28, Google Shopping via SerpAPI, US/USD)

Claude ran 13 searches (8 first tries, 5 retries) and picked offers by judgement. The policyholder should check these.

| Book | New (replacement) | Used | Outcome |
|---|---|---|---|
| Sapiens | $21.99 Barnes & Noble | $12.95 mercari (pre-owned) | Priced |
| Ikigai | $16.99 Barnes & Noble | $5.87 AbeBooks.co.uk (pre-owned) | Priced |
| The 22 Immutable Laws of Marketing | $19.73 eBay (new) | $4.79 AbeBooks.co.uk (pre-owned) | Priced; a signed copy at $14.95 was ignored |
| Ultralearning | $25.12 Blackwell's | none found | New only; format not stated |
| Hooked | none | none | Only ebooks, audiobooks, summaries, a 2-book set and bulk packs; the retry returned unrelated murder mysteries |
| Thinking, Fast and Slow | none | none | Both searches returned unrelated books |
| When to Jump | none | none | Returned the **same** unrelated list as the Hooked retry |
| இந்தியாவில் சாதிகள் (Tamil) | none | none | Only English editions of *Castes in India* found; different edition, so not used |

Only 4 of the 15 required prices exist. The 8-book shelf can't supply 15, and 4 books here have no usable Google Shopping offer at all.

**Lessons for the pricing stage (Phase 5):**
- Google Shopping alone is unreliable for books. Many results are other formats (ebook, audiobook, summary, bulk, foreign edition, signed copy), and some queries return completely unrelated items, even identical lists for different queries.
- The pricing code must: resolve an ISBN first; match title and author on every offer; reject non-physical formats, bulk packs and signed copies; and fall back to other SerpAPI engines (eBay for used, Amazon or Google Books for new).
- When nothing passes those checks, leave the price blank and send the book to the review queue.

## Assumptions made while drafting

- **Shelf labels:** `A` is the 5-tier bookshelf, the only unit holding books. `A1` is its top shelf, with positions counted from the left.
- **Library books:** *When to Jump* and *Ultralearning* carry library call-number labels, so they're probably not the policyholder's property. They're still counted (the camera will see them), and the packet should leave them out of the claim when the user says "those are not mine". This is a good live test of the voice-correction requirement.
- **Tamil-language book:** *இந்தியாவில் சாதிகள்* (*Castes in India*, by Dr B. R. Ambedkar) is kept with its original script. It's a hard case for catalogue matching.
- **Left out of `items.csv` as personal effects or consumables, not contents to value:** lotion and toiletries, food (the snack bag and the jar on shelf 2), paper towels, cap, backpack, shoes, clothes, bedding, the paper calendar, the UIC sign, cups and bowl. Add any of them back if you want them claimed.
- **Two objects that might be books (please check):**
  - a black item lying flat in front of the books on A1, which looks like a wallet or passport holder with a notebook (yellow page edges);
  - a flat maroon-and-white box on the third shelf (text "…ROLL").

  If either is a book, add a row for it.
- **Windows:** photos 3 and 4 show two different windows (confirmed by the policyholder). Doors still need counting: the doors in photos 1 and 2 may be the same one.

## Gaps against the brief

| Requirement | Now | Needed |
|---|---|---|
| Books | 8 | at least 60 |
| Shelving units holding books | 1 | at least 2 |
| Non-book items | 24 | at least 8 (met) |
| Measured spines | 0 | 20 |
| Hand-checked prices | 0 | 15 |

## Measured spines (policyholder, 2026-11-29)

| Book | Height | Thickness |
|---|---|---|
| Hooked, Sapiens, Ikigai, 22 Laws, Thinking Fast and Slow | 7.75 in | 1, 1, 0.5, 0.5, 1.5 in |
| The Tamil book | 8.5 in | 0.25 in |
| When to Jump | 9.5 in | 1 in |
| Ultralearning | 9.25 in | 1 in |

These replace the earlier size-class estimates in `books.csv`. Thicknesses were given in steps of 1/4 in, so for a 1 in book the rounding alone can be up to ±12%. A millimetre ruler reading on a few books would separate measurement error from rounding.

Re-measured in millimetres (2026-11-29): Sapiens 3.0 cm, Ultralearning 2.5 cm, Tamil book "slightly less than 1 cm" (recorded as 0.95 cm). The other five thicknesses are still the 1/4-inch readings.
