"""Persistent cumulative battle statistics across Ctrl+Q stops and app restarts.

Stored atomically in `<runtime_dir>/cumulative_stats.json` alongside `ui_config.json`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Optional

from hpc_operator.paths import resolve_runtime_dir

DEFAULT_STATS_PATH = resolve_runtime_dir() / "cumulative_stats.json"
_LOCK = threading.RLock()


def _empty_stats() -> dict[str, Any]:
    return {
        "total_games": 0,
        "total_wins": 0,
        "total_concedes": 0,
        "updated_at": 0.0,
        "reset_at": 0.0,
    }


def _read_raw(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return _empty_stats()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _empty_stats()
        games = max(0, int(raw.get("total_games") or 0))
        wins = max(0, min(games, int(raw.get("total_wins") or 0)))
        concedes = max(0, int(raw.get("total_concedes") or 0))
        return {
            "total_games": games,
            "total_wins": wins,
            "total_concedes": concedes,
            "updated_at": float(raw.get("updated_at") or 0.0),
            "reset_at": float(raw.get("reset_at") or 0.0),
        }
    except Exception:
        return _empty_stats()


def _write_raw(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _format_snapshot(data: dict[str, Any]) -> dict[str, Any]:
    games = int(data["total_games"])
    wins = int(data["total_wins"])
    concedes = int(data["total_concedes"])
    win_rate = round(wins * 100.0 / games, 1) if games > 0 else 0.0
    return {
        "total_games": games,
        "total_wins": wins,
        "total_concede_count": concedes,
        "total_win_rate": win_rate,
        "updated_at": float(data.get("updated_at") or 0.0),
        "reset_at": float(data.get("reset_at") or 0.0),
    }


def load_stats(path: Optional[Path] = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_STATS_PATH
    with _LOCK:
        return _format_snapshot(_read_raw(target))


def record_game(won: bool, path: Optional[Path] = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_STATS_PATH
    with _LOCK:
        data = _read_raw(target)
        data["total_games"] += 1
        if won:
            data["total_wins"] += 1
        data["updated_at"] = time.time()
        try:
            _write_raw(target, data)
        except OSError:
            pass
        return _format_snapshot(data)


def record_concede(path: Optional[Path] = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_STATS_PATH
    with _LOCK:
        data = _read_raw(target)
        data["total_concedes"] += 1
        data["updated_at"] = time.time()
        try:
            _write_raw(target, data)
        except OSError:
            pass
        return _format_snapshot(data)


def reset_stats(path: Optional[Path] = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_STATS_PATH
    with _LOCK:
        now = time.time()
        data = {
            "total_games": 0,
            "total_wins": 0,
            "total_concedes": 0,
            "updated_at": now,
            "reset_at": now,
        }
        try:
            _write_raw(target, data)
        except OSError:
            pass
        return _format_snapshot(data)
