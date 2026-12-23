#!/usr/bin/env python3
"""Offline Power.log end-to-end replay verifying HearthPilot -> OperationLayer.

Replays a real Hearthstone `Power.log` line-by-line (batching contiguous
`DebugPrintOptions` / `DebugPrintEntityChoices` blocks) through:
  1. HSLegendArriver's REAL `LogState` parser (`log_op` + `log_state`)
  2. Bundled `HearthPilotPlanner` (real `.NET 10 Experiment.dll` + PyTorch MPS/CPU)
  3. HSLegendArriver's REAL `OperationLayer` (`RecommendationAdapter` + `ManualController`)
     backed by a recording dry-run click stub (ZERO real mouse input!).

Usage
-----
    uv run python scripts/replay_pilot.py
    uv run python scripts/replay_pilot.py --log tests/fixtures/standard_cthun_druid_match.power.log
    uv run python scripts/replay_pilot.py --log /path/to/Power.log --checkpoint hearthpilot-r12a-eotv3-mild-18k.pt
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
for _pkg in ("hpc-protocol", "hpc-operator", "hpc-strategies", "hpc-sim-pilot"):
    _src = str(REPO_ROOT / "packages" / _pkg / "src")
    if _src not in sys.path:
        sys.path.insert(0, _src)

from hpc_operator.core.operation_api import OperationLayer  # noqa: E402
from hpc_operator.perception import log_op  # noqa: E402
from hpc_operator.perception import log_state as log_state_mod  # noqa: E402
from hpc_operator.perception.log_state import LogState  # noqa: E402
from hpc_operator.perception.strategy import StrategyState  # noqa: E402
from hpc_sim_pilot.planner import HearthPilotPlanner  # noqa: E402


class RecordingClickStub:
    """Dry-run click module recording exact Arriver gestures without moving the OS cursor."""

    hearthstone_action_session = staticmethod(lambda **_kw: nullcontext())
    action_cancellation = staticmethod(lambda *_a, **_kw: nullcontext())

    def __init__(self) -> None:
        self.events: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str):
        def _record(*args, **kwargs):
            self.events.append((name, args, kwargs))
            return True
        return _record


def _parse_line_into_log_state(ls: LogState, raw_line: str) -> None:
    """Feed one raw Power.log line into Arriver's real LogState."""
    container = log_op.parse_line(raw_line)
    if container is not None:
        ls.parse_log(container)


def _flush_log_state_buffer(ls: LogState, lines: list[str]) -> None:
    """Replay a list of Power.log lines into Arriver's LogState using log_op.parse_log_lines."""
    if not lines:
        return
    # log_op exposes `parse_line` or `log_iter_func`; handle both cleanly.
    if hasattr(log_op, "parse_line"):
        for line in lines:
            _parse_line_into_log_state(ls, line)


def _group_decision_blocks(lines: list[str]) -> list[list[str]]:
    """Group contiguous DebugPrintOptions / DebugPrintEntityChoices blocks so we never
    evaluate mid-block before all options/choices have been written."""
    blocks: list[list[str]] = []
    cur: list[str] = []
    block_kind: str | None = None
    for line in lines:
        if "GameState.DebugPrintOptions() - id=" in line:
            if cur:
                blocks.append(cur)
                cur = []
            block_kind = "options"
            cur.append(line)
        elif "GameState.DebugPrintEntityChoices() - id=" in line:
            if cur:
                blocks.append(cur)
                cur = []
            block_kind = "choices"
            cur.append(line)
        elif block_kind == "options" and "GameState.DebugPrintOptions()" in line:
            cur.append(line)
        elif block_kind == "choices" and (
            "GameState.DebugPrintEntityChoices()" in line
            or "ChoiceCardMgr.WaitThenShowChoices()" in line
        ):
            cur.append(line)
        else:
            if block_kind is not None and cur:
                blocks.append(cur)
                cur = []
                block_kind = None
            cur.append(line)
    if cur:
        blocks.append(cur)
    return blocks


def run_replay(
    log_path: Path,
    *,
    checkpoint: str | None = None,
    device: str = "auto",
    strategy_key: str = "hearthpilot:克苏恩德",
    max_decisions: int = 20,
    verbose: bool = True,
) -> dict[str, Any]:
    raw_text = log_path.read_text(encoding="utf-8", errors="ignore")
    all_lines = raw_text.splitlines()

    # Feed Arriver's real LogState via its own iterator helper on a single-file stream
    ls = LogState()
    click_stub = RecordingClickStub()
    op = OperationLayer(
        click_module=click_stub,
        sleep_func=lambda _s: None,
        output_func=(print if verbose else (lambda _m: None)),
    )
    planner = HearthPilotPlanner(
        strategy_key=strategy_key,
        checkpoint=checkpoint,
        device=device,
        log_path=log_path,
        respect_wall_timers=False,
    )

    records: list[dict[str, Any]] = []
    seen_decision_ids: set[tuple[str, Any]] = set()
    mulligan_done = False

    # Use log_op.parse_power_log_lines if present, else stream through log_op._parse_containers
    # Actually let's check how log_op parses raw lines by feeding chunks through a helper!
    blocks = _group_decision_blocks(all_lines)

    # Parse Arriver LogState incrementally using log_op.parse_containers_from_lines
    try:
        for block in blocks:
            _feed_arriver_log_state(ls, block)
            planner.feed_lines(block)
            payload = planner.tracker.advisor_request()
            if payload is None:
                continue
            req_type = payload.get("type")
            choice_id = planner.tracker.advisor_choice_id(payload)
            key = (str(req_type), choice_id)
            if key in seen_decision_ids:
                continue
            seen_decision_ids.add(key)

            t0 = time.perf_counter()
            if req_type == "mulligan" and not mulligan_done:
                mulligan_done = True
                snap = _snapshot_for_replay(ls)
                slots = planner.choose_mulligan(snap)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                click_stub.events.clear()
                m_res = op.execute_mulligan(slots, lambda: snap)
                rec = {
                    "type": "mulligan",
                    "choice_id": choice_id,
                    "replace_indices": slots,
                    "status": m_res.status.value,
                    "diagnostics": m_res.diagnostics,
                    "gestures": [e[0] for e in click_stub.events],
                    "win_prob_percent": planner.win_prob_percent(),
                    "elapsed_ms": round(elapsed_ms, 1),
                }
                records.append(rec)
                if verbose:
                    print(
                        f"[REPLAY] MULLIGAN replace={slots} status={m_res.status.value} "
                        f"gestures={rec['gestures']} ({rec['elapsed_ms']}ms)"
                    )
            elif req_type in ("advise", "choose"):
                snap = _snapshot_for_replay(ls)
                actions, score = planner.plan(snap, getattr(snap, "my_last_mana", 0))
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if not actions:
                    continue
                chosen = actions[0]
                click_stub.events.clear()
                outcome = op.execute_proposed(chosen, snap)
                rec = {
                    "type": req_type,
                    "choice_id": choice_id,
                    "turn": getattr(snap, "game_num_turns_in_play", 0),
                    "action": chosen.action.value,
                    "description": planner.describe(chosen),
                    "adapted_description": getattr(outcome.adapted, "description", "") if outcome.adapted else "",
                    "accepted": outcome.accepted,
                    "executed": outcome.executed,
                    "error_code": outcome.error_code,
                    "gestures": [e[0] for e in click_stub.events],
                    "win_prob_percent": score,
                    "elapsed_ms": round(elapsed_ms, 1),
                }
                records.append(rec)
                if verbose:
                    status = "OK" if outcome.executed else f"REJECT({outcome.error_code})"
                    print(
                        f"[REPLAY] T{rec['turn']} {req_type.upper():6s} -> "
                        f"{rec['action']} | {rec['adapted_description'] or rec['description']} | "
                        f"{status} gestures={rec['gestures']} win={score}% ({rec['elapsed_ms']}ms)"
                    )
                if len(records) >= max_decisions:
                    break
    finally:
        engine_meta = planner.engine_info()
        planner.close()

    passed = sum(1 for r in records if r.get("executed", r.get("status") == "confirmed"))
    summary = {
        "ok": len(records) > 0 and passed == len(records),
        "log": str(log_path),
        "total_decisions": len(records),
        "executed_decisions": passed,
        "engine": engine_meta,
        "decisions": records,
    }
    return summary


def _snapshot_for_replay(ls: LogState):
    snap = StrategyState(ls)
    snap.log_revision = ls.revision
    return snap


def _feed_arriver_log_state(ls: LogState, lines: list[str]) -> None:
    """Feed raw Power.log lines into Arriver's real LogState using log_op.parse_line."""
    for line in lines:
        container = log_op.parse_line(line)
        if container is not None:
            log_state_mod.update_state(ls, container)


def main() -> int:
    ap = argparse.ArgumentParser(description="离线回放 Power.log 验证 HearthPilot -> 操作层全链路")
    ap.add_argument(
        "--log",
        default=str(REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"),
        help="Power.log 路径（默认内置 37.2.2 标准克苏恩德夹具）",
    )
    ap.add_argument("--checkpoint", default=None, help="可选：指定模型权重路径")
    ap.add_argument("--device", default="auto", help="推理设备 auto/mps/cpu")
    ap.add_argument("--strategy", default="hearthpilot:克苏恩德", help="策略配置键")
    ap.add_argument("--max-decisions", type=int, default=20, help="最多回放决策次数")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON 报告")
    args = ap.parse_args()

    summary = run_replay(
        Path(args.log).expanduser().resolve(),
        checkpoint=args.checkpoint,
        device=args.device,
        strategy_key=args.strategy,
        max_decisions=args.max_decisions,
        verbose=not args.json,
    )
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(
            f"\n[SUMMARY] {summary['executed_decisions']}/{summary['total_decisions']} "
            f"decisions executed cleanly (device={summary['engine'].get('device')}, "
            f"ckpt={Path(summary['engine'].get('checkpoint', '')).name})"
        )
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
