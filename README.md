# Library Contents Claim Agent

A live voice-and-vision insurance agent that inventories, measures and prices a home library in **one continuous camera sweep**.

The policyholder walks the room with an iPhone while talking to the agent. The agent directs the capture: it asks them to slow down, step closer or re-cover a shelf, and it asks what video can't answer ("is that portrait an original or a print?"). The inventory fills in on screen as they go.

When they say they are done, background stages identify, measure and price everything. The result is a `claim_packet.json` and a readable `report.html`. Every number traces back to a saved frame, and every price to a URL and retrieval date.

![System architecture](submission/architecture.svg)

## Deliverables

| # | Deliverable | Where |
|---|---|---|
| 1 | Repository, runnable from this README | this repo · [`.env.example`](.env.example) · no secrets committed |
| 2 | Demo video (one take, ≤ 6 min) | _link added on submission_ |
| 3 | Claim packet + report + referenced frames | `data/sweeps/<demo sweep id>/`, _added with the video_ |
| 4 | Ground truth and results | [`ground_truth/`](ground_truth/) and [`submission/RESULTS.md`](submission/RESULTS.md) |
| 5 | Architecture note (one page) | [`submission/ARCHITECTURE.md`](submission/ARCHITECTURE.md) |
| 6 | Failure log with cost and latency (one page) | [`submission/FAILURE_LOG.md`](submission/FAILURE_LOG.md) |

## Results at a glance

These are from the final end-to-end phone sweep `20261129-035600-e586a9`: iPhone 14 Pro, 144 s sweep, 95 keyframes. The packet was scored by `claimagent.eval` against hand-collected ground truth. Full tables, the earlier sweep and the limits are in [RESULTS.md](submission/RESULTS.md).

| Measure | Pass bar | Ours | Result |
|---|---|---|---|
| Book count | within 5% | 8 / 8 | **PASS** |
| Titles | ≥ 70% correct, ≤ 3% confidently wrong | 75% correct, 0% wrong (2 left unidentified, not guessed) | **PASS** |
| Spine dimensions | within 15% | height 7.9%, thickness 10.8% mean error | within the bar, but on 8 of the 20 required spines |
| Book prices | within 25% | 16.8% mean error | within the bar, but on 4 of the 15 required prices |
| Non-book items | ≥ 80% found | 21 / 24 (87.5%) | **PASS** |
| Floor area | within 10% | −9.8% | **PASS** |
| Wall area | within 15% | −4.1% | **PASS** |
| Time to packet | < 5 min | 597.7 s on free-tier keys | **FAIL** (see [failure log](submission/FAILURE_LOG.md)) |

> **Honest scope:** the test room has **8 books on one bookcase and 24 other items**. The brief asks for at least 60 books on at least 2 units, so the count and title results come from a small sample. Every figure is from the full packet; nothing was dropped to look better.

## How it works

The diagram above shows the components. Here is the path through them, in order.

1. **Capture (iPhone).**
   - One RoomPlan/ARKit session on a LiDAR iPhone gives every frame its image, depth map, camera intrinsics and pose, plus the room's walls, floor and openings.
   - Faces are blurred on the phone (Apple Vision) before anything is sent.
   - A keyframe is saved every 1.5 s. A 1 fps, 640 px stream goes to the voice agent.
2. **Live agent (server + Gemini Live).**
   - The agent talks and acts only through tools: `log_shelf`, `request_recapture`, `record_user_fact`, `note_sighting`, `get_sweep_status` and `end_sweep`.
   - Code checks each keyframe for blur, glare, darkness and distance, and sends the agent a notice so it can coach while the user is still standing there.
   - Progress, coverage and "are we done" live in **code-owned sweep state**, so the agent cannot claim work that didn't happen.
   - `end_sweep` refuses while shelves are uncovered, unless the user insists.
3. **Background pipeline (after the user says done).** Each stage is separate and writes its own JSON:
   - **Perceive:** Gemini Flash reads spines and items, verbatim text only, as structured output.
   - **Fuse:** LiDAR depth and pose put every read into one 3D record per physical book, with its shelf and position.
   - **Identify:** a title needs ≥ 2 agreeing reads *and* a catalogue match on title + author (Open Library → Google Books). Otherwise the book is `unidentified`: dimensions kept, no title, sent to review.
   - **Measure:** spine size = pixels × LiDAR depth ÷ focal length. Room size comes from RoomPlan's floor polygon and walls.
   - **Price:** local Google Shopping offers via SerpAPI. Offers are filtered to physical copies of the same book in the same language. Replacement and used values are each a robust median, and every price keeps its URL and retrieval date. When the local market has no price, it is converted from another market at a dated ECB rate (Frankfurter) and marked `converted`. Rare, signed, above-threshold and art lines become `needs_appraisal` and are never auto-priced.
   - **Packet:** a Pydantic schema enforces the evidence rules. Totals are computed in code from the lines, and uncertain lines go to the review queue with a reason.
   - **Report:** an HTML page with spine crops, source links, the review queue, the locale proof, and latency and cost. The spoken read-back is built in code from the packet and read aloud by the agent.

**Metric scale** comes from LiDAR depth and RoomPlan, captured in the same sweep: no reference object and no separate measuring pass. **No language model writes a price, a measurement or a total.** The model-by-step table is in [ARCHITECTURE.md](submission/ARCHITECTURE.md).

## Quick start (about 10 minutes)

**You need:**
- macOS with Python 3.12 and [uv](https://docs.astral.sh/uv/).
- A [Google AI Studio](https://aistudio.google.com/apikey) key (Gemini) and a [SerpAPI](https://serpapi.com/) key.
- For a real sweep: Xcode 16+ and an iPhone or iPad **with LiDAR** (Pro models), iOS 17+.

**Do you need Xcode?** Only to build the iPhone app.

| What the machine does | Needs |
|---|---|
| Server, pipeline, scoring, tests | Python 3.12 and `uv` only. No Xcode. |
| Build and install the iPhone app | Xcode. The iOS SDK ships with it. |
| iOS Simulator | Not needed. RoomPlan and LiDAR depth don't work in the Simulator, so use a real LiDAR iPhone. |

- When Xcode first asks which platforms to download, you can skip the iOS Simulator runtime (several GB).
- If a build for the phone fails with "iOS xx is not installed", download the iOS platform from Xcode → Settings → Components, or run `xcodebuild -downloadPlatform iOS`.
- If the app is already installed on the phone, another Mac only needs to run the server: enter that Mac's IP in the app. Builds signed with a free Apple ID expire after 7 days and must then be reinstalled from a Mac with Xcode.

```bash
git clone https://github.com/vikram0230/insurance-claim-agent.git
cd insurance-claim-agent
uv sync
cp .env.example .env        # set GOOGLE_API_KEY and SERPAPI_API_KEY
uv run pytest               # 88 offline tests, no API calls
```

### 1. Start the server

```bash
uv run uvicorn claimagent.app.server:app --host 0.0.0.0 --port 8000
```

### 2. Run a sweep on the iPhone (full system: LiDAR and RoomPlan)

1. Open `ios/LibrarySweep.xcodeproj` in Xcode. Select the target **LibrarySweep** → **Signing & Capabilities** and pick your team. A free Apple ID works; change the bundle ID if it is taken.
2. Connect the iPhone, turn on Developer Mode, and press **Run**. On first launch, trust the developer under *Settings → General → VPN & Device Management*.
3. Put the phone on the same Wi-Fi as the Mac. In the app, enter `http://<mac-ip>:8000` (find the IP with `ipconfig getifaddr en0`) and tap **Check**. Allow camera, microphone and local network, then tap **Start sweep**.
4. Follow the agent:
   - Confirm your country and currency.
   - Pan each shelf top to bottom at about arm's length.
   - Pan the walls and floor once, slowly.
   - Answer its questions, then say **"I'm done"**.

The packet builds automatically. The agent reads back a summary and the app shows **Open report**. Everything is saved under `data/sweeps/<sweep id>/`, and the report is also served at `http://<mac-ip>:8000/sweeps/<sweep id>/report.html`.

### 2b. Or try the agent in a browser (no LiDAR, so no measurements)

Open <http://127.0.0.1:8000> and press **Start sweep**. This exercises the live conversation and coaching only.

**What works on a Mac without an iPhone:**

| Works | Doesn't work (needs LiDAR depth or RoomPlan) |
|---|---|
| Voice conversation: greeting, country and currency, questions, corrections | **Books:** frames without depth are not selected for spine reading (`claimagent/identify/frames.py`), so the packet has 0 books |
| Blur, glare and darkness coaching | **Spine sizes and shelf run:** pixels × depth ÷ focal length, so left blank |
| Logging shelves; the agent won't end until you say you're done | **Room size and areas:** come only from RoomPlan, so left blank |
| Server, tests, scoring, and re-running the pipeline on sweeps captured on an iPhone | **Item dimensions:** items may be found, but are marked "not measured (no depth)" |

A browser sweep is for demoing the conversation. A real claim packet needs a capture from a LiDAR iPhone or iPad. Blank fields are deliberate: without depth, the system leaves a measurement empty rather than guess it.

### 3. Re-run any stage, or score a packet

```bash
uv run python -m claimagent.pipeline <sweep_id> [--reuse]   # every stage after the sweep, timed
uv run python -m claimagent.identify <sweep_id> [--reuse]   # books: select, detect, fuse, match
uv run python -m claimagent.measure  <sweep_id>             # spine sizes, shelf run, room
uv run python -m claimagent.price    <sweep_id>             # prices + second-country proof
uv run python -m claimagent.packet   <sweep_id>             # claim_packet.json
uv run python -m claimagent.report   <sweep_id>             # report.html
uv run python -m claimagent.eval data/sweeps/<sweep_id>/claim_packet.json ground_truth/ -v
```

`pipeline --reuse` re-runs from saved model outputs and cached prices: it makes no Gemini calls and no SerpAPI searches, and a price that isn't cached is left for review. Catalogue, price and FX lookups are cached in `data/cache/` (catalogue 30 days, prices 7 days, FX 1 day).

## What a sweep produces

```
data/sweeps/<sweep id>/
  sweep.json            device, duration, country/currency, shelves logged, user facts, tool log
  frames/               every keyframe: NNNNNN.jpg + .depth.f32 (LiDAR) + .json (intrinsics, pose); frame_refs point here
  room_capture.json     RoomPlan export
  identify/             detections.json, books.json, items.json
  measure/              spines.json, room.json
  price/                books.json, items.json, locale_proof.json, run.json
  claim_packet.json     the output contract (fields added, none dropped)
  report.html           human-readable report, with report_assets/ spine crops
  pipeline_run.json     latency per stage, vision calls and tokens, SerpAPI searches, cost estimate
```

## Configuration (`.env`)

| Variable | Purpose |
|---|---|
| `GOOGLE_API_KEY`, `GOOGLE_API_KEY2` … `GOOGLE_API_KEY10` | Gemini keys. Quota is tracked per (key, model); a spent pair is skipped |
| `GOOGLE_API_KEY_ORDER` | Which keys to try first, e.g. `3,1,2` |
| `SERPAPI_API_KEY` | Price lookups (Google Shopping) |
| `CLAIM_COUNTRY`, `CLAIM_CURRENCY` | Policyholder market (default `US` / `USD`) |
| `CLAIM_SECOND_COUNTRY`, `CLAIM_SECOND_CURRENCY` | Second market for the locale proof (default `GB` / `GBP`) |
| `LOCALE_PROOF` | `1` to reprice up to 10 books for the second market in the automatic pipeline |
| `GEMINI_LIVE_MODEL`, `GEMINI_VISION_MODEL` | Comma-separated fallback lists, best first |
| `VISION_CONCURRENCY` | Parallel vision requests (1 on the free tier; 4–8 on a paid key) |
| `VISION_BATCH` | Frames per vision request (default 1) |
| `APPRAISAL_THRESHOLD` | Book value above which a human appraiser is required (default 250) |
| `GEMINI_USD_PER_M_INPUT`, `GEMINI_USD_PER_M_OUTPUT`, `SERPAPI_USD_PER_SEARCH` | Unit prices for the cost report. Not hard-coded; copy them from your plan |

## Cost and latency

- **Cost:** about **$0.55 per sweep** (vision ≈ $0.10, SerpAPI ≈ $0.45), excluding Gemini Live audio.
- **Latency:** the live sweep itself took 108–144 s. Measure, packet and report each take under 1 s, and catalogue lookups about 2 s.
- **Time to packet:** dominated by vision calls on free-tier keys (503s, 429s and fallbacks). It missed the 5-minute bar, at 597.7 s. Calls are independent and run in parallel with `VISION_CONCURRENCY` on a paid key, but that has not been measured. Per-stage numbers are in the [failure log](submission/FAILURE_LOG.md) and in each sweep's `pipeline_run.json`.

## The reference app: kept, changed, threw away

We ran [Insurance Claim Live Agent Team](https://github.com/Shubhamsaboo/awesome-llm-apps/tree/main/voice_ai_agents/insurance_claim_live_agent_team) before writing any code. In our run it read spine titles when asked, but it never counted, never coached the capture, and said "your claim packet is now drafted" after its background update had timed out.

- **Kept:**
  - the WebSocket bridge to Gemini Live;
  - non-blocking tools with idle/interrupt scheduling;
  - a separate step that checks what the camera saw;
  - the split where the model extracts into a schema and code decides;
  - revision-safe state.
- **Changed:**
  - The camera feed is split. Low-rate frames go to the voice model; LiDAR keyframes with pose go to the background stages.
  - Progress the agent may report comes only from code-owned state.
  - Stages run per item and resume from saved outputs, instead of a full re-run per turn.
  - The prompt and tools direct the sweep: shelves, re-capture, corrections, original-or-print.
  - Identification, measurement and pricing are deterministic code around narrow model calls.
- **Threw away:** policy lookup, incident sketches, the avatar, and the fraud/safety gates. They are not needed for a contents inventory.

The reference's Google ADK agent team was replaced by plain, testable Python stages.

## Assumptions

- **Market:** US / USD for the policyholder; GB / GBP for the second-country proof. Both are settings.
- **Replacement cost** is the robust median of matching *new* retail offers, and needs ≥ 2 retail offers; marketplace listings count for used value only.
- **Used value** assumes condition "good" and is the median of pre-owned listings. We do not grade condition.
- **No price at all:** the line is left blank, excluded from totals and sent to review. Nothing is estimated.
- **Appraisal:** a book goes to a human appraiser when the user says it is signed, a first edition or rare, or when it is valued above $250. Art and portraits default to appraisal unless the user says they are prints.
- **Wall area** is gross (openings not subtracted). Net area and the openings are reported alongside it.
- **Shelved wall area** is the front face of the storage units that hold identified books.
- **Items without a legible brand** are priced as a sourced interquartile range of comparable listings. Items with a brand get a single price.
- **"One sweep"** allows the agent to ask for a re-capture of a named shelf during the pass. It never asks the user to pull books out or photograph items one by one.

## Known limits

- The test space is below the brief's minimum: 8 books on 1 unit, not 60+ on 2+ units.
- The spine and price samples are 8 and 4, against the brief's 20 and 15.
- Time to packet is over 5 minutes on free-tier keys.
- Spine thickness is the weakest measurement. Thin books (≈ 1 cm) are off by up to 37%.

Root causes and next steps are in the [failure log](submission/FAILURE_LOG.md).

## Repository layout

| Path | Stage |
|---|---|
| `ios/LibrarySweep` | iPhone capture app (Swift): RoomPlan, LiDAR keyframes, on-device face blur, live audio, inventory UI |
| `claimagent/app` | Live bridge to Gemini Live, prompts and tools, sweep state, coaching, FastAPI server, browser client |
| `claimagent/capture` | Keyframe store, frame quality checks |
| `claimagent/identify` | Frame selection, combined spine + item perception, 3D fusion, catalogue matching |
| `claimagent/measure` | Pixel ↔ metric geometry, spine sizes and shelf run, room from RoomPlan |
| `claimagent/price` | SerpAPI offers and filters, FX, appraisal rules, item ranges |
| `claimagent/packet` | Packet schema with evidence rules, totals in code, builder |
| `claimagent/pipeline.py`, `claimagent/report.py` | End-to-end run with timings and cost; HTML report |
| `claimagent/eval` | Scoring a packet against ground truth, per pass bar |
| `claimagent/llm.py`, `claimagent/config.py` | Key and model fallback, settings |
| `ground_truth/` | Hand-collected truth and how it was collected |
| `tests/` | Offline tests for every stage |
| `submission/` | Architecture note, results sheet, failure log, diagram |

## Tools and models used

- **Models:**
  - Gemini 3.8 Live for the conversation, with fallbacks to 3.1 Flash Live and 2.5 native audio.
  - Gemini 3.8 / 3.5 Flash for vision, with more Flash fallbacks.
- **Apple:** RoomPlan, ARKit (LiDAR scene depth), Vision (face blur).
- **Data:** Open Library and Google Books (catalogue); SerpAPI Google Shopping (prices); Frankfurter / ECB (exchange rates).
- **Libraries:** FastAPI, google-genai, Pydantic, NumPy, Pillow, httpx, pytest.
- **AI coding tool:** Claude Code (Anthropic) wrote code with the author, who reviewed it.

No model was trained or fine-tuned.

## Privacy

- Faces are blurred on the phone before upload.
- No people or personal documents appear in the test sweeps.
- Keys stay in `.env`, which is git-ignored, and logs print key names, never values.
- Sweeps (`data/sweeps/`) are git-ignored except the demo sweep added for submission.
- The server has no authentication. Run it only on a trusted network.
