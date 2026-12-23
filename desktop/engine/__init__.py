"""Modular, portless Python desktop engine for HearthPilot-Client (Electron IPC <-> JSON-RPC stdio)."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure sibling workspace packages take precedence over any stale editable .pth entries
_DESKTOP_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _DESKTOP_DIR.parent
for _cand in (
    _DESKTOP_DIR,
    _REPO_ROOT / "packages" / "hshelm-protocol" / "src",
    _REPO_ROOT / "packages" / "hshelm-operator" / "src",
    _REPO_ROOT / "packages" / "hshelm-strategies" / "src",
    _REPO_ROOT / "packages" / "hshelm-sim-pilot" / "src",
):
    _s = str(_cand)
    if _cand.is_dir():
        if _s in sys.path:
            sys.path.remove(_s)
        sys.path.insert(0, _s)

from . import automation, plugins, resident, rpc_server, schedule, settings, state, system, training
from .rpc_server import dispatch_request

__all__ = [
    "automation",
    "dispatch_request",
    "plugins",
    "resident",
    "rpc_server",
    "schedule",
    "settings",
    "state",
    "system",
    "training",
]
