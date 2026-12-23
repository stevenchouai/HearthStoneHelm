"""Isolated subprocess worker for HearthPilot ExIt training and paired evaluation.

Invoked by `training_service.py` as:
    python -m hslegend.adapters.hearthpilot.training_worker --job-file <path/to/job.json>

Leaves `./HearthPilot/` 100% untouched while driving upstream `train_autostone.py`,
`eval_autostone.py`, `autostone_gpu_server.py`, and `Experiment.dll` with real-time
structured JSON event streaming (`__HP_EVENT__...`) on stdout.
"""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from collections.abc import Iterable
from copy import deepcopy
import gc
import json
import math
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Optional

import numpy as np
import torch
from hpc_operator.core.log_tail import bounded_lines, bounded_log_text

from ._training_metadata import (
    EVENT_PREFIX,
    OPTIMIZER_STATE_FILENAME,
    RESUME_STATE_FILENAME,
    _atomic_write_json,
)

_EVENT_LOCK = threading.Lock()


def emit_event(event_type: str, **payload: Any) -> None:
    msg = {"type": event_type, "ts": time.time(), **payload}
    line = f"{EVENT_PREFIX}{json.dumps(msg, ensure_ascii=False)}\n"
    with _EVENT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def emit_log(tag: str, message: str) -> None:
    emit_event("log", tag=tag, message=message)


class StopRequested(Exception):
    """Raised when the user clicks Stop Training / Stop Evaluation."""


class PauseRequested(Exception):
    """Raised when the user clicks Pause Training."""


CHECKPOINT_PRUNE_MIN_ROUNDS = 20
CHECKPOINT_MAX_MILESTONES = 10


def _release_accelerator_memory(device: str) -> None:
    """Reclaim Python temporaries and release cached MPS/CUDA allocator blocks."""
    gc.collect()
    dev = str(device or "").strip().lower()
    if dev == "mps":
        mps_mod = getattr(torch, "mps", None)
        if mps_mod is not None:
            sync = getattr(mps_mod, "synchronize", None)
            if callable(sync):
                try:
                    sync()
                except Exception:
                    pass
            empty_cache = getattr(mps_mod, "empty_cache", None)
            if callable(empty_cache):
                try:
                    empty_cache()
                except Exception:
                    pass
    elif dev == "cuda":
        if torch.cuda.is_available():
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass


def _milestone_round_set(
    completed_rounds: int,
    total_rounds: int,
    max_milestones: int = CHECKPOINT_MAX_MILESTONES,
) -> set[int]:
    """Return round numbers to keep for long-run learning curves and breakpoint resume."""
    if total_rounds <= CHECKPOINT_PRUNE_MIN_ROUNDS:
        return set(range(1, max(0, completed_rounds) + 1))
    keep = {1}
    if completed_rounds >= 1:
        keep.add(completed_rounds)
    step = max(1, math.ceil(total_rounds / max(1, max_milestones)))
    for rnd in range(step, total_rounds + 1, step):
        keep.add(rnd)
    keep.add(total_rounds)
    return keep


def _prune_intermediate_checkpoints(
    out_dir: Path,
    completed_rounds: int,
    total_rounds: int,
    protected_paths: Iterable[Path] = (),
    max_milestones: int = CHECKPOINT_MAX_MILESTONES,
) -> int:
    """Prune redundant intermediate round-XXXX.pt checkpoints on long runs (>20 rounds).

    Always preserves:
    - Every round when total_rounds <= 20
    - Round 1, evenly spaced learning-curve milestones, and completed_rounds
    - Every path in protected_paths (active opponent pool, anchor, final, latest)
    """
    if total_rounds <= CHECKPOINT_PRUNE_MIN_ROUNDS:
        return 0
    keep_rounds = _milestone_round_set(completed_rounds, total_rounds, max_milestones=max_milestones)
    protected: set[Path] = set()
    for p in protected_paths:
        try:
            protected.add(Path(p).resolve())
        except Exception:
            continue

    removed = 0
    for ckpt in sorted(out_dir.glob("round-*.pt")):
        suffix = ckpt.stem.removeprefix("round-")
        if not suffix.isdigit():
            continue
        round_no = int(suffix)
        if round_no in keep_rounds:
            continue
        try:
            resolved = ckpt.resolve()
        except Exception:
            resolved = ckpt
        if resolved in protected:
            continue
        try:
            ckpt.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def _save_checkpoint_atomic(ta: Any, path: Path, model: Any, vocab: Any, **extra: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    ta.save_checkpoint(tmp, model, vocab, **extra)
    os.replace(tmp, path)


def _save_optimizer_atomic(path: Path, optimizer: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    torch.save(optimizer.state_dict(), tmp)
    os.replace(tmp, path)


def _load_optimizer_state(path: Path, optimizer: Any, device: str) -> bool:
    if not path.is_file():
        return False
    try:
        try:
            state = torch.load(path, map_location=device, weights_only=True)
        except TypeError:
            state = torch.load(path, map_location=device)
        optimizer.load_state_dict(state)
        for st in optimizer.state.values():
            if isinstance(st, dict):
                for key, val in list(st.items()):
                    if isinstance(val, torch.Tensor):
                        st[key] = val.to(device)
        return True
    except Exception:
        return False


def _serialize_rng_state(rng: random.Random) -> list[Any]:
    version, internal, gauss_next = rng.getstate()
    return [version, list(internal), gauss_next]


def _restore_rng_state(rng: random.Random, raw: Any) -> bool:
    if not isinstance(raw, list) or len(raw) != 3:
        return False
    try:
        version, internal, gauss_next = raw
        rng.setstate((int(version), tuple(int(x) for x in internal), gauss_next))
        return True
    except Exception:
        return False


def _metric_scalar(value: Any) -> float:
    """Safely convert CUDA/MPS/CPU scalar torch.Tensor or numeric metric to a host Python float."""
    if hasattr(value, "detach"):
        value = value.detach()
    if hasattr(value, "cpu"):
        value = value.cpu()
    if hasattr(value, "item"):
        return float(value.item())
    return float(value)


def _mean_metric(updates: list[dict[str, Any]], key: str) -> float:
    if not updates:
        return 0.0
    return float(np.mean([_metric_scalar(u[key]) for u in updates]))


def _load_resume_state(out_dir: Path) -> Optional[dict[str, Any]]:
    path = out_dir / RESUME_STATE_FILENAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def _count_new_games(path: Path, offset: int) -> tuple[int, int]:
    count = 0
    try:
        with path.open("rb") as fh:
            fh.seek(offset)
            while chunk := fh.read(64 * 1024):
                count += chunk.count(b"\n")
                offset += len(chunk)
    except OSError:
        pass
    return count, offset


def _select_torch_device(requested: str = "auto") -> str:
    req = str(requested or "auto").strip().lower()
    if req and req != "auto":
        if req == "mps" and getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
        if req == "cuda" and torch.cuda.is_available():
            return "cuda"
        if req == "cpu":
            return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _build_exit_args(
    *,
    exp_dir: Path,
    out_dir: Path,
    init_ckpt: Path,
    dotnet_bin: Path,
    worker_dll: Path,
    device: str,
    rounds: int,
    rollout_seeds: int,
    workers: int,
    rollout_k: int,
    update_epochs: int,
    lr: float,
    first_seed: int,
    seed: int = 17,
) -> SimpleNamespace:
    return SimpleNamespace(
        mode="exit",
        out=out_dir,
        init=init_ckpt,
        anchor=None,
        device=device,
        bf16=False,
        compile=False,
        port=0,
        dotnet=dotnet_bin,
        worker=worker_dll,
        worker_timeout=7200,
        batch_games=min(4, max(1, rollout_seeds * 2)),
        seed=seed,
        in_turn_vf_weight=0.25,
        turn0_weight=1.5,
        aux_weight=0.1,
        priv_vf_weight=0.5,
        omniscient_critic=None,
        mask_eot_dead_features=False,
        eot_mask_version=None,
        history_mode=None,
        expand_vocab_embeddings=None,
        lr=lr,
        lr_min_frac=0.2,
        iterations=rounds,
        start_iter=1,
        total_iters=rounds,
        update_epochs=update_epochs,
        first=first_seed,
        rollout_seeds=rollout_seeds,
        workers=workers,
        rollout_procs=1,
        group_k=1,
        rollout_k=rollout_k,
        search_mode="gumbel",
        gumbel_m=min(8, max(2, rollout_k)),
        gumbel_scale=1.0,
        gumbel_cvisit=10.0,
        gumbel_cscale=0.5,
        lethal_k=64,
        plan_reuse=0,
        q_agg="max",
        q_norm="none",
        q_norm_eps=0.01,
        reply_w=0,
        reply_top=4,
        reply_mode="neural",
        reply_gate="always",
        reply_nodes=48,
        reply_beta=0.25,
        reply_blend=1.0,
        reply_update_q=0,
        eot_eval="neural",
        eot_h_lambda=0.0,
        v63_unistone=None,
        v63_hmix=None,
        v63_nscale=None,
        v63_tf_blend=None,
        delta_v_beta=0.0,
        sibling_log="off",
        sibling_teacher="none",
        end_turn_completion=0,
        mull_draws=4,
        temperature=1.0,
        lam_turn=0.8,
        gae_weight=1.0,
        td_weight=0.5,
        eot_vf_weight=2.5,
        pbrs_coef=0.0,
        pbrs_unistone=None,
        anchor_mode="decay",
        kl_self_weight=0.02,
        kl_bc_start=0.01,
        kl_bc_end=0.003,
        kl_bc_zero_iter=max(2, rounds + 1),
        bc_aux_weight=0.0,
        bc_aux_dirs=None,
        clip=0.2,
        entropy_coef=0.01,
        awr_temperature=0.5,
        self_weight=0.5,
        pool_weight=0.5,
        v6fast_weight=0.0,
        v6fast_unistone=None,
        v5_weight=0.0,
        pool_every=1,
        pool_size=6,
        pool_ckpts=None,
        replay_rounds=1,
        replay_frac=0.25,
        replay_from=[],
        delta_arch=None,
        delta_w_adv=0.0,
        delta_turn_normalize=False,
        delta_teacher="v63_static",
        delta_teacher_lambda=1.0,
        delta_teacher_tau=0.12,
        delta_student_tau=1.0,
        delta_aux_teacher=None,
        delta_aux_weight=0.0,
        delta_aux_tau=0.12,
        delta_max_groups_per_step=24,
        exit_vf_weight=1.0,
        eot_hist_consist_coef=0.0,
        value_anchor_weight=0.0,
        v_mono_weight=0.0,
        v_mono_margin=0.010,
        v_mono_max_rows=32,
        exp_dir=exp_dir,
    )


def _run_dotnet_with_live_progress(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    out_jsonl: Path,
    expected_games: int,
    should_stop,
    on_progress,
    should_pause=None,
) -> None:
    """Drain simulator output as it arrives and publish incremental progress."""
    out_jsonl.unlink(missing_ok=True)
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    first_diagnostic = ""
    first_error = ""

    def read_simulator_output():
        nonlocal first_diagnostic, first_error
        window_started = time.monotonic()
        emitted = 0
        suppressed = 0
        with proc.stdout as output:
            for line in bounded_lines(output, 2048):
                line = bounded_log_text(line.strip())
                if not line or line.startswith("{"):
                    continue
                if not first_diagnostic:
                    first_diagnostic = line
                if not first_error and ("exception" in line.lower() or line.lower().startswith("error")):
                    first_error = line
                now = time.monotonic()
                if now - window_started >= 1.0:
                    if suppressed:
                        emit_log("模拟器", f"已合并 {suppressed} 条高频输出")
                    window_started = now
                    emitted = suppressed = 0
                if emitted < 8:
                    emit_log("模拟器", line)
                    emitted += 1
                else:
                    suppressed += 1
            if suppressed:
                emit_log("模拟器", f"已合并 {suppressed} 条高频输出")

    reader = threading.Thread(target=read_simulator_output, name="simulator-log-reader", daemon=True)
    reader.start()
    count = offset = 0
    last_count = -1
    try:
        while proc.poll() is None:
            stop_now = should_stop()
            pause_now = bool(should_pause and should_pause())
            if stop_now or pause_now:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                out_jsonl.unlink(missing_ok=True)
                if stop_now:
                    raise StopRequested("用户请求停止任务")
                raise PauseRequested("用户请求暂停任务")
            added, offset = _count_new_games(out_jsonl, offset)
            count += added
            done = min(expected_games, count)
            if done != last_count:
                last_count = done
                on_progress(done, expected_games)
            time.sleep(0.4)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(timeout=2)

    if should_stop():
        out_jsonl.unlink(missing_ok=True)
        raise StopRequested("用户请求停止任务")

    if proc.returncode != 0:
        err_snippet = first_error or first_diagnostic or f"exit {proc.returncode}"
        raise RuntimeError(f"模拟引擎进程退出异常 (code={proc.returncode})：{err_snippet}")

    remaining, _ = _count_new_games(out_jsonl, offset)
    on_progress(min(expected_games, count + remaining), expected_games)


def run_online_training(job: dict[str, Any], should_stop, should_pause=None) -> int:
    check_pause = should_pause or (lambda: False)
    exp_dir = Path(job["exp_dir"]).resolve()
    if str(exp_dir) not in sys.path:
        sys.path.insert(0, str(exp_dir))

    import train_autostone as ta
    from autostone_gpu_server import control_rpc

    out_dir = Path(job["run_dir"]).resolve()
    rollouts_dir = out_dir / "rollouts"
    rollouts_dir.mkdir(parents=True, exist_ok=True)

    init_ckpt = Path(job["start_checkpoint"]).resolve()
    dotnet_bin = Path(job["dotnet_bin"]).resolve()
    worker_dll = Path(job["worker_dll"]).resolve()
    decks_file = Path(job["decks_file"]).resolve()
    primary_deck = str(job.get("primary_deck") or "").strip()

    device = _select_torch_device(str(job.get("device") or "auto"))
    rounds = max(1, int(job.get("rounds") or 1))
    games_per_round = max(2, int(job.get("games_per_round") or 16))
    if games_per_round % 2 != 0:
        games_per_round += 1
    seeds_per_round = max(1, games_per_round // 2)
    budget_minutes = max(1, int(job.get("budget_minutes") or 30))
    budget_seconds = budget_minutes * 60.0
    rollout_k = max(2, int(job.get("rollout_k") or 16))
    cpu_cores = os.cpu_count() or 4
    workers = max(1, min(seeds_per_round * 2, min(8, cpu_cores)))
    update_epochs = max(1, int(job.get("update_epochs") or 2))
    lr = float(job.get("lr") or 3e-5)
    first_seed = int(job.get("first_seed") or 6900000)

    resume_mode = bool(job.get("resume"))
    resume_data = job.get("resume_state") if isinstance(job.get("resume_state"), dict) else None
    if resume_mode and resume_data is None:
        resume_data = _load_resume_state(out_dir)

    completed_rounds = 0
    total_games_simulated = 0
    prior_elapsed_sec = 0.0
    final_ckpt = out_dir / "final.pt"
    opt_path = out_dir / OPTIMIZER_STATE_FILENAME
    anchor_ckpt = init_ckpt
    learner_ckpt = init_ckpt

    if resume_mode and isinstance(resume_data, dict):
        completed_rounds = max(0, min(rounds, int(resume_data.get("completed_rounds") or 0)))
        total_games_simulated = max(0, int(resume_data.get("total_games") or 0))
        prior_elapsed_sec = max(0.0, float(resume_data.get("elapsed_sec") or 0.0))
        raw_anchor = str(resume_data.get("anchor_checkpoint") or "").strip()
        if raw_anchor and Path(raw_anchor).is_file():
            anchor_ckpt = Path(raw_anchor).resolve()
        if completed_rounds > 0:
            raw_latest = str(resume_data.get("latest_checkpoint") or "").strip()
            round_candidate = out_dir / f"round-{completed_rounds:04d}.pt"
            if raw_latest and Path(raw_latest).is_file():
                learner_ckpt = Path(raw_latest).resolve()
            elif round_candidate.is_file():
                learner_ckpt = round_candidate.resolve()
            elif final_ckpt.is_file():
                learner_ckpt = final_ckpt.resolve()

    start_round = completed_rounds + 1

    torch.set_num_threads(min(4, max(1, cpu_cores // 2)))
    torch.manual_seed(17 + completed_rounds)

    args = _build_exit_args(
        exp_dir=exp_dir,
        out_dir=out_dir,
        init_ckpt=learner_ckpt,
        dotnet_bin=dotnet_bin,
        worker_dll=worker_dll,
        device=device,
        rounds=rounds,
        rollout_seeds=seeds_per_round,
        workers=workers,
        rollout_k=rollout_k,
        update_epochs=update_epochs,
        lr=lr,
        first_seed=first_seed,
    )
    args.start_iter = start_round
    args.total_iters = rounds
    args.iterations = max(1, rounds - start_round + 1)

    emit_log("设备", f"计算设备已就绪：{device.upper()} · 并行模拟线程 {workers}")
    if resume_mode and completed_rounds > 0:
        emit_log("恢复", f"正在从第 {completed_rounds} 轮断点加载权重：{learner_ckpt.name}")
    else:
        emit_log("启动", f"正在加载起始权重：{learner_ckpt.name}")

    model, vocab = ta.load_checkpoint(learner_ckpt, device)
    if anchor_ckpt.is_file():
        anchor, anchor_vocab = ta.load_checkpoint(anchor_ckpt, device)
        if vocab != anchor_vocab:
            if resume_mode:
                emit_log("恢复", "原锚点权重词表不一致，改用当前断点权重作为 KL 锚点")
                anchor = deepcopy(model)
                anchor_ckpt = learner_ckpt
            else:
                raise RuntimeError("起始权重与锚点词表不一致")
    else:
        emit_log("恢复", "原起始锚点权重不存在，改用当前断点权重作为 KL 锚点")
        anchor = deepcopy(model)
        anchor_ckpt = learner_ckpt
    anchor.eval().requires_grad_(False)

    # Sync model EOT mask config onto args so gpu_server uses exact same flags
    args.mask_eot_dead_features = bool(model.config.mask_eot_dead_features)
    args.eot_mask_version = model.config.eot_mask_version

    optimizer = ta.online_optimizer(model, args.lr)
    if resume_mode and completed_rounds > 0:
        opt_candidate = Path(str(resume_data.get("optimizer_path") or opt_path)) if isinstance(resume_data, dict) else opt_path
        if _load_optimizer_state(opt_candidate, optimizer, device):
            emit_log("恢复", "已恢复优化器动量状态（AdamW）")

    rng = random.Random(args.seed)
    if resume_mode and isinstance(resume_data, dict):
        if not _restore_rng_state(rng, resume_data.get("rng_state")):
            rng = random.Random(args.seed + completed_rounds * 1009)

    pool: list[list[Any]] = []
    if resume_mode and isinstance(resume_data, dict) and isinstance(resume_data.get("pool"), list):
        for entry in resume_data["pool"]:
            if isinstance(entry, dict):
                p_str = str(entry.get("path") or "").strip()
                if p_str and Path(p_str).is_file():
                    pool.append([
                        Path(p_str).resolve(),
                        float(entry.get("reward_sum") or 0.0),
                        int(entry.get("games") or 0),
                    ])
            elif isinstance(entry, (list, tuple)) and entry:
                p_str = str(entry[0] or "").strip()
                if p_str and Path(p_str).is_file():
                    pool.append([
                        Path(p_str).resolve(),
                        float(entry[1] if len(entry) > 1 else 0.0),
                        int(entry[2] if len(entry) > 2 else 0),
                    ])
    if not pool:
        if anchor_ckpt.is_file():
            pool.append([anchor_ckpt.resolve(), 0.0, 0])
        if learner_ckpt.resolve() != anchor_ckpt.resolve():
            pool.append([learner_ckpt.resolve(), 0.0, 0])

    replay: deque[list[dict[str, Any]]] = deque(maxlen=args.replay_rounds)
    replay_files: deque[list[str]] = deque(maxlen=args.replay_rounds)
    if resume_mode and isinstance(resume_data, dict) and isinstance(resume_data.get("replay_rounds_files"), list):
        for rel_list in resume_data["replay_rounds_files"][-args.replay_rounds:]:
            if not isinstance(rel_list, list):
                continue
            shard_paths = [
                (out_dir / rel).resolve()
                for rel in rel_list
                if isinstance(rel, str) and (out_dir / rel).is_file()
            ]
            if not shard_paths:
                continue
            try:
                loaded_prev = list(ta.read_games(shard_paths))
                if loaded_prev:
                    prev_train, _ = ta.split_own_games(loaded_prev)
                    replay.append(prev_train or loaded_prev)
                    replay_files.append([str(p.relative_to(out_dir)) for p in shard_paths])
            except Exception:
                continue
        if replay:
            emit_log("恢复", f"已恢复最近 {len(replay)} 轮经验回放池与 {len(pool)} 个历史对手权重")

    def _persist_resume_snapshot(status_str: str, elapsed_val: float) -> None:
        latest_path = (
            (out_dir / f"round-{completed_rounds:04d}.pt").resolve()
            if completed_rounds > 0 and (out_dir / f"round-{completed_rounds:04d}.pt").is_file()
            else (final_ckpt.resolve() if final_ckpt.is_file() else learner_ckpt.resolve())
        )
        state_payload = {
            "version": 1,
            "run_id": str(job.get("run_id") or out_dir.name),
            "mode": "online",
            "status": status_str,
            "completed_rounds": completed_rounds,
            "total_rounds": rounds,
            "next_round": completed_rounds + 1,
            "total_games": total_games_simulated,
            "elapsed_sec": round(max(0.0, elapsed_val), 2),
            "budget_minutes": budget_minutes,
            "anchor_checkpoint": str(anchor_ckpt.resolve()),
            "latest_checkpoint": str(latest_path),
            "optimizer_path": str(opt_path.resolve()) if opt_path.is_file() else "",
            "pool": [
                {"path": str(Path(item[0]).resolve()), "reward_sum": float(item[1]), "games": int(item[2])}
                for item in pool
                if Path(item[0]).is_file()
            ],
            "replay_rounds_files": [list(group) for group in replay_files],
            "rng_state": _serialize_rng_state(rng),
            "first_seed": first_seed,
            "updated_at": time.time(),
        }
        _atomic_write_json(out_dir / RESUME_STATE_FILENAME, state_payload)

    env = dict(os.environ)
    env.setdefault("DOTNET_ROOT", str(dotnet_bin.parent))
    env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
    env["DOTNET_NOLOGO"] = "1"

    started_at = time.monotonic()
    saved_elapsed_sec = prior_elapsed_sec
    stopped_by_budget = False

    if start_round > rounds:
        _persist_resume_snapshot("completed", saved_elapsed_sec)
        emit_log("完成", f"任务已完成全部 {completed_rounds} 轮训练，无需继续。")
        emit_event(
            "completed",
            ok=True,
            stopped_by_user=False,
            stopped_by_budget=False,
            completed_rounds=completed_rounds,
            total_rounds=rounds,
            total_games=total_games_simulated,
            checkpoint=str(final_ckpt) if final_ckpt.is_file() else str(learner_ckpt),
            elapsed_sec=round(saved_elapsed_sec, 2),
        )
        return 0

    _persist_resume_snapshot("running", saved_elapsed_sec)

    matchup_desc = f"主练「{primary_deck}」" if primary_deck else "内置 52 套标准卡组全池抽样"
    if resume_mode and completed_rounds > 0:
        emit_log(
            "恢复",
            f"从第 {start_round} / {rounds} 轮继续训练（已完成 {completed_rounds} 轮 · {total_games_simulated} 局 · 累计耗时 {saved_elapsed_sec / 60.0:.1f} 分钟 · {matchup_desc}）",
        )
    else:
        emit_log(
            "启动",
            f"计划训练 {rounds} 轮 × 每轮 {games_per_round} 局（{seeds_per_round} 个配对种子）· {matchup_desc}",
        )

    opponent_start = Path(pool[-1][0]).resolve() if pool else learner_ckpt
    try:
        with ta.gpu_server(args, learner_ckpt, opponent_start) as port:
            emit_log(
                "启动",
                f"本地策略推理服务已就绪 (127.0.0.1:{port})，开始第 {start_round} 轮自博弈采样",
            )

            for r in range(start_round, rounds + 1):
                if should_stop():
                    raise StopRequested("用户请求停止任务")
                if check_pause():
                    raise PauseRequested("用户请求暂停任务")

                round_t0 = time.monotonic()
                fraction = (r - 1) / max(1, rounds - 1)
                cur_lr = ta.schedule(args.lr, args.lr * args.lr_min_frac, fraction)
                for pgroup in optimizer.param_groups:
                    pgroup["lr"] = cur_lr

                # ---------------- Stage 0: Simulate Self-Play Games ----------------
                emit_event(
                    "progress",
                    round=r,
                    total_rounds=rounds,
                    completed_rounds=completed_rounds,
                    stage=0,
                    stage_label="模拟对局",
                    games_done=0,
                    games_target=games_per_round,
                    current_text=f"第 {r} / {rounds} 轮 · 正在生成模拟对局 (0 / {games_per_round} 局)",
                )
                last_logged_progress = 0
                last_progress_log_at = time.monotonic()

                seed_cursor = first_seed + (r - 1) * seeds_per_round
                round_games: list[dict[str, Any]] = []
                round_shard_rel_paths: list[str] = []
                results_by_opp: dict[str, list[float]] = defaultdict(list)
                done_in_round = 0

                for opp_kind, seed_cnt, hist_entry in ta.opponent_shards(args, pool, rng):
                    if should_stop():
                        raise StopRequested("用户请求停止任务")
                    if check_pause():
                        raise PauseRequested("用户请求暂停任务")
                    spec = opp_kind
                    if hist_entry is not None:
                        control_rpc(port, "reload", slot=1, path=str(Path(hist_entry[0]).resolve()))
                        spec = f"gpu:127.0.0.1:{port}/1"
                    shard_path = rollouts_dir / f"rollout-{r:04d}-{opp_kind}.jsonl"
                    sub_expected = seed_cnt * 2

                    opts: dict[str, Any] = {
                        "decks": str(decks_file),
                        "first": seed_cursor,
                        "seeds": seed_cnt,
                        "workers": min(workers, max(1, sub_expected)),
                        "group_k": 1,
                        "temp": args.temperature,
                        "rollout_k": args.rollout_k,
                        "search_mode": args.search_mode,
                        "gumbel_m": args.gumbel_m,
                        "gumbel_scale": args.gumbel_scale,
                        "gumbel_cvisit": args.gumbel_cvisit,
                        "gumbel_cscale": args.gumbel_cscale,
                        "lethal_k": args.lethal_k,
                        "plan_reuse": args.plan_reuse,
                        "reply_w": args.reply_w,
                        "reply_top": args.reply_top,
                        "mull_draws": args.mull_draws,
                        "model": f"gpu:127.0.0.1:{port}/0",
                        "opp_model": spec,
                        "out": str(shard_path.resolve()),
                        "include_privileged": int(model.priv_critic is not None),
                    }
                    if primary_deck:
                        opts["primary_deck"] = primary_deck

                    cmd = ta.worker_command(args, "autostone-rollout", **opts)
                    base_done = done_in_round

                    def _on_sub_prog(sub_done: int, _sub_target: int, _base: int = base_done) -> None:
                        nonlocal last_logged_progress, last_progress_log_at
                        cur_done = min(games_per_round, _base + sub_done)
                        emit_event(
                            "progress",
                            round=r,
                            total_rounds=rounds,
                            completed_rounds=completed_rounds,
                            stage=0,
                            stage_label="模拟对局",
                            games_done=cur_done,
                            games_target=games_per_round,
                            current_text=f"第 {r} / {rounds} 轮 · 正在生成模拟对局 ({cur_done} / {games_per_round} 局)",
                        )
                        now = time.monotonic()
                        if cur_done > last_logged_progress and (
                            cur_done == games_per_round or now - last_progress_log_at >= 2
                        ):
                            emit_log("模拟", f"第 {r} 轮 · 已完成 {cur_done} / {games_per_round} 局")
                            last_logged_progress, last_progress_log_at = cur_done, now

                    _run_dotnet_with_live_progress(
                        cmd,
                        cwd=exp_dir,
                        env=env,
                        out_jsonl=shard_path,
                        expected_games=sub_expected,
                        should_stop=should_stop,
                        should_pause=check_pause,
                        on_progress=_on_sub_prog,
                    )
                    shard_games = list(ta.read_games([shard_path]))
                    if not shard_games:
                        raise RuntimeError(f"第 {r} 轮模拟未产出有效对局轨迹 ({opp_kind})")
                    round_games.extend(shard_games)
                    round_shard_rel_paths.append(str(shard_path.resolve().relative_to(out_dir)))
                    rewards = [ta.outcome(g, g["Seat"]) for g in shard_games]
                    results_by_opp[opp_kind].extend(rewards)
                    if hist_entry is not None:
                        hist_entry[1] += sum(rewards)
                        hist_entry[2] += len(rewards)
                    done_in_round += len(shard_games)
                    seed_cursor += seed_cnt

                sim_sec = time.monotonic() - round_t0
                total_steps = sum(len(g.get("Steps") or ()) for g in round_games)
                avg_wr = float(np.mean([ta.outcome(g, g["Seat"]) for g in round_games])) * 100.0
                emit_log(
                    "模拟",
                    f"第 {r} 轮完成 {len(round_games)} 局自博弈（共 {total_steps} 步决策 · 自博弈得分 {avg_wr:.1f}% · 耗时 {sim_sec:.1f}s）",
                )

                if should_stop():
                    raise StopRequested("用户请求停止任务")

                # ---------------- Stage 1: Update Neural Network ----------------
                emit_event(
                    "progress",
                    round=r,
                    total_rounds=rounds,
                    completed_rounds=completed_rounds,
                    stage=1,
                    stage_label="更新模型",
                    games_done=len(round_games),
                    games_target=games_per_round,
                    current_text=f"第 {r} / {rounds} 轮 · 正在使用 {device.upper()} 更新策略与价值网络",
                )

                kl_weight = ta.bc_anchor_weight(args, r, fraction)
                rollout_policy = deepcopy(model).eval().requires_grad_(False)
                train_games, _val_games = ta.split_own_games(round_games)
                if not train_games:
                    train_games = list(round_games)

                replay_games: list[dict[str, Any]] = []
                if args.replay_frac and replay:
                    avail = [g for prev in replay for g in prev]
                    rep_cnt = round(len(train_games) * args.replay_frac / (1.0 - args.replay_frac))
                    if avail and rep_cnt > 0:
                        replay_games = rng.sample(avail, min(rep_cnt, len(avail)))

                update_games = train_games + replay_games if replay_games else train_games
                adv, _ = ta.grouped_advantages(update_games, 1)
                indices_all = list(range(len(update_games)))
                rng.shuffle(indices_all)

                updates: list[dict[str, Any]] = []
                for batch_idx in ta.batches(indices_all, args.batch_games):
                    if should_stop():
                        raise StopRequested("用户请求停止任务")
                    sub_group = [update_games[i] for i in batch_idx]
                    updates.extend(
                        ta.online_update(
                            model,
                            anchor,
                            rollout_policy,
                            optimizer,
                            sub_group,
                            vocab,
                            args,
                            adv[batch_idx],
                            kl_weight,
                            0.0,
                            None,
                        )
                    )
                replay.append(train_games)
                replay_files.append(round_shard_rel_paths)
                del rollout_policy

                pg_loss = _mean_metric(updates, "pg_loss")
                vf_loss = _mean_metric(updates, "vf_loss")
                entropy_val = _mean_metric(updates, "entropy")
                policy_steps = int(sum(int(_metric_scalar(u["policy_steps"])) for u in updates) // max(1, args.update_epochs))
                round_game_count = len(round_games)

                del round_games, train_games, _val_games, replay_games, update_games, adv, indices_all, updates, results_by_opp
                _release_accelerator_memory(device)

                emit_log(
                    "训练",
                    f"第 {r} 轮参数更新完成（策略损失 {pg_loss:.4f} · 价值损失 {vf_loss:.4f} · 熵 {entropy_val:.3f} · 有效步数 {policy_steps}）",
                )

                # ---------------- Stage 2: Save Checkpoint ----------------
                emit_event(
                    "progress",
                    round=r,
                    total_rounds=rounds,
                    completed_rounds=completed_rounds,
                    stage=2,
                    stage_label="保存模型",
                    games_done=round_game_count,
                    games_target=games_per_round,
                    current_text=f"第 {r} / {rounds} 轮 · 正在保存本轮模型权重",
                )

                round_ckpt = out_dir / f"round-{r:04d}.pt"
                _save_checkpoint_atomic(ta, round_ckpt, model, vocab, iteration=r)
                _save_checkpoint_atomic(ta, final_ckpt, model, vocab, iteration=r)
                _save_optimizer_atomic(opt_path, optimizer)

                completed_rounds = r
                total_games_simulated += round_game_count
                round_elapsed = time.monotonic() - round_t0
                total_elapsed = prior_elapsed_sec + (time.monotonic() - started_at)
                saved_elapsed_sec = total_elapsed

                if r < rounds:
                    pool.append([round_ckpt.resolve(), 0.0, 0])
                    del pool[-args.pool_size - 1 : -args.pool_size]

                run_finished = r >= rounds or (r < rounds and total_elapsed >= budget_seconds)
                protected_ckpts: list[Path] = [final_ckpt, anchor_ckpt, round_ckpt]
                if not run_finished:
                    protected_ckpts.extend(Path(item[0]) for item in pool)
                _prune_intermediate_checkpoints(
                    out_dir,
                    completed_rounds=completed_rounds,
                    total_rounds=rounds,
                    protected_paths=protected_ckpts,
                )

                _persist_resume_snapshot("completed" if run_finished else "running", saved_elapsed_sec)

                metrics_payload = {
                    "round": r,
                    "games": round_game_count,
                    "steps": total_steps,
                    "policy_steps": policy_steps,
                    "pg_loss": round(pg_loss, 5),
                    "vf_loss": round(vf_loss, 5),
                    "entropy": round(entropy_val, 5),
                    "lr": cur_lr,
                    "sim_seconds": round(sim_sec, 2),
                    "round_seconds": round(round_elapsed, 2),
                    "sec_per_game": round(round_elapsed / max(1, round_game_count), 2),
                }
                emit_event(
                    "round_saved",
                    round=r,
                    total_rounds=rounds,
                    completed_rounds=completed_rounds,
                    checkpoint=str(final_ckpt),
                    round_checkpoint=str(round_ckpt),
                    games=round_game_count,
                    total_games=total_games_simulated,
                    elapsed_sec=round(total_elapsed, 2),
                    metrics=metrics_payload,
                )
                emit_log("保存", f"第 {r} 轮权重已保存：{final_ckpt.name}")
                _release_accelerator_memory(device)

                if r < rounds:
                    if total_elapsed >= budget_seconds:
                        stopped_by_budget = True
                        emit_log(
                            "完成",
                            f"已达到设定的时间预算（{budget_minutes} 分钟，实际用时 {total_elapsed / 60.0:.1f} 分钟），已完成第 {r} 轮保存并自动收尾。",
                        )
                        break
                    if check_pause():
                        raise PauseRequested("已完成本轮保存并暂停任务")
                    control_rpc(port, "reload", slot=0, path=str(round_ckpt.resolve()))

    except PauseRequested:
        _persist_resume_snapshot("paused", saved_elapsed_sec)
        if completed_rounds > 0 and final_ckpt.is_file():
            emit_log(
                "暂停",
                f"训练已暂停并保存完整断点（已完成 {completed_rounds} / {rounds} 轮 · 优化器与对手池已保留，随时可恢复）。",
            )
        else:
            emit_log("暂停", "训练已暂停（尚未完成第 1 轮，恢复后将从第 1 轮重新开始）。")
        emit_event(
            "paused",
            ok=True,
            paused_by_user=True,
            can_resume=completed_rounds < rounds,
            completed_rounds=completed_rounds,
            total_rounds=rounds,
            total_games=total_games_simulated,
            checkpoint=str(final_ckpt) if final_ckpt.is_file() else "",
            elapsed_sec=round(saved_elapsed_sec, 2),
        )
        return 0

    except StopRequested:
        total_elapsed = prior_elapsed_sec + (time.monotonic() - started_at)
        _persist_resume_snapshot("stopped", saved_elapsed_sec)
        if completed_rounds > 0 and final_ckpt.is_file():
            emit_log("停止", f"训练已按请求停止，已保留前 {completed_rounds} 轮保存的模型权重。")
        else:
            emit_log("停止", "训练已在首轮保存前停止，未生成新模型权重。")
        emit_event(
            "completed",
            ok=completed_rounds > 0 and final_ckpt.is_file(),
            stopped_by_user=True,
            stopped_by_budget=False,
            can_resume=completed_rounds < rounds and final_ckpt.is_file(),
            completed_rounds=completed_rounds,
            total_rounds=rounds,
            total_games=total_games_simulated,
            checkpoint=str(final_ckpt) if final_ckpt.is_file() else "",
            elapsed_sec=round(total_elapsed, 2),
        )
        return 0

    total_elapsed = prior_elapsed_sec + (time.monotonic() - started_at)
    _persist_resume_snapshot("completed", total_elapsed)
    if not stopped_by_budget:
        emit_log(
            "完成",
            f"全部 {completed_rounds} 轮（共 {total_games_simulated} 局）训练完成，总用时 {total_elapsed / 60.0:.1f} 分钟。",
        )
    emit_event(
        "completed",
        ok=True,
        stopped_by_user=False,
        stopped_by_budget=stopped_by_budget,
        can_resume=False,
        completed_rounds=completed_rounds,
        total_rounds=rounds,
        total_games=total_games_simulated,
        checkpoint=str(final_ckpt),
        elapsed_sec=round(total_elapsed, 2),
    )
    return 0


def run_offline_training(job: dict[str, Any], should_stop, should_pause=None) -> int:
    check_pause = should_pause or (lambda: False)
    exp_dir = Path(job["exp_dir"]).resolve()
    if str(exp_dir) not in sys.path:
        sys.path.insert(0, str(exp_dir))

    import train_autostone as ta

    out_dir = Path(job["run_dir"]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    init_ckpt = Path(job["start_checkpoint"]).resolve()
    rollout_dir = Path(str(job["rollout_dir"])).expanduser().resolve()
    if not rollout_dir.exists():
        raise RuntimeError(f"对局记录目录不存在：{rollout_dir}")

    jsonl_files = (
        [rollout_dir]
        if rollout_dir.is_file() and rollout_dir.suffix.lower() == ".jsonl"
        else sorted(p for p in rollout_dir.rglob("*.jsonl") if p.is_file())
    )
    if not jsonl_files:
        raise RuntimeError(f"目录 {rollout_dir} 下未找到任何 .jsonl 模拟对局记录文件。")

    device = _select_torch_device(str(job.get("device") or "auto"))
    rounds = max(1, int(job.get("rounds") or 3))
    budget_minutes = max(1, int(job.get("budget_minutes") or 30))
    budget_seconds = budget_minutes * 60.0
    lr = float(job.get("lr") or 3e-5)

    resume_mode = bool(job.get("resume"))
    resume_data = job.get("resume_state") if isinstance(job.get("resume_state"), dict) else None
    if resume_mode and resume_data is None:
        resume_data = _load_resume_state(out_dir)

    completed_rounds = 0
    prior_elapsed_sec = 0.0
    final_ckpt = out_dir / "final.pt"
    opt_path = out_dir / OPTIMIZER_STATE_FILENAME
    anchor_ckpt = init_ckpt
    learner_ckpt = init_ckpt

    if resume_mode and isinstance(resume_data, dict):
        completed_rounds = max(0, min(rounds, int(resume_data.get("completed_rounds") or 0)))
        prior_elapsed_sec = max(0.0, float(resume_data.get("elapsed_sec") or 0.0))
        raw_anchor = str(resume_data.get("anchor_checkpoint") or "").strip()
        if raw_anchor and Path(raw_anchor).is_file():
            anchor_ckpt = Path(raw_anchor).resolve()
        if completed_rounds > 0:
            raw_latest = str(resume_data.get("latest_checkpoint") or "").strip()
            round_candidate = out_dir / f"round-{completed_rounds:04d}.pt"
            if raw_latest and Path(raw_latest).is_file():
                learner_ckpt = Path(raw_latest).resolve()
            elif round_candidate.is_file():
                learner_ckpt = round_candidate.resolve()
            elif final_ckpt.is_file():
                learner_ckpt = final_ckpt.resolve()

    start_round = completed_rounds + 1

    cpu_cores = os.cpu_count() or 4
    torch.set_num_threads(min(4, max(1, cpu_cores // 2)))
    torch.manual_seed(17 + completed_rounds)

    started_at = time.monotonic()
    saved_elapsed_sec = prior_elapsed_sec
    emit_log("设备", f"计算设备已就绪：{device.upper()}（离线轨迹训练模式）")
    emit_event(
        "progress",
        round=min(rounds, start_round),
        total_rounds=rounds,
        completed_rounds=completed_rounds,
        stage=0,
        stage_label="读取对局记录",
        games_done=0,
        games_target=0,
        current_text=f"正在扫描并读取 {len(jsonl_files)} 个对局记录文件…",
    )

    loaded_games: list[dict[str, Any]] = []
    for jf in jsonl_files:
        if should_stop():
            raise StopRequested("用户请求停止任务")
        if check_pause():
            raise PauseRequested("用户请求暂停任务")
        try:
            with jf.open(encoding="utf-8-sig") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    g = json.loads(s)
                    if isinstance(g, dict) and g.get("Winner") in (0, 1, 2) and (g.get("Steps") or g.get("EotSamples")):
                        loaded_games.append(g)
        except Exception:
            continue

    if not loaded_games:
        raise RuntimeError(f"目录 {rollout_dir} 中的 .jsonl 文件不包含有效的 HearthPilot 对局轨迹。")

    emit_log("读取", f"已读取 {len(loaded_games)} 局有效模拟对局记录（来自 {len(jsonl_files)} 个文件）")
    if resume_mode and completed_rounds > 0:
        emit_log("恢复", f"正在从第 {completed_rounds} 轮断点加载权重：{learner_ckpt.name}")
    else:
        emit_log("启动", f"正在加载起始权重：{learner_ckpt.name}")

    model, vocab = ta.load_checkpoint(learner_ckpt, device)
    if anchor_ckpt.is_file() and anchor_ckpt.resolve() != learner_ckpt.resolve():
        init_policy, anchor_vocab = ta.load_checkpoint(anchor_ckpt, device)
        if vocab != anchor_vocab:
            emit_log("恢复", "原锚点权重词表不一致，改用当前断点权重作为离线锚点")
            init_policy = deepcopy(model)
            anchor_ckpt = learner_ckpt
        init_policy.eval().requires_grad_(False)
    else:
        init_policy = deepcopy(model).eval().requires_grad_(False)
        if not anchor_ckpt.is_file():
            anchor_ckpt = learner_ckpt
    anchor = init_policy

    args = _build_exit_args(
        exp_dir=exp_dir,
        out_dir=out_dir,
        init_ckpt=learner_ckpt,
        dotnet_bin=Path(job.get("dotnet_bin") or "/usr/bin/true"),
        worker_dll=Path(job.get("worker_dll") or "/usr/bin/true"),
        device=device,
        rounds=rounds,
        rollout_seeds=max(1, len(loaded_games) // 2),
        workers=1,
        rollout_k=16,
        update_epochs=1,
        lr=lr,
        first_seed=6900000,
    )
    args.start_iter = start_round
    args.total_iters = rounds
    args.iterations = max(1, rounds - start_round + 1)
    args.batch_games = min(8, max(1, len(loaded_games)))
    args.mask_eot_dead_features = bool(model.config.mask_eot_dead_features)
    args.eot_mask_version = model.config.eot_mask_version

    optimizer = ta.online_optimizer(model, args.lr)
    if resume_mode and completed_rounds > 0:
        opt_candidate = Path(str(resume_data.get("optimizer_path") or opt_path)) if isinstance(resume_data, dict) else opt_path
        if _load_optimizer_state(opt_candidate, optimizer, device):
            emit_log("恢复", "已恢复优化器动量状态（AdamW）")

    rng = random.Random(args.seed)
    if resume_mode and isinstance(resume_data, dict):
        if not _restore_rng_state(rng, resume_data.get("rng_state")):
            rng = random.Random(args.seed + completed_rounds * 1009)
    prior_models = {None: init_policy}

    def _persist_offline_resume(status_str: str, elapsed_val: float) -> None:
        latest_path = (
            (out_dir / f"round-{completed_rounds:04d}.pt").resolve()
            if completed_rounds > 0 and (out_dir / f"round-{completed_rounds:04d}.pt").is_file()
            else (final_ckpt.resolve() if final_ckpt.is_file() else learner_ckpt.resolve())
        )
        _atomic_write_json(
            out_dir / RESUME_STATE_FILENAME,
            {
                "version": 1,
                "run_id": str(job.get("run_id") or out_dir.name),
                "mode": "offline",
                "status": status_str,
                "completed_rounds": completed_rounds,
                "total_rounds": rounds,
                "next_round": completed_rounds + 1,
                "total_games": len(loaded_games) * completed_rounds,
                "elapsed_sec": round(max(0.0, elapsed_val), 2),
                "budget_minutes": budget_minutes,
                "anchor_checkpoint": str(anchor_ckpt.resolve()),
                "latest_checkpoint": str(latest_path),
                "optimizer_path": str(opt_path.resolve()) if opt_path.is_file() else "",
                "pool": [],
                "replay_rounds_files": [],
                "rng_state": _serialize_rng_state(rng),
                "first_seed": 6900000,
                "updated_at": time.time(),
            },
        )

    stopped_by_budget = False
    if start_round > rounds:
        _persist_offline_resume("completed", saved_elapsed_sec)
        emit_event(
            "completed",
            ok=True,
            stopped_by_user=False,
            stopped_by_budget=False,
            can_resume=False,
            completed_rounds=completed_rounds,
            total_rounds=rounds,
            total_games=len(loaded_games) * completed_rounds,
            checkpoint=str(final_ckpt) if final_ckpt.is_file() else str(learner_ckpt),
            elapsed_sec=round(saved_elapsed_sec, 2),
        )
        return 0

    _persist_offline_resume("running", saved_elapsed_sec)
    if resume_mode and completed_rounds > 0:
        emit_log("恢复", f"从第 {start_round} / {rounds} 轮继续离线轨迹训练")

    try:
        for r in range(start_round, rounds + 1):
            if should_stop():
                raise StopRequested("用户请求停止任务")
            if check_pause():
                raise PauseRequested("用户请求暂停任务")
            round_t0 = time.monotonic()

            emit_event(
                "progress",
                round=r,
                total_rounds=rounds,
                completed_rounds=completed_rounds,
                stage=0,
                stage_label="读取对局记录",
                games_done=len(loaded_games),
                games_target=len(loaded_games),
                current_text=f"第 {r} / {rounds} 轮 · 准备 {len(loaded_games)} 局离线轨迹样本",
            )

            fraction = (r - 1) / max(1, rounds - 1)
            cur_lr = ta.schedule(args.lr, args.lr * args.lr_min_frac, fraction)
            for pgroup in optimizer.param_groups:
                pgroup["lr"] = cur_lr
            kl_weight = ta.bc_anchor_weight(args, r, fraction)

            emit_event(
                "progress",
                round=r,
                total_rounds=rounds,
                completed_rounds=completed_rounds,
                stage=1,
                stage_label="更新模型",
                games_done=len(loaded_games),
                games_target=len(loaded_games),
                current_text=f"第 {r} / {rounds} 轮 · 正在使用 {device.upper()} 更新策略与价值网络",
            )

            order = list(range(len(loaded_games)))
            rng.shuffle(order)
            updates: list[dict[str, Any]] = []
            for batch_idx in ta.batches(order, args.batch_games):
                if should_stop():
                    raise StopRequested("用户请求停止任务")
                group = [loaded_games[i] for i in batch_idx]
                updates.extend(
                    ta.online_update(
                        model,
                        anchor,
                        init_policy,
                        optimizer,
                        group,
                        vocab,
                        args,
                        None,
                        kl_weight,
                        0.0,
                        None,
                        prior_keys=[None] * len(group),
                        prior_models=prior_models,
                    )
                )

            pg_loss = _mean_metric(updates, "pg_loss")
            vf_loss = _mean_metric(updates, "vf_loss")
            entropy_val = _mean_metric(updates, "entropy")
            policy_steps = int(sum(int(_metric_scalar(u["policy_steps"])) for u in updates))
            del updates, order
            _release_accelerator_memory(device)
            emit_log(
                "训练",
                f"第 {r} 轮离线更新完成（策略损失 {pg_loss:.4f} · 价值损失 {vf_loss:.4f} · 熵 {entropy_val:.3f} · 有效步数 {policy_steps}）",
            )

            emit_event(
                "progress",
                round=r,
                total_rounds=rounds,
                completed_rounds=completed_rounds,
                stage=2,
                stage_label="保存模型",
                games_done=len(loaded_games),
                games_target=len(loaded_games),
                current_text=f"第 {r} / {rounds} 轮 · 正在保存本轮模型权重",
            )

            round_ckpt = out_dir / f"round-{r:04d}.pt"
            _save_checkpoint_atomic(ta, round_ckpt, model, vocab, epoch=r)
            _save_checkpoint_atomic(ta, final_ckpt, model, vocab, epoch=r)
            _save_optimizer_atomic(opt_path, optimizer)

            completed_rounds = r
            round_elapsed = time.monotonic() - round_t0
            total_elapsed = prior_elapsed_sec + (time.monotonic() - started_at)
            saved_elapsed_sec = total_elapsed
            _prune_intermediate_checkpoints(
                out_dir,
                completed_rounds=completed_rounds,
                total_rounds=rounds,
                protected_paths=[final_ckpt, anchor_ckpt, round_ckpt],
            )
            _persist_offline_resume("completed" if r >= rounds else "running", saved_elapsed_sec)

            emit_event(
                "round_saved",
                round=r,
                total_rounds=rounds,
                completed_rounds=completed_rounds,
                checkpoint=str(final_ckpt),
                round_checkpoint=str(round_ckpt),
                games=len(loaded_games),
                total_games=len(loaded_games) * completed_rounds,
                elapsed_sec=round(total_elapsed, 2),
                metrics={
                    "round": r,
                    "games": len(loaded_games),
                    "policy_steps": policy_steps,
                    "pg_loss": round(pg_loss, 5),
                    "vf_loss": round(vf_loss, 5),
                    "entropy": round(entropy_val, 5),
                    "lr": cur_lr,
                    "round_seconds": round(round_elapsed, 2),
                },
            )
            emit_log("保存", f"第 {r} 轮权重已保存：{final_ckpt.name}")
            _release_accelerator_memory(device)

            if r < rounds and total_elapsed >= budget_seconds:
                stopped_by_budget = True
                _persist_offline_resume("completed", saved_elapsed_sec)
                emit_log(
                    "完成",
                    f"已达到设定的时间预算（{budget_minutes} 分钟），已完成第 {r} 轮保存并停止。",
                )
                break
            if r < rounds and check_pause():
                raise PauseRequested("已完成本轮保存并暂停离线训练")

    except PauseRequested:
        _persist_offline_resume("paused", saved_elapsed_sec)
        emit_log("暂停", f"离线训练已暂停并保存断点（已完成 {completed_rounds} / {rounds} 轮，随时可恢复）。")
        emit_event(
            "paused",
            ok=True,
            paused_by_user=True,
            can_resume=completed_rounds < rounds,
            completed_rounds=completed_rounds,
            total_rounds=rounds,
            total_games=len(loaded_games) * completed_rounds,
            checkpoint=str(final_ckpt) if final_ckpt.is_file() else "",
            elapsed_sec=round(saved_elapsed_sec, 2),
        )
        return 0

    except StopRequested:
        total_elapsed = prior_elapsed_sec + (time.monotonic() - started_at)
        _persist_offline_resume("stopped", saved_elapsed_sec)
        emit_log("停止", f"离线训练已停止（已完成 {completed_rounds} / {rounds} 轮）。")
        emit_event(
            "completed",
            ok=completed_rounds > 0 and final_ckpt.is_file(),
            stopped_by_user=True,
            stopped_by_budget=False,
            can_resume=completed_rounds < rounds and final_ckpt.is_file(),
            completed_rounds=completed_rounds,
            total_rounds=rounds,
            total_games=len(loaded_games) * completed_rounds,
            checkpoint=str(final_ckpt) if final_ckpt.is_file() else "",
            elapsed_sec=round(total_elapsed, 2),
        )
        return 0

    total_elapsed = prior_elapsed_sec + (time.monotonic() - started_at)
    _persist_offline_resume("completed", total_elapsed)
    if not stopped_by_budget:
        emit_log("完成", f"离线轨迹训练已完成全部 {completed_rounds} 轮，总用时 {total_elapsed:.1f}s。")
    emit_event(
        "completed",
        ok=True,
        stopped_by_user=False,
        stopped_by_budget=stopped_by_budget,
        can_resume=False,
        completed_rounds=completed_rounds,
        total_rounds=rounds,
        total_games=len(loaded_games) * completed_rounds,
        checkpoint=str(final_ckpt),
        elapsed_sec=round(total_elapsed, 2),
    )
    return 0


def _paired_details(before_all, after_all, before, after, before_sum, after_sum, planned):
    def win(row):
        return row["Winner"] == row["Seat"]

    def side_details(all_rows, paired, summary):
        draws = summary["draws"]
        turns = [row["Turns"] for row in paired.values() if row.get("Turns") is not None]
        average_ms = summary["avgDecisionMs"]
        return {
            "draws": draws,
            "losses": len(paired) - summary["wins"] - draws,
            "errors": sum(row["Winner"] < 0 for row in all_rows.values()),
            "missing": max(0, planned - len(all_rows)),
            "avg_decision_ms": round(average_ms, 1) if average_ms is not None else None,
            "avg_turns": round(sum(turns) / len(turns), 1) if turns else None,
        }

    by_seed = defaultdict(list)
    by_primary = defaultdict(list)
    by_opponent = defaultdict(list)
    for key, before_row in before.items():
        after_row = after[key]
        paired_wins = (win(before_row), win(after_row))
        by_seed[key[0]].append(int(paired_wins[1]) - int(paired_wins[0]))
        by_primary[before_row.get("Primary") or "未知主练卡组"].append(paired_wins)
        by_opponent[before_row.get("Opponent") or "未知对手卡组"].append(paired_wins)

    def win_table(groups):
        return [
            {"deck": name, "games": len(rows), "before_wins": sum(b for b, _ in rows),
             "after_wins": sum(a for _, a in rows)}
            for name, rows in sorted(groups.items(), key=lambda group: (-len(group[1]), group[0]))
        ]

    delta_ci95 = None
    if len(by_seed) >= 10:
        # Resample whole seeds so mirrored games stay together.
        counts = np.array([len(deltas) for deltas in by_seed.values()])
        changes = np.array([sum(deltas) for deltas in by_seed.values()])
        if np.any(changes):
            draws = np.random.default_rng(0).integers(len(counts), size=(2000, len(counts)))
            samples = 100 * changes[draws].sum(axis=1) / counts[draws].sum(axis=1)
            delta_ci95 = np.percentile(samples, [2.5, 97.5]).round(2).tolist()
    return {
        "before": side_details(before_all, before, before_sum),
        "after": side_details(after_all, after, after_sum),
        "valid_seeds": len(by_seed),
        "mirrored_seeds": sum(len(deltas) == 2 for deltas in by_seed.values()),
        "delta_ci95": delta_ci95,
        "by_primary": win_table(by_primary),
        "by_opponent": win_table(by_opponent),
    }


def run_paired_evaluation(job: dict[str, Any], should_stop) -> int:
    exp_dir = Path(job["exp_dir"]).resolve()
    if str(exp_dir) not in sys.path:
        sys.path.insert(0, str(exp_dir))

    import eval_autostone as ea
    import train_autostone as ta

    eval_dir = Path(job["eval_dir"]).resolve()
    eval_dir.mkdir(parents=True, exist_ok=True)
    before_ckpt = Path(job["before_checkpoint"]).resolve()
    after_ckpt = Path(job["after_checkpoint"]).resolve()
    dotnet_bin = Path(job["dotnet_bin"]).resolve()
    worker_dll = Path(job["worker_dll"]).resolve()
    decks_file = Path(job["decks_file"]).resolve()
    primary_deck = str(job.get("primary_deck") or "").strip()

    games_per_model = max(2, int(job.get("games_per_model") or 40))
    if games_per_model % 2 != 0:
        games_per_model += 1
    seeds = max(1, games_per_model // 2)
    total_duel_games = games_per_model * 2
    first_seed = int(job.get("first_seed") or 6800000)
    rollout_k = max(2, int(job.get("rollout_k") or 16))
    device = _select_torch_device(str(job.get("device") or "auto"))
    cpu_cores = os.cpu_count() or 4
    workers = max(1, min(games_per_model, min(8, cpu_cores)))

    from contextlib import ExitStack
    from hpc_sim_pilot.portable_model import (
        is_portable_model_path,
        mixed_gpu_server,
        read_portable_manifest,
    )

    def _inspect_eval_cfg(ckpt: Path) -> Any:
        if is_portable_model_path(ckpt):
            raw_cfg = dict((read_portable_manifest(ckpt).get("config") or {}))
            return SimpleNamespace(
                mask_eot_dead_features=bool(raw_cfg.get("mask_eot_dead_features", False)),
                eot_mask_version=int(raw_cfg.get("eot_mask_version", 1)),
            )
        meta = torch.load(ckpt, map_location="cpu", weights_only=True)
        cfg = ta.model_config({"arch_version": 1, **(meta.get("config") or {})})
        del meta
        return cfg

    # Inspect both checkpoint configs so gpu_server receives exact EOT masking flags
    before_is_portable = is_portable_model_path(before_ckpt)
    after_is_portable = is_portable_model_path(after_ckpt)
    any_portable = before_is_portable or after_is_portable
    before_cfg = _inspect_eval_cfg(before_ckpt)
    after_cfg = _inspect_eval_cfg(after_ckpt)
    gc.collect()

    def _mk_server_args(c: Any) -> SimpleNamespace:
        return SimpleNamespace(
            port=0,
            device=device,
            bf16=False,
            compile=False,
            dotnet=dotnet_bin,
            worker=worker_dll,
            mask_eot_dead_features=bool(c.mask_eot_dead_features),
            eot_mask_version=c.eot_mask_version,
        )

    before_server_args = _mk_server_args(before_cfg)
    same_mask_cfg = (
        bool(before_cfg.mask_eot_dead_features) == bool(after_cfg.mask_eot_dead_features)
        and before_cfg.eot_mask_version == after_cfg.eot_mask_version
    )

    env = dict(os.environ)
    env.setdefault("DOTNET_ROOT", str(dotnet_bin.parent))
    env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
    env["DOTNET_NOLOGO"] = "1"

    before_out = eval_dir / "before_duel.jsonl"
    after_out = eval_dir / "after_duel.jsonl"
    started_at = time.monotonic()

    emit_log("启动", f"正在启动配对评测推理服务（{device.upper()} · 每模型 {games_per_model} 局，共 {total_duel_games} 局镜像对局）")

    try:
        with ExitStack() as stack:
            if any_portable:
                if same_mask_cfg:
                    port = stack.enter_context(
                        mixed_gpu_server(
                            exp_dir,
                            before_ckpt,
                            after_ckpt,
                            device=device,
                            bf16=False,
                            mask_eot_dead_features=bool(before_cfg.mask_eot_dead_features),
                            eot_mask_version=before_cfg.eot_mask_version,
                        )
                    )
                    before_spec = f"gpu:127.0.0.1:{port}/0"
                    after_spec = f"gpu:127.0.0.1:{port}/1"
                else:
                    port_before = stack.enter_context(
                        mixed_gpu_server(
                            exp_dir,
                            before_ckpt,
                            device=device,
                            bf16=False,
                            mask_eot_dead_features=bool(before_cfg.mask_eot_dead_features),
                            eot_mask_version=before_cfg.eot_mask_version,
                        )
                    )
                    port_after = stack.enter_context(
                        mixed_gpu_server(
                            exp_dir,
                            after_ckpt,
                            device=device,
                            bf16=False,
                            mask_eot_dead_features=bool(after_cfg.mask_eot_dead_features),
                            eot_mask_version=after_cfg.eot_mask_version,
                        )
                    )
                    before_spec = f"gpu:127.0.0.1:{port_before}/0"
                    after_spec = f"gpu:127.0.0.1:{port_after}/0"
            elif same_mask_cfg:
                port = stack.enter_context(ta.gpu_server(before_server_args, before_ckpt, after_ckpt))
                before_spec = f"gpu:127.0.0.1:{port}/0"
                after_spec = f"gpu:127.0.0.1:{port}/1"
            else:
                port_before = stack.enter_context(ta.gpu_server(before_server_args, before_ckpt))
                port_after = stack.enter_context(ta.gpu_server(_mk_server_args(after_cfg), after_ckpt))
                before_spec = f"gpu:127.0.0.1:{port_before}/0"
                after_spec = f"gpu:127.0.0.1:{port_after}/0"

            for phase_idx, (model_spec, label, out_file) in enumerate(
                ((before_spec, "训练前模型", before_out), (after_spec, "训练后模型", after_out))
            ):
                if should_stop():
                    raise StopRequested("用户请求停止评测")
                base_games = phase_idx * games_per_model
                opts: dict[str, Any] = {
                    "decks": str(decks_file),
                    "first": first_seed,
                    "seeds": seeds,
                    "workers": workers,
                    "model": model_spec,
                    "opp_model": before_spec,
                    "out": str(out_file.resolve()),
                    "lethal_ms": 15,
                    "search_mode": "gumbel",
                    "rollout_k": rollout_k,
                    "gumbel_m": min(8, max(2, rollout_k)),
                    "rollout_temp": 0.7,
                    "plan_reuse": 1,
                    "lethal_k": 64,
                    "reply_w": 0,
                    "reply_top": 4,
                }
                if primary_deck:
                    opts["primary_deck"] = primary_deck

                cmd = ta.worker_command(before_server_args, "autostone-duel", **opts)

                def _on_eval_prog(done: int, _target: int, _base: int = base_games, _lbl: str = label) -> None:
                    cur = min(total_duel_games, _base + done)
                    emit_event(
                        "eval_progress",
                        phase="before" if _base == 0 else "after",
                        games_done=cur,
                        games_total=total_duel_games,
                        stage_text=f"正在评测{_lbl}（已完成 {cur} / {total_duel_games} 局）",
                    )

                _on_eval_prog(0, games_per_model)
                _run_dotnet_with_live_progress(
                    cmd,
                    cwd=exp_dir,
                    env=env,
                    out_jsonl=out_file,
                    expected_games=games_per_model,
                    should_stop=should_stop,
                    on_progress=_on_eval_prog,
                )

    except StopRequested:
        emit_log("停止", "配对评测已按请求停止。")
        emit_event("eval_stopped", stopped_by_user=True)
        return 0

    elapsed = time.monotonic() - started_at
    before_all = ea.read_results(before_out)
    after_all = ea.read_results(after_out)
    paired_keys = {
        key for key in before_all.keys() & after_all.keys()
        if min(before_all[key]["Winner"], after_all[key]["Winner"]) >= 0
        and all(before_all[key].get(field) == after_all[key].get(field) for field in ("Primary", "Opponent"))
    }
    if not paired_keys:
        raise RuntimeError("评测未生成有效配对对局，请检查模拟器日志后重试。")
    before_rows = {key: before_all[key] for key in sorted(paired_keys)}
    after_rows = {key: after_all[key] for key in before_rows}
    before_sum = ea.summarize(before_rows, seconds=elapsed / 2.0)
    after_sum = ea.summarize(after_rows, baseline=before_rows, seconds=elapsed / 2.0)
    comp = after_sum["baseline"]

    valid_games = comp["common_games"]
    before_wins = comp["base_wins"]
    after_wins = comp["new_wins"]
    before_wr = before_wins / valid_games
    after_wr = after_wins / valid_games
    delta_pp = comp["diff_pp"]
    mcnemar_p = comp["mcnemar_p"]
    gained = comp["flipped_L_to_W"]
    lost = comp["flipped_W_to_L"]
    both_win = comp["both_win"]
    both_lose = comp["both_lose"]
    details = _paired_details(before_all, after_all, before_rows, after_rows, before_sum, after_sum, games_per_model)
    delta_ci95 = details["delta_ci95"]

    if delta_ci95 and delta_ci95[0] > 0:
        verdict = "improved"
        verdict_label = "训练后胜率提升"
    elif delta_ci95 and delta_ci95[1] < 0:
        verdict = "regressed"
        verdict_label = "训练后胜率下降"
    else:
        verdict = "inconclusive"
        verdict_label = "差异尚不明确"

    s1_before = before_sum.get("S1") or {}
    s2_before = before_sum.get("S2") or {}
    s1_after = after_sum.get("S1") or {}
    s2_after = after_sum.get("S2") or {}

    report = {
        "eval_id": str(job.get("eval_id") or eval_dir.name),
        "created_at": time.time(),
        "before_model_id": str(job.get("before_model_id") or ""),
        "before_model_name": str(job.get("before_model_name") or before_ckpt.name),
        "after_model_id": str(job.get("after_model_id") or ""),
        "after_model_name": str(job.get("after_model_name") or after_ckpt.name),
        "scope": str(job.get("scope") or "pool"),
        "scope_label": str(job.get("scope_label") or "内置卡组池抽样"),
        "primary_deck_label": str(job.get("primary_deck_label") or primary_deck or "内置卡组池抽样"),
        "opponent_label": str(job.get("opponent_label") or "内置卡组池抽样"),
        "first_seed": first_seed,
        "suite_digest": str(job.get("suite_digest") or ""),
        "games_per_model": games_per_model,
        "valid_games": valid_games,
        "before_wins": before_wins,
        "after_wins": after_wins,
        "before_winrate": round(before_wr * 100.0, 2),
        "after_winrate": round(after_wr * 100.0, 2),
        "delta_pp": round(delta_pp, 2),
        "verdict": verdict,
        "verdict_label": verdict_label,
        "mcnemar_p": round(mcnemar_p, 4),
        "before_ci95": [round(x * 100.0, 2) if x is not None else None for x in (before_sum.get("wilson_ci95") or [None, None])],
        "after_ci95": [round(x * 100.0, 2) if x is not None else None for x in (after_sum.get("wilson_ci95") or [None, None])],
        "first_player": {
            "before_wins": int(s1_before.get("wins") or 0),
            "before_games": int(s1_before.get("games") or 0),
            "before_winrate": round(float(s1_before.get("winrate") or 0.0) * 100.0, 2),
            "after_wins": int(s1_after.get("wins") or 0),
            "after_games": int(s1_after.get("games") or 0),
            "after_winrate": round(float(s1_after.get("winrate") or 0.0) * 100.0, 2),
        },
        "second_player": {
            "before_wins": int(s2_before.get("wins") or 0),
            "before_games": int(s2_before.get("games") or 0),
            "before_winrate": round(float(s2_before.get("winrate") or 0.0) * 100.0, 2),
            "after_wins": int(s2_after.get("wins") or 0),
            "after_games": int(s2_after.get("games") or 0),
            "after_winrate": round(float(s2_after.get("winrate") or 0.0) * 100.0, 2),
        },
        "flipped_l_to_w": gained,
        "flipped_w_to_l": lost,
        "both_win": both_win,
        "both_lose": both_lose,
        "avg_decision_ms": round(float(after_sum.get("avgDecisionMs") or 0.0), 1),
        "elapsed_sec": round(elapsed, 2),
        "device": device,
        "details": details,
    }
    (eval_dir / "eval_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    emit_log(
        "完成",
        f"配对评测完成：{verdict_label}（训练前 {report['before_winrate']:.1f}% → 训练后 {report['after_winrate']:.1f}%，变化 {delta_pp:+.1f} 个百分点）",
    )
    emit_event("eval_completed", report=report)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="HearthPilot Training & Evaluation Subprocess Worker")
    parser.add_argument("--job-file", type=Path, required=True, help="JSON job specification")
    args = parser.parse_args(argv)

    job = json.loads(args.job_file.read_text(encoding="utf-8"))
    stop_flag_path = Path(str(job.get("stop_file") or "")).resolve() if job.get("stop_file") else None
    pause_flag_path = Path(str(job.get("pause_file") or "")).resolve() if job.get("pause_file") else None
    stop_signal_received = False

    def _on_signal(_signum, _frame) -> None:
        nonlocal stop_signal_received
        stop_signal_received = True

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass

    def should_stop() -> bool:
        if stop_signal_received:
            return True
        if stop_flag_path is not None and stop_flag_path.exists():
            return True
        return False

    def should_pause() -> bool:
        if pause_flag_path is not None and pause_flag_path.exists():
            return True
        return False

    try:
        job_type = str(job.get("job_type") or "train").strip().lower()
        if job_type == "eval":
            return run_paired_evaluation(job, should_stop)
        mode = str(job.get("mode") or "online").strip().lower()
        if mode == "offline":
            return run_offline_training(job, should_stop, should_pause=should_pause)
        return run_online_training(job, should_stop, should_pause=should_pause)
    except Exception as exc:
        emit_log("错误", str(exc))
        emit_event("failed", error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
