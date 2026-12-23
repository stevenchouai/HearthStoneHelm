"""Stable, decoupled Operation Layer public interface for hs-mac-pilot.

Architecture boundary
=====================
This module is the single contract separating the **Operation Layer (操作层)** from
the **Decision / Logic Layer (逻辑层)**:

  Decision Layer (HearthPilot / future neural models / LLM / custom RL / replay)
          │
          │  implements `DecisionEnginePort` (emits pure `ProposedAction` / mulligan slots)
          ▼
  Operation Layer (`OperationLayer`, `RecommendationAdapter`, `RecommendationFlow`,
                   `MulliganFlow`, `ManualController`, `click.py`, macOS platform layer)
          │
          │  preserves ALL real-world HSLegendArriver hotfixes:
          │  - Rewind 3s settle & timeline branch dedup
          │  - Old God 4-skill panel (`SKILL_CARD_POINTS[4]`) & Yogg 40s quiet window
          │  - Assemble 2x2 panel (`ASSEMBLE_CARD_POINTS` + confirm)
          │  - Location targeting hand cards / Choose One / Starship launch
          │  - Trade vs Tempt/Prepare (`tempt_mana_spent` + deck hold)
          │  - Postcondition verification, retry & per-turn blacklist
          │  - Humanized Bezier mouse, macOS Quartz drag, 16:9 letterbox, Vision OCR
          ▼
  macOS / Hearthstone client

Neither side reaches into the other's internals:
- The Operation Layer NEVER imports `hearthpilot`, PyTorch, or `.NET` code.
- The Decision Layer NEVER touches Quartz, screen coordinates, UI timings, or click hotfixes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable

from hpc_operator.core.adapters.legacy.actions import ActionExecutionResult
from hpc_operator.core.adapters.legacy.recommendation import (
    AdaptedAction,
    RecommendationAdapter,
    RecommendationStateError,
)
from hpc_operator.core.application.recommendation_flow import (
    FlowStepResult,
    FlowStepStatus,
    RecommendationFlow,
)
from hpc_operator.core.application.recommendation_ports import StrategyPlannerPort
from hpc_operator.core.domain.recommendation import (
    ActionKind,
    ProposedAction,
    SlotRef,
    ValidationResult,
)
from hpc_operator.actuator.flow.mulligan_flow import MulliganFlow, MulliganResult, MulliganStatus


@runtime_checkable
class DecisionEnginePort(StrategyPlannerPort, Protocol):
    """Contract any Logic / Inference Engine must implement to drive the Operation Layer.

    Extends Arriver's native `StrategyPlannerPort` with mulligan selection,
    live winrate reporting (for concede rules), game lifecycle reset, and hot
    checkpoint reloading so upstream model updates require zero Operation Layer edits.
    """

    def plan(
        self, state: Any, cost: int, stopped: Optional[Callable[[], bool]] = None
    ) -> tuple[list[ProposedAction], Optional[float]]:
        """Return ordered `ProposedAction` steps and optional score/win-rate."""

    def choose_mulligan(self, state: Any) -> list[int]:
        """Return 0-based replaceable starting hand indices (never including Coin)."""

    def describe(self, action: ProposedAction) -> str:
        """Return concise human-readable Chinese description for UI/logs."""

    def identity_key(self, state: Any, action: ProposedAction) -> tuple:
        """Return stable action identity for failure suppression / blacklisting."""

    def win_prob_percent(self) -> Optional[float]:
        """Return latest estimated win probability in [0.0, 100.0], or None."""

    def reset_game(self) -> None:
        """Reset per-match state when a new match begins."""

    def engine_info(self) -> dict[str, Any]:
        """Return diagnostic metadata (engine name, checkpoint path, device, ready)."""

    def reload_checkpoint(self, checkpoint_path: str | Path | None = None) -> dict[str, Any]:
        """Hot-swap model weights without recreating the Operation Layer."""


@dataclass(frozen=True)
class OperationOutcome:
    """Result of adapting and executing one `ProposedAction` through the Operation Layer."""

    accepted: bool
    executed: bool
    message: str
    adapted: Optional[AdaptedAction] = None
    execution: Optional[ActionExecutionResult] = None
    error_code: Optional[str] = None


class OperationLayer:
    """High-level facade over HSLegendArriver's hotfix-hardened macOS operation chassis.

    Can be driven directly in live gameplay, offline replay tests, or by any
    external decision engine implementing `DecisionEnginePort`.
    """

    def __init__(
        self,
        *,
        click_module: Any = None,
        adapter: Optional[RecommendationAdapter] = None,
        controller: Any = None,
        sleep_func: Optional[Callable[[float], None]] = None,
        stop_event: Any = None,
        output_func: Callable[[str], None] = print,
    ) -> None:
        from hpc_operator.actuator.manual_controller import ClickExecutor, ManualController

        self._adapter = adapter or RecommendationAdapter()
        if controller is None:
            executor = ClickExecutor(
                click_module=click_module,
                sleep_func=sleep_func,
                stop_event=stop_event,
            )
            controller = ManualController(output_func=output_func, executor=executor)
        self._controller = controller
        self._output = output_func

    @property
    def adapter(self) -> RecommendationAdapter:
        return self._adapter

    @property
    def controller(self) -> Any:
        return self._controller

    def adapt_action(self, proposed: ProposedAction, state: Any) -> AdaptedAction:
        """Translate a pure `ProposedAction` into an identity-bound `AdaptedAction`
        applying every Arriver card/UI hotfix (Old God, Choose One, Rewind, Location, etc.)."""
        return self._adapter(proposed, state)

    def execute_proposed(self, proposed: ProposedAction, state: Any) -> OperationOutcome:
        """Adapt and physically execute a single `ProposedAction` against `state`."""
        try:
            adapted = self._adapter(proposed, state)
        except RecommendationStateError as exc:
            return OperationOutcome(
                accepted=False,
                executed=False,
                message=f"操作层适配拒绝：{exc}",
                error_code=str(exc),
            )
        result = self._controller.execute(adapted.manual_action, state)
        return OperationOutcome(
            accepted=True,
            executed=bool(getattr(result, "executed", False)),
            message=str(getattr(result, "message", "") or ""),
            adapted=adapted,
            execution=result,
            error_code=None if getattr(result, "executed", False) else "execution_failed",
        )

    def execute_mulligan(
        self,
        replace_indices: Sequence[int],
        state_supplier: Callable[[], Any],
        *,
        stopped: Callable[[], bool] = lambda: False,
        confirm_ready: Optional[Callable[[], bool]] = None,
        first_delay: float = 0.0,
        retry_delay: float = 0.0,
    ) -> MulliganResult:
        """Execute a validated mulligan decision using Arriver's `MulliganFlow`."""
        slots = [int(i) for i in replace_indices]
        flow = MulliganFlow(
            executor=self._controller.executor.click,
            action_supplier=lambda: None,
            state_supplier=state_supplier,
            stopped=stopped,
            first_delay=first_delay,
            retry_delay=retry_delay,
            confirm_ready=confirm_ready,
            local_chooser=lambda _state: slots,
        )
        return flow.run_local()

    def create_mulligan_flow(
        self,
        engine: DecisionEnginePort,
        *,
        state_supplier: Callable[[], Any],
        action_context: Any = None,
        stopped: Callable[[], bool] = lambda: False,
        sleep: Optional[Callable[[float], None]] = None,
        first_delay: float = 0.0,
        retry_delay: float = 0.0,
        confirm_ready: Optional[Callable[[], bool]] = None,
    ) -> MulliganFlow:
        """Build a `MulliganFlow` wired to any `DecisionEnginePort`."""
        kwargs: dict[str, Any] = {
            "executor": self._controller.executor.click,
            "action_supplier": lambda: None,
            "state_supplier": state_supplier,
            "action_context": action_context,
            "stopped": stopped,
            "first_delay": first_delay,
            "retry_delay": retry_delay,
            "confirm_ready": confirm_ready,
            "local_chooser": engine.choose_mulligan,
        }
        if sleep is not None:
            kwargs["sleep"] = sleep
        return MulliganFlow(**kwargs)

    def create_turn_flow(
        self,
        engine: DecisionEnginePort,
        *,
        state_supplier: Callable[[], tuple[Any, int]],
        stopped: Callable[[], bool] = lambda: False,
        post_action_delay: float = 0.0,
        post_action_pause: Any = None,
        pending_timeout: float = 5.0,
        max_pending_retries: int = 2,
        draw_extra_delay_per_card: float = 0.0,
        hand_animation_delay: Any = None,
        turn_ready_probe: Any = None,
        sleep: Optional[Callable[[float], None]] = None,
    ) -> RecommendationFlow:
        """Build a `RecommendationFlow` in pure decoupled local-engine mode (no box OCR)."""
        kwargs: dict[str, Any] = {
            "capture": None,
            "reader": None,
            "parser": None,
            "state_supplier": state_supplier,
            "adapter": self._adapter,
            "validator": None,
            "controller": self._controller,
            "stopped": stopped,
            "post_action_delay": post_action_delay,
            "post_action_pause": post_action_pause,
            "pending_timeout": pending_timeout,
            "max_pending_retries": max_pending_retries,
            "draw_extra_delay_per_card": draw_extra_delay_per_card,
            "hand_animation_delay": hand_animation_delay,
            "planner": engine,
            "box_ai": False,
        }
        del turn_ready_probe
        if sleep is not None:
            kwargs["sleep"] = sleep
        return RecommendationFlow(**kwargs)

    @staticmethod
    def capture_client_frame():
        """Capture Hearthstone's logical 16:9 board frame and its `DisplayMapping`."""
        from hpc_operator.actuator import battle_entry

        return battle_entry.capture_client_frame()

    @staticmethod
    def detect_assemble_panel(frame: Any = None) -> bool:
        """Detect the 2x2 Assemble modal via macOS Apple Vision OCR."""
        import sys
        if sys.platform != "darwin":
            return False
        if frame is None:
            frame, _ = OperationLayer.capture_client_frame()
        if frame is None:
            return False
        from hpc_operator.core.adapters.platform.macos import detect_assemble_panel_macos
        return detect_assemble_panel_macos(frame)

    @staticmethod
    def platform_status() -> dict[str, Any]:
        """Snapshot of window geometry, permissions, and OCR backend."""
        from hpc_operator.viewport import display_mapping

        from hpc_operator.viewport import get_screen

        from hpc_operator.core.adapters.platform.macos import check_permissions, is_macos

        hwnd = int(get_screen.get_HS_hwnd() or 0)
        mapping = display_mapping.display_mapping(hwnd) if hwnd else None
        return {
            "macos": is_macos(),
            "permissions": check_permissions(),
            "hearthstone_hwnd": hwnd,
            "mapping": display_mapping.mapping_info(mapping),
        }


__all__ = [
    "ActionExecutionResult",
    "ActionKind",
    "AdaptedAction",
    "DecisionEnginePort",
    "FlowStepResult",
    "FlowStepStatus",
    "MulliganFlow",
    "MulliganResult",
    "MulliganStatus",
    "OperationLayer",
    "OperationOutcome",
    "ProposedAction",
    "RecommendationAdapter",
    "RecommendationFlow",
    "RecommendationStateError",
    "SlotRef",
    "StrategyPlannerPort",
    "ValidationResult",
]
