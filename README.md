# Library Contents Claim Agent

A live voice-and-vision insurance agent that inventories, measures and prices a home library in **one camera sweep**. The policyholder walks the room with an iPhone while talking to the agent. At the end they get a traceable `claim_packet.json` and a readable `report.html`: every book and item, each tied to a saved frame and a dated price source, plus room dimensions and areas.

| Document | What it covers |
|---|---|
| [submission/ARCHITECTURE.md](submission/ARCHITECTURE.md) | Pipeline, which model does what, where scale and prices come from |
| [submission/RESULTS.md](submission/RESULTS.md) | Ground truth vs system, per pass bar |
| [submission/FAILURE_LOG.md](submission/FAILURE_LOG.md) | Three worst errors and root causes; cost and latency |
| [ground_truth/](ground_truth/) | Hand-collected ground truth and how it was collected |

## Quick start (about 10 minutes)

Requirements: macOS, Python 3.12 with [uv](https://docs.astral.sh/uv/); for a real sweep, Xcode 16+ and an iPhone or iPad **with LiDAR** (Pro models).

```bash
git clone <this repo> && cd insurance-claim-agent
uv sync
cp .env.example .env        # add GOOGLE_API_KEY and SERPAPI_API_KEY
uv run pytest               # 79 offline tests, no API calls
```

### 1. Start the server
```bash
uv run uvicorn claimagent.app.server:app --host 0.0.0.0 --port 8000
```

### 2a. Sweep with the iPhone (LiDAR, RoomPlan)
1. Open `ios/LibrarySweep.xcodeproj` in Xcode → target **LibrarySweep** → **Signing & Capabilities** → pick your team (a free Apple ID works; change the bundle ID if it's taken).
2. Connect the iPhone, enable Developer Mode, press Run. On first launch, trust the developer under Settings → General → VPN & Device Management.
3. In the app, enter `http://<mac-ip>:8000` (`ipconfig getifaddr en0`), tap **Check**, allow camera, microphone and local network, then **Start sweep**.
4. Follow the agent: top shelf to bottom, about an arm's length from the books, then one slow pan of the walls and floor. Say "I'm done".

The packet is built automatically after the sweep. The agent reads back a summary, and the app shows **Open report**.

### 2b. Or try it in a browser (no LiDAR, so no measurement)
Open http://127.0.0.1:8000 and press **Start sweep**. This is for checking the live agent only.

### 3. Re-run stages or score
```bash
uv run python -m claimagent.pipeline <sweep_id> [--reuse]   # everything after the sweep
uv run python -m claimagent.identify <sweep_id> [--reuse]   # books: select, detect, fuse, match
uv run python -m claimagent.measure  <sweep_id>             # spines and room
uv run python -m claimagent.price    <sweep_id>             # prices + second-country proof
uv run python -m claimagent.packet   <sweep_id>             # claim_packet.json
uv run python -m claimagent.report   <sweep_id>             # report.html
uv run python -m claimagent.eval data/sweeps/<id>/claim_packet.json ground_truth/ -v
```
Outputs go to `data/sweeps/<id>/`, which the server also serves at `http://<mac-ip>:8000/sweeps/<id>/report.html`. `--reuse` re-runs from saved model outputs at no API cost.

## Configuration (`.env`)

| Variable | Purpose |
|---|---|
| `GOOGLE_API_KEY` (+ optional `GOOGLE_API_KEY2`) | Gemini; the second key is used when the first key's daily quota is spent |
| `SERPAPI_API_KEY` | Price lookups (Google Shopping) |
| `CLAIM_COUNTRY`, `CLAIM_CURRENCY` | Policyholder market (default US/USD) |
| `CLAIM_SECOND_COUNTRY`, `CLAIM_SECOND_CURRENCY` | Second market for the locale proof (default GB/GBP) |
| `GEMINI_LIVE_MODEL`, `GEMINI_VISION_MODEL` | Comma-separated fallback lists |
| `VISION_CONCURRENCY` | Parallel vision calls (1 for free tier; 4–8 with a paid key) |
| `APPRAISAL_THRESHOLD` | Value above which a book needs a human appraiser (default 250) |
| `GEMINI_USD_PER_M_INPUT/OUTPUT`, `SERPAPI_USD_PER_SEARCH` | Unit prices for the cost report (left unset unless you supply them) |

## Layout

| Path | Stage |
|---|---|
| `ios/` | iPhone capture app: RoomPlan, LiDAR keyframes, on-device face blur, live audio |
| `claimagent/app` | Live bridge to Gemini Live, sweep state, coaching, server |
| `claimagent/capture` | Keyframe store, frame quality |
| `claimagent/identify` | Frame selection, spine and item detection, 3D fusion, catalogue matching |
| `claimagent/measure` | Pixel ↔ metric geometry, spine sizes, room from RoomPlan |
| `claimagent/price` | SerpAPI offers and filters, FX, appraisal rules, item ranges |
| `claimagent/packet` | Packet schema (evidence rules), totals in code, builder |
| `claimagent/report.py`, `claimagent/pipeline.py` | Report; end-to-end run with timings and cost |
| `claimagent/eval` | Scoring against ground truth |

## The reference app: kept, changed, threw away
Built after running [Insurance Claim Live Agent Team](https://github.com/Shubhamsaboo/awesome-llm-apps/tree/main/voice_ai_agents/insurance_claim_live_agent_team). Our test run of it: it read spine titles when asked, but never counted, never coached the capture, and said "your claim packet is now drafted" after its background update had timed out.

- **Kept:** WebSocket bridge to Gemini Live, non-blocking tools with idle/interrupt scheduling, a separate verifier for what the camera saw, the "model extracts into a schema, code decides" split, revision-safe state.
- **Changed:**
  - The camera feed is split: low-rate frames go to the voice model, while LiDAR keyframes with pose go to background stages.
  - Progress the agent may report comes only from code-owned state.
  - Stages are incremental and per item, not a full re-run per turn.
  - The prompt and tools direct the sweep (shelves, re-capture, corrections, original-or-print).
- **Threw away:** policy lookup, incident sketches, avatar, fraud/safety gates.

## Tools used
- Gemini 3.8 Live, Gemini 3.8 / 3.5 Flash.
- Apple RoomPlan, ARKit and Vision.
- Open Library and Google Books.
- SerpAPI and Frankfurter (ECB rates).
- Code written with Claude Code (Anthropic).
