"""Drop-in advisor bridge serving a self-contained portable model bundle to official `Experiment.dll`.

Accepts the exact same CLI flags as upstream `autostone_advisor_bridge.py` while
keeping `vendor/HearthPilot/` 100% untouched.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import signal
import sys
from threading import Event, Thread

_THIS_DIR = Path(__file__).resolve().parent
_PKG_SRC = _THIS_DIR.parent
if str(_PKG_SRC) not in sys.path:
    sys.path.insert(0, str(_PKG_SRC))

from hpc_sim_pilot.portable_model import build_mixed_inference_worker_class


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ckpt", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--exp-dir", type=Path, required=True)
    parser.add_argument("--decks", type=Path, required=True)
    parser.add_argument("--label", default="HearthPilot")
    parser.add_argument("--device", choices=("auto", "cuda", "mps", "cpu"), default="auto")
    parser.add_argument("--bf16", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--rollout-k", type=int, default=16)
    parser.add_argument("--gumbel-m", type=int, default=8)
    parser.add_argument("--lethal-k", type=int, default=64)
    parser.add_argument("--q-agg", default="world2max")
    parser.add_argument("--eot-eval", default="delta")
    parser.add_argument("--q-norm", default="minmax")
    parser.add_argument("--delta-v-beta", type=float, default=0.0)
    parser.add_argument("--lethal-ms", type=int, default=15)
    parser.add_argument("--mull-draws", type=int, default=16)
    parser.add_argument("--two-layer", type=int, default=None)
    parser.add_argument("--root-dedupe-pos", type=int, default=None)
    parser.add_argument("--anti-optimism", type=int, default=None)
    parser.add_argument("--exact-lethal", type=int, default=None)
    parser.add_argument("--ev-prior-lambda", type=float, default=None)
    parser.add_argument("--ev-rerank-top", type=int, default=None)
    parser.add_argument("--ev-worlds", type=int, default=None)
    parser.add_argument("--ev-rerank-rollout", type=int, choices=(0, 1), default=None)
    parser.add_argument("--end-turn-completion", type=int, choices=(0, 1), default=None)
    parser.add_argument("--deck-plans", type=str, default="")
    args = parser.parse_args()

    exp_dir = args.exp_dir.resolve()
    if str(exp_dir) not in sys.path:
        sys.path.insert(0, str(exp_dir))

    import torch
    from autostone_advisor_bridge import (
        choose_device,
        enable_windows_child_cleanup,
        relay,
        resolve_dotnet,
    )
    from autostone_gpu_server import AutoServer

    ckpt = args.ckpt.resolve()
    dll = args.worker.resolve()
    decks = args.decks.resolve()
    deck_plans = (exp_dir / args.deck_plans).resolve() if args.deck_plans else None
    for path in (ckpt, dll, decks, deck_plans):
        if path is not None and not path.exists():
            parser.error(f"file not found: {path}")

    dotnet = resolve_dotnet()
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if sys.platform == "win32":
        enable_windows_child_cleanup()

    device = choose_device(args.device, torch)
    if device == "cpu":
        torch.set_num_threads(1)
    bf16 = device == "cuda" if args.bf16 is None else args.bf16

    worker_cls = build_mixed_inference_worker_class(exp_dir)
    worker = worker_cls(device, bf16, compile_model=False)
    try:
        worker.reload(0, ckpt)
        if stop.is_set():
            return 0
        with AutoServer(("127.0.0.1", 0), worker) as server:
            port = server.server_address[1]
            listener = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            listener.start()
            try:
                settings = (
                    "label", "rollout_k", "gumbel_m", "lethal_k", "q_agg", "eot_eval",
                    "q_norm", "delta_v_beta", "lethal_ms", "mull_draws",
                )
                command = [
                    dotnet,
                    str(dll),
                    "autostone-advisor-serve",
                    f"model=gpu:127.0.0.1:{port}/0",
                    f"decks={decks}",
                    *(f"{key}={getattr(args, key)}" for key in settings),
                ]
                optional_settings = (
                    "two_layer", "root_dedupe_pos", "anti_optimism", "exact_lethal",
                    "ev_prior_lambda", "ev_rerank_top", "ev_worlds", "ev_rerank_rollout",
                    "end_turn_completion",
                )
                for key in optional_settings:
                    value = getattr(args, key)
                    if value is not None:
                        command.append(f"{key}={value}")
                if deck_plans is not None:
                    command.append(f"deck_plans={deck_plans}")
                return relay(command, exp_dir, stop, port)
            finally:
                server.shutdown()
                listener.join()
    finally:
        worker.close()


if __name__ == "__main__":
    raise SystemExit(main())
