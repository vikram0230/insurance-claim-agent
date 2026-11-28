"""Score a claim packet against ground truth.

    python -m claimagent.eval <claim_packet.json> <ground_truth_dir> [--json out.json] [-v]

Exit code 0 when every measure passes, 1 otherwise (INCOMPLETE counts as not passing).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from claimagent.packet.schema import ClaimPacket

from .ground_truth import load_ground_truth
from .score import results_as_dicts, score_packet


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m claimagent.eval", description=__doc__.splitlines()[0])
    ap.add_argument("packet", type=Path)
    ap.add_argument("ground_truth", type=Path)
    ap.add_argument("--json", type=Path, help="also write results as JSON")
    ap.add_argument("-v", "--verbose", action="store_true", help="print per-line details")
    args = ap.parse_args(argv)

    packet = ClaimPacket.model_validate_json(args.packet.read_text())
    results = score_packet(packet, load_ground_truth(args.ground_truth))

    w = max(len(r.measure) for r in results)
    for r in results:
        print(f"{r.status:<10} {r.measure:<{w}}  {r.measured}   [bar: {r.bar}]")
        if args.verbose:
            for d in r.details:
                print(f"{'':<10} {'':<{w}}    - {d}")
    if args.json:
        args.json.write_text(json.dumps(results_as_dicts(results), indent=2))
    return 0 if all(r.status == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
