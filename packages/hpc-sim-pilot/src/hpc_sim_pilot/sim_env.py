"""Real FasterStone `.NET 10` `HearthstoneSimEnv(GameEnvPort)` and paired evaluator.

Backed 100% by the real SabberStoneCore / FasterStone engine (`HpcSimHost.dll`),
supporting authentic Standard & Wild Hearthstone deckstrings, sideboards, runes,
discover choices, and same-seed seat-swapped paired evaluation.
"""

from __future__ import annotations

import collections
import math
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from hpc_protocol import (
    DecisionTrace,
    GameAction,
    GameEnvPort,
    GameObservation,
    MatchTrajectoryRecorder,
    StrategyProvider,
    decode_message,
    encode_message,
    utf8_subprocess_env,
)

from .dll_guard import DllGuardStatus, check_and_rebuild_dotnet_project
from .paths import resolve_dotnet_cli, resolve_workspace_roots


def resolve_sim_host_paths(
    hearthpilot_dir: Optional[str | Path] = None,
) -> tuple[Path, Path, Path]:
    """Return `(csproj_path, dll_path, pilot_dir)` for `HpcSimHost`."""
    _, _, default_pilot = resolve_workspace_roots()
    pilot_dir = Path(hearthpilot_dir).expanduser().resolve() if hearthpilot_dir else default_pilot
    dotnet_dir = Path(__file__).resolve().parents[2] / "dotnet"
    csproj = dotnet_dir / "HpcSimHost.csproj"
    dll = dotnet_dir / "bin" / "Release" / "net10.0" / "HpcSimHost.dll"
    if runtime := os.getenv("HPC_RUNTIME"):
        simhost_dir = Path(runtime) / "simhost"
        cand = simhost_dir / "HpcSimHost.dll"
        legacy = simhost_dir / "HsHelmSimHost.dll"
        dll = cand if cand.is_file() or not legacy.is_file() else legacy
    return csproj, dll, pilot_dir


def ensure_sim_host_built(
    *,
    hearthpilot_dir: Optional[str | Path] = None,
    auto_rebuild: bool = True,
) -> DllGuardStatus:
    """Verify `HpcSimHost.dll` matches C# sources and build automatically if stale/missing."""
    csproj, dll, pilot_dir = resolve_sim_host_paths(hearthpilot_dir)
    if os.getenv("HPC_RUNTIME"):
        exists = dll.is_file()
        return DllGuardStatus(
            source_root=str(csproj.parent), dll_path=str(dll), source_fingerprint="",
            recorded_fingerprint="", dll_exists=exists, is_stale=not exists, rebuilt=False,
            rebuild_ok=exists, message="内置模拟器就绪" if exists else f"内置模拟器缺失 {dll}",
        )
    return check_and_rebuild_dotnet_project(
        csproj_path=csproj,
        dll_path=dll,
        source_roots=[csproj.parent, pilot_dir / "fasterstone"],
        extra_build_args=[f"-p:HearthPilotDir={pilot_dir}"],
        auto_rebuild=auto_rebuild,
    )


class HearthstoneSimEnv(GameEnvPort):
    """Gym-style simulation environment powered by the real FasterStone `.NET 10` engine."""

    def __init__(
        self,
        *,
        hearthpilot_dir: Optional[str | Path] = None,
        auto_build: bool = True,
        rpc_timeout_sec: float = 30.0,
    ) -> None:
        self._csproj, self._dll, self._pilot_dir = resolve_sim_host_paths(hearthpilot_dir)
        self._auto_build = bool(auto_build)
        self._rpc_timeout_sec = float(rpc_timeout_sec)

        self._proc: Optional[subprocess.Popen[str]] = None
        self._write_lock = threading.Lock()
        self._stderr_ring: collections.deque[str] = collections.deque(maxlen=200)
        self._stderr_thread: Optional[threading.Thread] = None
        self._ready_info: dict[str, Any] = {}
        self._last_obs: Optional[GameObservation] = None

    @property
    def engine_info(self) -> dict[str, Any]:
        return dict(self._ready_info)

    def _stderr_drain(self, proc: subprocess.Popen[str]) -> None:
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                self._stderr_ring.append(line.rstrip("\r\n"))
        except Exception:
            pass

    def start(self) -> dict[str, Any]:
        if self._proc is not None and self._proc.poll() is None:
            return self._ready_info

        status = ensure_sim_host_built(hearthpilot_dir=self._pilot_dir, auto_rebuild=self._auto_build)
        if not status.dll_exists or not status.rebuild_ok:
            raise RuntimeError(f"FasterStone 模拟器未就绪: {status.message}")

        dotnet = resolve_dotnet_cli()
        if not dotnet:
            raise RuntimeError("未找到 .NET 10 运行时，无法启动真实 FasterStone 模拟器")

        decks_json = self._pilot_dir / "exp" / "standard-decks.json"
        cmd = [dotnet, str(self._dll)]
        if decks_json.is_file():
            cmd.extend(["--decks-json", str(decks_json)])

        env = utf8_subprocess_env()
        env["HPC_PILOT_DIR"] = str(self._pilot_dir)

        proc = subprocess.Popen(
            cmd,
            cwd=str(self._pilot_dir),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self._proc = proc
        self._stderr_thread = threading.Thread(target=self._stderr_drain, args=(proc,), daemon=True)
        self._stderr_thread.start()

        assert proc.stdout is not None
        ready_line = proc.stdout.readline()
        if not ready_line:
            err = "\n".join(self._stderr_ring)
            self.close()
            raise RuntimeError(f"HpcSimHost 启动失败: {err}")
        ready = decode_message(ready_line)
        if ready.get("status") != "ready":
            self.close()
            raise RuntimeError(f"HpcSimHost 握手异常: {ready}")
        self._ready_info = ready
        return ready

    def _rpc(self, op: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._proc is None or self._proc.poll() is not None:
            self.start()
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        req_id = f"{op}-{uuid.uuid4().hex[:10]}"
        frame = {"id": req_id, "op": op, **payload}
        with self._write_lock:
            self._proc.stdin.write(encode_message(frame))
            self._proc.stdin.flush()
            while True:
                line = self._proc.stdout.readline()
                if not line:
                    err = "\n".join(self._stderr_ring)
                    raise RuntimeError(f"HpcSimHost 意外退出: {err}")
                msg = decode_message(line)
                if msg.get("id") == req_id:
                    if not msg.get("ok"):
                        raise RuntimeError(f"HpcSimHost `{op}` 错误: {msg.get('error')}")
                    return msg

    def list_builtin_decks(self) -> dict[str, str]:
        resp = self._rpc("list_decks", {})
        return dict(resp.get("decks") or {})

    def reset(
        self,
        *,
        deck1: str = "打脸法",
        deck2: str = "艾雅贼",
        seed: int = 42,
        agent_seat: int = 1,
        opponent_policy: str = "heuristic",
        **kwargs: Any,
    ) -> GameObservation:
        del kwargs
        resp = self._rpc(
            "reset",
            {
                "deck1": deck1,
                "deck2": deck2,
                "seed": int(seed),
                "agent_seat": int(agent_seat),
                "opponent_policy": opponent_policy,
            },
        )
        obs = GameObservation.from_dict(resp["obs"])
        self._last_obs = obs
        return obs

    def step(
        self,
        action: GameAction | int,
    ) -> tuple[GameObservation, float, bool, dict[str, Any]]:
        if isinstance(action, int):
            payload: dict[str, Any] = {"action_index": int(action)}
        elif isinstance(action, GameAction):
            payload = {"action": action.to_dict()}
        else:
            raise TypeError(f"action 必须为 GameAction 或 int 下标，实际为 {type(action).__name__}")
        resp = self._rpc("step", payload)
        obs = GameObservation.from_dict(resp["obs"])
        self._last_obs = obs
        return obs, float(resp.get("reward", 0.0)), bool(resp.get("done", False)), dict(resp.get("info") or {})

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write(encode_message({"id": "bye", "op": "shutdown"}))
                proc.stdin.flush()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def __enter__(self) -> "HearthstoneSimEnv":
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def wilson_interval(wins: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if total <= 0:
        return 0.0, 1.0
    p = wins / total
    denom = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * total)) / total)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def evaluate_paired(
    strategy: StrategyProvider,
    *,
    deck1: str = "打脸法",
    deck2: str = "艾雅贼",
    num_seeds: int = 4,
    first_seed: int = 1000,
    opponent_strategy: Optional[StrategyProvider] = None,
    opponent_policy: str = "heuristic",
    record_dir: Optional[str | Path] = None,
    hearthpilot_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Run real same-seed seat-swapped paired matches on FasterStone `.NET 10`."""
    t0 = time.perf_counter()
    wins = 0
    losses = 0
    draws = 0
    first_seat_wins = 0
    second_seat_wins = 0
    total_turns = 0
    total_steps = 0
    matches: list[dict[str, Any]] = []

    strategy.on_load()
    if opponent_strategy is not None:
        opponent_strategy.on_load()

    with HearthstoneSimEnv(hearthpilot_dir=hearthpilot_dir) as env:
        for i in range(int(num_seeds)):
            seed = int(first_seed) + i
            for seat in (1, 2):
                d1, d2 = (deck1, deck2) if seat == 1 else (deck2, deck1)
                eff_opp = "external" if opponent_strategy is not None else opponent_policy
                obs = env.reset(deck1=d1, deck2=d2, seed=seed, agent_seat=seat, opponent_policy=eff_opp)
                rec = (
                    MatchTrajectoryRecorder(
                        match_id=f"eval_seed{seed}_seat{seat}",
                        deck_name=deck1,
                        provider_id=getattr(strategy, "provider_id", "strategy"),
                    )
                    if record_dir is not None
                    else None
                )
                done = obs.phase == "GAME_OVER"
                info: dict[str, Any] = {}
                step_guard = 0
                while not done and step_guard < 5000:
                    step_guard += 1
                    active_seat = int((obs.metadata or {}).get("active_seat", seat))
                    if active_seat == seat or opponent_strategy is None:
                        trace: DecisionTrace = strategy.decide(obs)
                        if rec is not None:
                            rec.record_step(obs, trace)
                        obs, _rew, done, info = env.step(trace.action)
                    else:
                        opp_trace: DecisionTrace = opponent_strategy.decide(obs)
                        obs, _rew, done, info = env.step(opp_trace.action)

                winner = int(info.get("winner", 0))
                won = winner == seat
                if winner == 0:
                    draws += 1
                elif won:
                    wins += 1
                    if seat == 1:
                        first_seat_wins += 1
                    else:
                        second_seat_wins += 1
                else:
                    losses += 1
                total_turns += int(info.get("turn", obs.turn))
                total_steps += int(info.get("step", step_guard))
                if rec is not None and record_dir is not None:
                    rec.flush(record_dir, winner=winner)
                matches.append(
                    {
                        "seed": seed,
                        "seat": seat,
                        "winner": winner,
                        "won": won,
                        "turns": int(info.get("turn", obs.turn)),
                        "steps": int(info.get("step", step_guard)),
                    }
                )

    total_games = wins + losses + draws
    wr = wins / total_games if total_games else 0.0
    ci_lo, ci_hi = wilson_interval(wins, total_games)
    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "engine": "fasterstone-net10",
        "deck1": deck1,
        "deck2": deck2,
        "games": total_games,
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "win_rate": round(wr, 4),
        "wilson_95_ci": [round(ci_lo, 4), round(ci_hi, 4)],
        "first_seat_win_rate": round(first_seat_wins / max(1, num_seeds), 4),
        "second_seat_win_rate": round(second_seat_wins / max(1, num_seeds), 4),
        "avg_turns": round(total_turns / max(1, total_games), 2),
        "elapsed_sec": elapsed,
        "games_per_sec": round(total_games / max(elapsed, 1e-6), 2),
        "matches": matches,
    }
