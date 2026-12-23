"""Idempotent `UPSTREAM.json` patch queue utilities for the `HearthPilot` submodule."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any


def _run_git(cwd: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def resolve_upstream_paths(repo_root: str | Path, target: str = "HearthPilot") -> tuple[Path, Path]:
    root = Path(repo_root).expanduser().resolve()
    cfg = root / "UPSTREAM.json"
    if cfg.is_file():
        raw = json.loads(cfg.read_text(encoding="utf-8"))
        entry = (raw.get("upstreams") or {}).get(target)
        if isinstance(entry, dict):
            return root / str(entry.get("dir") or target), root / str(
                entry.get("patches_dir") or f"patches/{target}"
            )
    return root / target, root / "patches" / target


def upstream_patch_status(repo_root: str | Path, target: str = "HearthPilot") -> dict[str, Any]:
    target_dir, patches_dir = resolve_upstream_paths(repo_root, target)
    if not target_dir.is_dir():
        return {"ok": False, "target": target, "error": f"Missing directory: {target_dir}"}
    head = _run_git(target_dir, ["rev-parse", "HEAD"]).stdout.strip()
    dirty = [
        ln for ln in _run_git(target_dir, ["status", "--porcelain"]).stdout.splitlines() if ln.strip()
    ]
    patches = sorted(p.name for p in patches_dir.glob("*.patch")) if patches_dir.is_dir() else []
    return {
        "ok": True,
        "target": target,
        "head": head,
        "dirty_files": dirty,
        "patches": patches,
    }
