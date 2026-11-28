# Library Contents Claim Agent

Live voice-and-vision agent that inventories, measures and prices a home library in one camera sweep and produces a traceable `claim_packet.json` plus a readable report.

Status: Phase 0 (scaffold).

## Setup

```bash
uv sync
cp .env.example .env   # add GOOGLE_API_KEY and SERPAPI_API_KEY
uv run pytest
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
