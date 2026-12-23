"""Workspace and runtime path resolution for `hpc-strategies`."""

from __future__ import annotations

import os
from pathlib import Path


def resolve_project_root() -> Path:
    env_root = os.environ.get("HPC_PROJECT_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "packages" / "hpc-strategies").is_dir() or (parent / "desktop").is_dir():
            return parent
    return Path.cwd().resolve()


def resolve_runtime_root() -> Path:
    """Resolve the runtime working dir (`HPC_HOME` or project root)."""
    env_home = os.environ.get("HPC_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return resolve_project_root()
