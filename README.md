# Library Contents Claim Agent

Live voice-and-vision agent that inventories, measures and prices a home library in one camera sweep and produces a traceable `claim_packet.json` plus a readable report.

Status: Phase 2b (live sweep bridge). The iOS capture app is next.

## Setup

```bash
uv sync
cp .env.example .env   # add GOOGLE_API_KEY (optionally GOOGLE_API_KEY2 as a fallback) and SERPAPI_API_KEY
uv run pytest
```

## Run a live sweep (browser test client)

```bash
uv run uvicorn claimagent.app.server:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000, press **Start sweep**, and allow the microphone and camera.
- The agent talks you through the sweep.
- Full-resolution keyframes are saved to `data/sweeps/<id>/frames/` and checked for blur, glare and darkness.
- The live inventory panel fills in as shelves are logged and items are seen.

## Run a sweep from the iPhone (LiDAR + RoomPlan)

The iOS app in `ios/` runs one RoomPlan scan for the whole sweep. That gives:
- the room geometry;
- every camera frame with LiDAR depth, intrinsics and camera pose;
- live voice with the agent.

Faces are blurred on the phone (Apple Vision) before anything is uploaded.

1. Start the server on your local network:
   ```bash
   uv run uvicorn claimagent.app.server:app --host 0.0.0.0 --port 8000
   ```
2. Open `ios/LibrarySweep.xcodeproj` in Xcode. Under **Signing & Capabilities**, choose your team, connect the iPhone, and run.
3. In the app, enter `http://<your-mac-ip>:8000` (find the IP with `ipconfig getifaddr en0`) and press **Start sweep**.

Requires an iPhone or iPad with LiDAR (Pro models).

Check the Gemini Live connection on its own (uses one Live session):

```bash
uv run python scripts/live_smoke.py
```

Score a packet against hand-collected ground truth (see [ground_truth/README.md](ground_truth/README.md)):

```bash
uv run python -m claimagent.eval <claim_packet.json> ground_truth/ -v
```

## Layout

| Path | Stage |
|---|---|
| `claimagent/app` | Live voice bridge and web client |
| `claimagent/capture` | Keyframe store, blur/glare scoring |
| `claimagent/identify` | Spine detection, reading, catalogue matching |
| `claimagent/measure` | Metric scale, spine dimensions, room geometry |
| `claimagent/price` | Price adapters, FX, appraisal rules |
| `claimagent/packet` | Packet schema, totals (computed in code), report |
| `claimagent/eval` | Scoring against ground truth |

## Reference app

Built after studying the [Insurance Claim Live Agent Team](https://github.com/Shubhamsaboo/awesome-llm-apps/tree/main/voice_ai_agents/insurance_claim_live_agent_team) example. It is kept locally in `reference/` (git-ignored) for comparison only and is not part of this repository.
