"""Replay a saved sweep's keyframes through the coaching rules and count the prompts.

    uv run python scripts/replay_coaching.py data/sweeps/<id> [--run N] [--cooldown S]

Uses each keyframe's recorded time (t_s) as the clock, so the result is what the live
agent would have been told during that sweep under the given rules.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from claimagent.app import session as sm
from claimagent.capture.store import FrameRecord


def replay(sweep_dir: Path, run: int, cooldown: float) -> tuple[int, list[tuple[float, str]]]:
    recs = sorted((FrameRecord.model_validate_json(p.read_text()) for p in (sweep_dir / "frames").glob("*.json")),
                  key=lambda r: r.seq)
    old = (sm.COACH_RUN, sm.COACH_COOLDOWN_S, sm.time.monotonic)
    clock = [0.0]
    sm.COACH_RUN, sm.COACH_COOLDOWN_S = run, cooldown
    sm.time.monotonic = lambda: clock[0]
    try:
        s = sm.SweepSession.new("US", "USD")
        notes = []
        for r in recs:
            clock[0] = r.t_s
            n = s.on_keyframe(r)
            if n:
                notes.append((r.t_s, n.kind))
        return len(recs), notes
    finally:
        sm.COACH_RUN, sm.COACH_COOLDOWN_S, sm.time.monotonic = old


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("sweep_dir", type=Path)
    ap.add_argument("--run", type=int, default=sm.COACH_RUN)
    ap.add_argument("--cooldown", type=float, default=sm.COACH_COOLDOWN_S)
    a = ap.parse_args()
    for label, run, cd in (("before (1 frame, 8 s)", 1, 8.0), (f"after ({a.run} frames, {a.cooldown:g} s)", a.run, a.cooldown)):
        n, notes = replay(a.sweep_dir, run, cd)
        print(f"{label:<26} {len(notes):>2} prompts over {n} keyframes: " + ", ".join(f"{t:.0f}s {k}" for t, k in notes))


if __name__ == "__main__":
    main()
