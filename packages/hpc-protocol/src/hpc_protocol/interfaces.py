"""Abstract provider and environment interfaces for the HearthPilot-Client SDK."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, Optional

from .arena import DraftDecision, DraftObservation
from .models import DecisionTrace, GameAction, GameObservation


class ArenaDraftProvider(ABC):
    """Unified interface for Arena hero-pick, card-draft, legendary-package, and redraft engines."""

    provider_id: str = "arena_custom"

    def on_load(self) -> None:
        """Optional warmup hook when the Arena draft provider is mounted."""

    @abstractmethod
    def decide_draft(self, obs: DraftObservation) -> DraftDecision:
        """Evaluate `obs.candidates` (or deck cuts) and return a `DraftDecision`."""

    def close(self) -> None:
        """Optional resource cleanup hook."""


class StrategyProvider(ABC):
    """Unified interface for all built-in, neural, rule, HTTP, MCP, and external strategies."""

    provider_id: str = "custom"

    def on_load(self) -> None:
        """Optional initialization hook invoked once when the strategy is mounted."""

    def on_match_start(
        self,
        *,
        match_id: str = "",
        deck_name: str = "",
        deck_code: str = "",
        game_format: str = "STANDARD",
    ) -> None:
        """Optional hook called when a new match starts."""

    @abstractmethod
    def decide(self, obs: GameObservation) -> DecisionTrace:
        """Select a semantic `GameAction` wrapped in a `DecisionTrace` for `obs`."""

    def on_match_end(self, *, match_id: str = "", won: Optional[bool] = None) -> None:
        """Optional hook called when a match terminates."""

    def close(self) -> None:
        """Optional cleanup hook (release GPU memory, child processes, sockets)."""


class TrainerProvider(ABC):
    """Unified interface for training and paired-evaluation backends."""

    trainer_id: str = "custom"

    @abstractmethod
    def probe_environment(self) -> dict[str, Any]:
        """Inspect hardware (CUDA/MPS/CPU), runtime dependencies, and simulator readiness."""

    @abstractmethod
    def start_training(
        self,
        config: dict[str, Any],
        *,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        """Start a training job and return job metadata."""

    @abstractmethod
    def start_evaluation(
        self,
        config: dict[str, Any],
        *,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        """Start a paired evaluation job and return job metadata."""


class GameEnvPort(ABC):
    """Common Gym-style interface shared by `HearthstoneLiveEnv` and `HearthstoneSimEnv`."""

    @abstractmethod
    def reset(self, **kwargs: Any) -> GameObservation:
        """Reset or attach to a match and return the initial `GameObservation`."""

    @abstractmethod
    def step(self, action: GameAction) -> tuple[GameObservation, float, bool, dict[str, Any]]:
        """Apply one semantic `GameAction` and return `(obs, reward, done, info)`."""

    def close(self) -> None:
        """Release underlying OS or simulator resources."""
