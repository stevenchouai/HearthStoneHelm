"""Canonical `TrainerProvider` wrapping the real `HearthPilotTrainingService`."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from hpc_protocol import TrainerProvider

from .hardware import probe_hardware_acceleration
from .training_service import HearthPilotTrainingService, get_training_service


class HearthPilotTrainer(TrainerProvider):
    """Real `TrainerProvider` backed by `HearthPilotTrainingService` (PyTorch + Experiment.dll)."""

    trainer_id = "hearthpilot"

    def __init__(self, project_root: Optional[Path] = None) -> None:
        self._service = (
            HearthPilotTrainingService(project_root=project_root)
            if project_root is not None
            else get_training_service()
        )

    @property
    def service(self) -> HearthPilotTrainingService:
        return self._service

    def probe_environment(self) -> dict[str, Any]:
        env = self._service.probe_training_environment()
        env["hardware_probe"] = probe_hardware_acceleration().to_dict()
        return env

    def start_training(
        self,
        config: dict[str, Any],
        *,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        return self._service.start_training(config)

    def start_evaluation(
        self,
        config: dict[str, Any],
        *,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        return self._service.start_evaluation(config)
