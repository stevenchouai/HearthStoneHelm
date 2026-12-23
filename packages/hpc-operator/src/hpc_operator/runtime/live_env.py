"""Real `HearthstoneLiveEnv(GameEnvPort)` backed by migrated Power.log perception & OperationLayer."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Literal, Optional

from hpc_protocol import (
    DecisionTrace,
    GameAction,
    GameEnvPort,
    GameObservation,
    MatchTrajectoryRecorder,
    StrategyProvider,
)

from hpc_operator.perception import log_op
from hpc_operator.perception.log_state import LogState, update_state
from hpc_operator.perception.observation_adapter import (
    game_action_to_proposed_action,
    observation_from_strategy_state,
)
from hpc_operator.perception.power_log import find_latest_power_log
from hpc_operator.perception.strategy import StrategyState

LiveEnvMode = Literal["actuate", "advise", "record"]


class PowerLogLiveObserver:
    """Incremental real `Power.log` reader backed by the migrated `LogState` parser."""

    def __init__(self, log_root: str | Path) -> None:
        self.log_root = Path(log_root).expanduser().resolve()
        self._state = LogState()
        self._path: Optional[Path] = None
        self._inode: Optional[int] = None
        self._offset: int = 0

    def sync(self) -> Optional[StrategyState]:
        path = find_latest_power_log(self.log_root)
        if path is None or not path.is_file():
            return None
        stat = path.stat()
        if path != self._path or stat.st_ino != self._inode or stat.st_size < self._offset:
            self._state = LogState()
            self._path, self._inode, self._offset = path, stat.st_ino, 0
        if stat.st_size > self._offset:
            with path.open("rb") as fh:
                fh.seek(self._offset)
                data = fh.read()
            end = data.rfind(b"\n") + 1
            if end > 0:
                self._offset += end
                lines = data[:end].decode("utf-8", errors="replace").splitlines()
                for line in lines:
                    rec = log_op.parse_line(line)
                    if rec is not None:
                        update_state(self._state, rec)
        if not self._state.available:
            return None
        snap = StrategyState(self._state)
        snap.log_revision = self._state.revision
        return snap


class HearthstoneLiveEnv(GameEnvPort):
    """Unified real-game environment supporting `actuate`, `advise`, and `record` modes."""

    def __init__(
        self,
        *,
        mode: LiveEnvMode = "advise",
        log_root: Optional[str | Path] = None,
        record_dir: Optional[str | Path] = None,
        observer: Optional[Callable[[], Optional[GameObservation]]] = None,
        actuator: Optional[Callable[[GameAction, GameObservation], bool]] = None,
    ) -> None:
        self.mode: LiveEnvMode = mode
        self._log_observer = PowerLogLiveObserver(log_root) if log_root else None
        self._custom_observer = observer
        self._custom_actuator = actuator
        self._record_dir = Path(record_dir) if record_dir else None
        self._last_obs: Optional[GameObservation] = None
        self._recorder: Optional[MatchTrajectoryRecorder] = None

    def observe(self) -> Optional[GameObservation]:
        if self._custom_observer is not None:
            obs = self._custom_observer()
        elif self._log_observer is not None:
            snap = self._log_observer.sync()
            obs = observation_from_strategy_state(snap) if snap is not None else None
        else:
            obs = None
        if obs is not None:
            self._last_obs = obs
        return obs

    def reset(self, **kwargs: Any) -> GameObservation:
        obs = self.observe()
        if obs is None:
            obs = GameObservation(phase="MAIN_ACTION", is_my_turn=False)
        self._last_obs = obs
        if self._record_dir is not None:
            self._recorder = MatchTrajectoryRecorder(match_id=obs.match_id or "live-match", provider_id=f"live:{self.mode}")
        return obs

    def _default_actuate(self, action: GameAction, obs: GameObservation) -> bool:
        if self.mode != "actuate":
            return True
        if action.type == "CONCEDE":
            from hpc_operator.actuator import fsm_action

            fsm_action.ClickConcede()
            return True
        raw_state = (obs.metadata or {}).get("legacy_strategy_state")
        if raw_state is None:
            raise RuntimeError("真实 actuate 模式缺少实时 StrategyState")
        proposed = game_action_to_proposed_action(action, raw_state)
        if proposed is None:
            return False
        from hpc_operator.core.operation_api import OperationLayer

        op_layer = OperationLayer()
        return bool(op_layer.execute_proposed_action(proposed, raw_state))

    def step(self, action: GameAction) -> tuple[GameObservation, float, bool, dict[str, Any]]:
        obs_before = self._last_obs or self.reset()
        executed = False
        if self.mode == "actuate":
            if self._custom_actuator is not None:
                executed = bool(self._custom_actuator(action, obs_before))
            else:
                executed = self._default_actuate(action, obs_before)
        if self._recorder is not None:
            self._recorder.record_step(obs_before, DecisionTrace(action=action, provider_id=f"live:{self.mode}"))
        next_obs = self.observe() or obs_before
        done = next_obs.phase == "GAME_OVER" or action.type == "CONCEDE"
        if done and self._recorder is not None and self._record_dir is not None:
            self._recorder.flush(self._record_dir)
        return next_obs, 0.0, done, {"mode": self.mode, "executed": executed}

    def run_single_step(self, provider: StrategyProvider) -> tuple[Optional[DecisionTrace], dict[str, Any]]:
        obs = self.observe()
        if obs is None or not obs.is_my_turn or obs.phase == "GAME_OVER":
            return None, {"skipped": True}
        trace = provider.decide(obs)
        _, _, done, info = self.step(trace.action)
        return trace, {**info, "done": done}

    def close(self) -> None:
        if self._recorder is not None and self._record_dir is not None and self._recorder.steps:
            self._recorder.flush(self._record_dir)
        self._recorder = None
