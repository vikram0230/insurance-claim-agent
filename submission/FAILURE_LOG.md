# Failure log

## 1. The agent could not hear the user, and the user could not hear the agent (iPhone)
- **What happened:** on the first phone sweeps, no user speech reached Gemini and no agent audio played. The agent kept asking "is US/USD right?" and the sweep became an undirected room scan with no readable spines.
- **Root cause (two, found from device logs and server counters):**
  1. `AVAudioConverter` (48 kHz Float32 → 16 kHz PCM16), fed one tap buffer per call, produced zero output chunks.
  2. When the camera and RoomPlan session took over the audio session, iOS fired route changes (reasons 3 and 8) and **silently stopped `AVAudioEngine`**, taking the mic tap and the speaker with it.
- **Fix:** a plain linear resampler; observe `AVAudioEngineConfigurationChange` and interruptions and restart the engine; ask for mic permission explicitly; an on-screen mic meter.
- **Measured:** 0 s → 132 s of mic audio received per sweep (290 chunks at speech level); the conversation worked both ways.

## 2. A confident wrong title (Tamil spine)
- **What happened:** the vision model read the Tamil spine "இந்தியாவில் சாதிகள்" (*Castes in India*) as a different, real-looking Tamil title, "மகாபாரதம் சபாபர்வம்", marked **clear**. Another frame put Dale Carnegie's name on it. One such line is 12.5% "confidently wrong" on an 8-book shelf (bar ≤3%).
- **Root cause:** a single model read was trusted as identification.
- **Fix:** identification is decided in code: a title needs ≥2 agreeing reads from different frames **and** a catalogue match on title **and** author. Otherwise the line is `unidentified` with no title, its dimensions kept, and it goes to review.
- **Measured:** 7/8 correct, **0 confidently wrong**; the Tamil book is unidentified.

## 3. Spine thickness too large (still failing)
- **What happened:** thickness came out 20–40% high against the policyholder's measurements while height was within 4%.
- **Root cause:** the error was an additive 3–7 mm per spine, not a percentage. The edge search took the strongest gradient, which often lay on the far side of the dark gap between two books, so each spine absorbed a gap. Viewing angle was ruled out (correlation 0.13) and scale was ruled out (height errors unbiased).
- **Tried:**

  | Method | Thickness error | Outcome |
  |---|---|---|
  | Edges from the LiDAR depth profile | 117–216% | Rejected: packed spines are coplanar and the gaps are below depth resolution |
  | Inner-edge rule: strong edge nearest the spine centre | bias +2.8 mm → −0.4 mm | Adopted |

- **Measured:** thickness mean abs error **28.3% → 17.6%**; shelf run 17.6 cm vs 17.9 cm (−1.6%). Still above the 15% bar. Worst: the 1 cm Tamil book (+37%). Next: a higher-resolution close-up keyframe per shelf (4K still from ARKit) and a model-assisted spine-boundary pass on the crop.

## Also found and fixed (with measurements)
- **Over-coaching:** 15 → 5 blur prompts on the same recorded sweep (needs 2 consecutive bad frames, 20 s cooldown, notices held while either side is talking).
- **The agent claimed "packet drafted" after a failure** (seen in the reference app and in our first sweep). Progress now comes only from code-owned state, and `end_sweep` refuses while there are coverage gaps or unless the user's own words say "done".
- **Book prices:** six rounds of offer-filter fixes from real bad offers (foreign editions, same-title different books, audiobook apps, collector copies at £458–£1,145, junk query results).

## 4. A failed stage reported as zero (final sweep)
- **What happened:** in the final end-to-end sweep, all 8 item frames failed. The packet and the spoken read-back said "0 other items", as if the room were empty.
- **Root cause:** free-tier daily quotas are per key and per model. After `gemini-3.8-flash` was spent on keys 1 and 2, the fallback treated the whole key as spent and never tried `gemini-3.5-flash` on key 2. Separately, a stage failure was not surfaced in the packet.
- **Fix:** quotas are tracked per (key, model); the best model is tried on every key before falling back (4 vision models, 3 keys); detections are saved per frame so a re-run completes only the missing frames; a failed stage adds a review entry and changes the read-back to "incomplete".
- **Measured:** a re-run completed all 8 frames (key 3, `gemini-3.5-flash`, 7–83 s each). Items went from 0/24 to 21/24.

## Price stability (final sweep)
The same shelf priced differently on a second sweep, because slightly different catalogue titles produced different queries and new offers. Foreign-edition booksellers with English-looking titles ("Online Persian Store" $54.77, an Arabic-script bookshop $9.00, diamondbooks.in $2.68) and marketplace "new" listings (Whatnot $4.00) got through. Fixed: such sellers are rejected; replacement cost needs ≥2 retail offers (marketplaces count for used value only). Price error went from 36.4% to 16.8%. Sapiens new is still −46%: the only retail offers returned were $5.99 and $17.95. Left as found rather than tuned further.

## Cost and latency per sweep (sweep 20261129-002307; free-tier API keys)

| Stage | Measured | Usage |
|---|---|---|
| Live sweep | 108 s | Gemini Live audio + 1 fps video (not priced here) |
| Spine + item vision | 16 calls, **1,121 s sequential** (median 64 s, max 230 s; free-tier 503/504 fallbacks) | 22,152 in + 6,834 out tokens |
| Catalogue match | 7 lookups, 1.7 s | free |
| Measure | 0.1 s | — |
| Price | ~30 SerpAPI searches on a fresh run, ~2 s each | — |
| Packet + report | < 1 s | — |

- **Estimated cost:** vision ≈ $0.10 (at $1.50 / $9.00 per M tokens for Gemini 3.5 Flash, third-party listed price, unverified on Google's page) + SerpAPI ≈ $0.45 (Developer plan, $0.015/search) ≈ **$0.55 per sweep**, excluding Live audio.
- **Time to packet:** final live sweep **597.7 s** (all item frames had failed on quota; the re-run took 299.5 s). **Not met on the free tier** (≈19 min, dominated by vision latency). Calls are independent and `VISION_CONCURRENCY` runs them in parallel on a paid key; time to packet on a paid key has **not been measured**.

## With two more weeks
- Measure time to packet on a paid key, and start spine reading **during** the sweep as shelves are logged.
- 4K close-up keyframes for spines; a spine-boundary pass on crops; recapture prompts driven by unread spines, not just blur.
- An eBay sold-listings source for used values; ISBN-level edition matching from spine publisher logos.
- Grow the test set to the brief's 60+ books on 2+ units, and report per-shelf accuracy.
