"""Measurement stage for one sweep (runs after identification).

    uv run python -m claimagent.measure <sweep_id>

Writes data/sweeps/<id>/measure/spines.json (per-book height/thickness with per-frame
evidence, shelf runs) and measure/room.json (room dimensions and areas).
"""

from __future__ import annotations

import argparse
import json
import time

from claimagent.capture.store import KeyframeStore
from claimagent.config import settings

from .room import measure_room
from .spines import measure_book, shelf_runs


def run(sweep_id: str) -> dict:
    store = KeyframeStore(settings.sweeps_dir)
    sd = store.sweep_dir(sweep_id)
    out = sd / "measure"
    out.mkdir(parents=True, exist_ok=True)
    recs = {r.frame_ref: r for r in store.records(sweep_id)}
    books = json.loads((sd / "identify" / "books.json").read_text())

    t0 = time.monotonic()
    cache: dict = {}
    spines = []
    for b in books:
        obs = [(recs[r["frame_ref"]], r["box_2d"], r["orientation"], r.get("depth_m")) for r in b["reads"] if r.get("box_2d")]
        m = measure_book(obs, sd, cache)
        spines.append({"id": b["id"], "shelf": b["shelf"], "position": b["position"],
                       "height_cm": m.height_cm, "thickness_cm": m.thickness_cm, "n_frames": m.n_frames,
                       "method": m.method, "per_frame": m.per_frame})
    runs = shelf_runs([{"shelf": s["shelf"], "measure": s} for s in spines])
    t_spines = round(time.monotonic() - t0, 2)

    t1 = time.monotonic()
    room_path = sd / "room_capture.json"
    room = (measure_room(room_path, [b["world_center_m"] for b in books if b.get("world_center_m")])
            if room_path.exists() else {"error": "no RoomPlan export uploaded for this sweep"})
    t_room = round(time.monotonic() - t1, 2)

    result = {"spines": spines, "shelf_run_m": runs, "shelf_run_total_m": round(sum(runs.values()), 3),
              "timings_s": {"spines": t_spines, "room": t_room}}
    (out / "spines.json").write_text(json.dumps(result, indent=2))
    (out / "room.json").write_text(json.dumps(room, indent=2))
    return {"spines": result, "room": room}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m claimagent.measure")
    ap.add_argument("sweep_id")
    a = ap.parse_args(argv)
    res = run(a.sweep_id)
    for s in res["spines"]["spines"]:
        print(f"{s['id']} {s['shelf']}#{s['position']} height {s['height_cm']} cm  thickness {s['thickness_cm']} cm  ({s['n_frames']} frames)")
    print("shelf run:", res["spines"]["shelf_run_m"], "total", res["spines"]["shelf_run_total_m"], "m")
    r = res["room"]
    if "error" not in r:
        print(f"room {r['length_m']} x {r['width_m']} x {r['height_m']} m; floor {r['floor_area_m2']} m2 ({r['floor_area_ft2']} ft2); "
              f"walls {r['wall_area_m2']} m2 ({r['wall_area_ft2']} ft2); shelved {r['shelved_wall_area_m2']} m2; {r['shape']}")
    else:
        print("room:", r["error"])


if __name__ == "__main__":
    main()
