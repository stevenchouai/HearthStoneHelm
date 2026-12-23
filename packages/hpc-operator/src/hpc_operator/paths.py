"""Centralized workspace, runtime state, and bundled asset resolution for `hpc-operator`."""

from __future__ import annotations

import os
from pathlib import Path

_PACKAGE_DIR = Path(__file__).resolve().parent
_BUNDLED_ASSETS_DIR = _PACKAGE_DIR / "assets"


def resolve_project_root() -> Path:
    """Resolve the repository or packaged `runtime-workspace` root."""
    env_proj = os.environ.get("HPC_PROJECT_ROOT", "").strip()
    if env_proj:
        return Path(env_proj).expanduser().resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "desktop").is_dir() and (parent / "packages").is_dir():
            return parent
        if (parent / "packages" / "hpc-operator").is_dir():
            return parent
        if (parent / "pyproject.toml").is_file() and (parent / "packages").is_dir():
            return parent
    return Path.cwd().resolve()


def resolve_runtime_dir() -> Path:
    """Resolve the writable runtime state directory (`HPC_HOME` or workspace root)."""
    env_home = os.environ.get("HPC_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return resolve_project_root()


def resolve_assets_dir() -> Path:
    """Resolve bundled read-only operator assets (`cards.json`, `card_rules.json`, `ui_templates/`)."""
    return _BUNDLED_ASSETS_DIR


def resolve_cards_json_path() -> Path:
    """Resolve `cards.json`, preferring runtime override if present, else bundled package asset."""
    runtime_override = resolve_runtime_dir() / "cards.json"
    if runtime_override.is_file():
        return runtime_override
    return _BUNDLED_ASSETS_DIR / "cards.json"


def resolve_card_rules_path() -> Path:
    """Resolve `card_rules.json` from runtime override or bundled package asset."""
    runtime_override = resolve_runtime_dir() / "rules" / "card_rules.json"
    if runtime_override.is_file():
        return runtime_override
    return _BUNDLED_ASSETS_DIR / "card_rules.json"


def resolve_ui_templates_dir() -> Path:
    """Resolve UI template images directory (runtime override if populated, else bundled asset)."""
    runtime_override = resolve_runtime_dir() / "assets" / "ui_templates"
    if runtime_override.is_dir() and any(runtime_override.iterdir()):
        return runtime_override
    return _BUNDLED_ASSETS_DIR / "ui_templates"
