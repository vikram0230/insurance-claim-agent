# How this ground truth was collected

| Step | By | Date | Status |
|---|---|---|---|
| 5 reference photos of the room (wardrobe, bookshelf, bed, desk, shelf close-up) | Policyholder | 2026-11-28 | Done |
| First draft of `books.csv` and `items.csv`, read from those photos | Claude (assistant), **not** the system under test | 2026-11-28 | **Draft: every row needs a human check** |
| Titles and authors checked against the physical books | Policyholder | 2026-11-28 | Done (draft markers removed from `books.csv`) |
| Approximate spine size classes (see below) | Policyholder | 2026-11-28 | Recorded; **not** per-book tape measurements |
| 20 spines measured with a tape, one by one | Policyholder | | To do (only 8 books exist so far) |
| 15 prices looked up by hand | Policyholder | | To do |
| Room size | Policyholder | 2026-11-28 | 10 ft × 10 ft (3.048 m × 3.048 m, 9.29 m² floor); 2 windows. Given as round numbers, not yet taped to the inch |
| Ceiling height, door count, door and window sizes | Policyholder | | To do; needed for wall area |

`items.csv` rows are still the photo draft and haven't been checked against the real objects.

## Approximate spine sizes (policyholder, 2026-11-28)

| Class | Thickness | Height |
|---|---|---|
| Big books | 1–1.5 in (2.5–3.8 cm) | 9 in (22.9 cm) |
| Small books | about 0.5 in (1.3 cm) | 8 in (20.3 cm) |

These are size classes, not per-book measurements. They are kept out of the `spine_height_cm` and `spine_thickness_cm` columns on purpose:
- the scoring compares each spine with its own tape measurement;
- a range such as "1–1.5 in" can't score a 15% bar fairly;
- which book is in which class hasn't been recorded.

Fill those columns per book, with a tape, for the 20-spine sample. Until then the classes serve as a sanity check (no spine should come out at, say, 40 cm).
Remove the marker once you've checked a row. No dimension or price was estimated from a photo: those columns stay blank until measured or looked up.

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
