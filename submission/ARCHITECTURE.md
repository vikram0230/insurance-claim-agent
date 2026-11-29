# Architecture

![System architecture](architecture.svg)

Data flow in detail:

```mermaid
flowchart LR
  subgraph Phone["iPhone app (Swift, iOS 17+, LiDAR)"]
    RP["RoomPlan scan<br/>(walls, floor, openings, furniture)"]
    AR["ARKit frames<br/>image + LiDAR depth + intrinsics + pose"]
    FB["Apple Vision<br/>face blur on device"]
    AU["Mic / speaker<br/>PCM16 16 kHz in, 24 kHz out"]
  end
  subgraph Server["Mac server (Python, FastAPI)"]
    WS["Live bridge<br/>(WebSocket)"]
    KS["Keyframe store<br/>+ blur/glare/distance checks"]
    SS["Sweep state<br/>(code-owned)"]
    P["Background pipeline<br/>after Finish"]
  end
  GL["Gemini Live<br/>voice + video"]
  AR --> FB --> KS
  FB -- 1 fps, 640 px --> WS
  AU <--> WS <--> GL
  GL -- tool calls --> SS
  KS -- coaching notices --> WS
  RP -- CapturedRoom JSON --> P
  KS --> P
  P --> ID["Identify<br/>Gemini Flash: spines + items"] --> FU["3D fuse<br/>(depth + pose)"] --> CAT["Catalogue match<br/>Open Library / Google Books"]
  P --> ME["Measure<br/>LiDAR spines, RoomPlan room"]
  CAT --> PR["Price<br/>SerpAPI Google Shopping + ECB FX"]
  ME --> PK["claim_packet.json<br/>totals in code"]
  PR --> PK --> RE["report.html"]
  PK -- summary --> WS
```

## Who does what

| Step | Model or code | Output |
|---|---|---|
| Talk to the policyholder and direct the sweep | **Gemini 3.8 Live** (fallback: 3.1 Flash Live) | Tool calls only: `log_shelf`, `request_recapture`, `record_user_fact`, `note_sighting`, `get_sweep_status`, `end_sweep` |
| Capture coaching (blur, glare, dark, too far) | **Code**: Laplacian variance, glare fraction, LiDAR centre depth | APP NOTICE to the agent; it may not report progress that code has not recorded |
| Find and read spines | **Gemini 3.8 / 3.5 Flash** vision, structured output, verbatim text only | `identify/detections.json` |
| One record per physical book; shelf and position | **Code**: back-projection with LiDAR depth, intrinsics and ARKit pose | `identify/books.json` |
| Identify the work | **Code**: Open Library → Google Books; needs ≥2 agreeing reads and a title + author match, otherwise unidentified | match evidence with URL and time |
| Non-book items | **Gemini Flash** (category, description, legible brand); **code** merges in 3D | `identify/items.json` |
| Spine size, shelf run | **Code**: px × LiDAR depth / focal length; inner-edge refinement | `measure/spines.json` |
| Room size and areas | **Code** on the **Apple RoomPlan** export | `measure/room.json` |
| Prices | **Code** on SerpAPI Google Shopping listings; ECB rates (Frankfurter) for conversion | `price/*.json` with URL, date and condition |
| Appraisal and exclusions | **Code** rules (signed/first edition/rare said by the user; > $250; art unless "print"; "not mine") | statuses + review queue |
| Totals, review queue, report | **Code** | `claim_packet.json`, `report.html` |
| Read-back | Summary **built in code**; the live agent reads it | spoken |

No language model produces a price, a measurement or a total.

## Metric scale
- **Spines:** each spine's LiDAR depth (median inside its box) × pixel size / the frame's focal length. Height comes from the box; thickness from refined image edges.
- **Room:** Apple RoomPlan builds the room from the same LiDAR sweep. Floor area is the floor polygon (so L-shaped rooms work); wall area is the gross sum of width × height; shelved wall area is the face of storage units that contain the identified books. RoomPlan and ARKit share coordinates (verified: all books fall inside the bookcase box).
- There is no separate measuring pass and no reference object.

## Prices
- **Source:** Google Shopping (SerpAPI) in the policyholder's market.
- **Filter:** each offer must be a physical copy of the same book, in the same language, not a collector's edition.
- **Calculation:** replacement = robust median of matching new offers; used = robust median of pre-owned offers, with condition "good (median of pre-owned listings)". The cited offer is the one nearest the median.
- **Gaps:** no local offer → another market, converted at a dated ECB rate and marked `converted`. No offer at all → blank, excluded from totals, sent to review.
- **Items:** legible brand → single median price; otherwise a sourced interquartile range citing both ends.
- **Locale:** `CLAIM_COUNTRY` / `CLAIM_CURRENCY` are settings; the packet includes the same books repriced for a second country.
