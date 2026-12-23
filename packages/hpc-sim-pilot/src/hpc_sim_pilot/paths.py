"""Workspace, HearthPilot submodule, and dotnet SDK path resolvers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


def resolve_workspace_roots() -> tuple[Path, Path, Path]:
    """Return `(PROJECT_ROOT, RUNTIME_ROOT, DEFAULT_PILOT_ROOT)`.

    Works identically across:
    - Development monorepo (`packages/hpc-sim-pilot/vendor/HearthPilot`)
    - Packaged Electron `runtime-workspace`
    - Standalone installs via `HPC_PROJECT_ROOT` / `HPC_PILOT_DIR`
    """
    env_proj = os.environ.get("HPC_PROJECT_ROOT", "").strip()
    project_root: Optional[Path] = Path(env_proj).expanduser().resolve() if env_proj else None

    if project_root is None:
        here = Path(__file__).resolve()
        for parent in here.parents:
            if (parent / "packages" / "hpc-sim-pilot").is_dir():
                project_root = parent
                break
            if (parent / "HearthPilot").is_dir() or (parent / "desktop").is_dir():
                project_root = parent
                break
    if project_root is None:
        project_root = Path.cwd().resolve()

    env_home = os.environ.get("HPC_HOME", "").strip()
    runtime_root = Path(env_home).expanduser().resolve() if env_home else project_root

    env_pilot = os.environ.get("HPC_PILOT_DIR", "").strip()
    vendor_pilot = project_root / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot"
    pkg_vendor_pilot = _PACKAGE_ROOT / "vendor" / "HearthPilot"
    if env_pilot:
        pilot_root = Path(env_pilot).expanduser().resolve()
    elif vendor_pilot.is_dir():
        pilot_root = vendor_pilot
    elif pkg_vendor_pilot.is_dir():
        pilot_root = pkg_vendor_pilot
    elif (project_root / "HearthPilot").is_dir():
        pilot_root = project_root / "HearthPilot"
    elif (project_root / "hearthpilot").is_dir():
        pilot_root = project_root / "hearthpilot"
    else:
        pilot_root = vendor_pilot

    return project_root, runtime_root, pilot_root


def resolve_dotnet_cli() -> Optional[str]:
    """Locate the `dotnet` CLI across PATH, DOTNET_ROOT, and `~/.dotnet`."""
    if runtime := os.getenv("HPC_RUNTIME"):
        cli = Path(runtime) / "dotnet" / ("dotnet.exe" if os.name == "nt" else "dotnet")
        return str(cli) if cli.is_file() else None
    found = shutil.which("dotnet")
    if found:
        return found
    candidates: list[Path] = []
    dotnet_root = os.environ.get("DOTNET_ROOT", "").strip()
    if dotnet_root:
        candidates.append(Path(dotnet_root) / ("dotnet.exe" if os.name == "nt" else "dotnet"))
    candidates.append(Path.home() / ".dotnet" / ("dotnet.exe" if os.name == "nt" else "dotnet"))
    candidates.append(Path("/usr/local/share/dotnet/dotnet"))
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None
