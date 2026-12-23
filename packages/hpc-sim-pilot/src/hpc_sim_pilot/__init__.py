"""Public exports for `hpc-sim-pilot` (real HearthPilot / FasterStone package)."""

from .dll_guard import (
    DllGuardStatus,
    check_and_rebuild_dotnet_project,
    check_and_rebuild_experiment_dll,
    compute_csharp_source_fingerprint,
)
from .hardware import HardwareProbeResult, probe_hardware_acceleration
from .paths import resolve_dotnet_cli, resolve_workspace_roots
from .sim_env import (
    HearthstoneSimEnv,
    ensure_sim_host_built,
    evaluate_paired,
    resolve_sim_host_paths,
    wilson_interval,
)
from .upstream_sync import resolve_upstream_paths, upstream_patch_status

__all__ = [
    "DllGuardStatus",
    "HardwareProbeResult",
    "HearthstoneSimEnv",
    "check_and_rebuild_dotnet_project",
    "check_and_rebuild_experiment_dll",
    "compute_csharp_source_fingerprint",
    "ensure_sim_host_built",
    "evaluate_paired",
    "probe_hardware_acceleration",
    "resolve_dotnet_cli",
    "resolve_sim_host_paths",
    "resolve_workspace_roots",
    "upstream_patch_status",
    "wilson_interval",
]
