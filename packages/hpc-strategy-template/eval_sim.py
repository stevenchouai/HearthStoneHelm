"""Evaluate `BurnMageStarterStrategy` on the real FasterStone `.NET 10` simulator."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from hpc_sim_pilot import evaluate_paired
from strategy import BurnMageStarterStrategy


def main() -> int:
    parser = argparse.ArgumentParser(description="Run real FasterStone paired evaluation for this template strategy")
    parser.add_argument("--deck1", type=str, default="打脸法", help="Standard deck name or AAE... deckstring")
    parser.add_argument("--deck2", type=str, default="艾雅贼", help="Opponent deck name or AAE... deckstring")
    parser.add_argument("--seeds", type=int, default=2, help="Number of paired seeds (2 games per seed)")
    parser.add_argument("--first-seed", type=int, default=2026)
    parser.add_argument("--record-dir", type=str, default="", help="Optional output dir for .jsonl.zst trajectories")
    args = parser.parse_args()

    strat = BurnMageStarterStrategy()
    report = evaluate_paired(
        strat,
        deck1=args.deck1,
        deck2=args.deck2,
        num_seeds=args.seeds,
        first_seed=args.first_seed,
        record_dir=Path(args.record_dir) if args.record_dir else None,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
