# -*- coding: utf-8 -*-
"""Thread-safe global diagnostic context shared across automation, OCR, and UI threads."""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

_LOCK = threading.RLock()
_STATE: dict[str, Any] = {
    "session": None,
    "game": None,
    "turn": None,
    "phase": "",
    "instruction": "",
    "raw": [],
    "strategy": "",
    "box_mode": "",
}
_GAMES: dict[int, dict[str, Any]] = {}
_GAME_ORDER: list[int] = []


def reset(session: Optional[str] = None) -> None:
    """Reset context and game history for a new session."""
    with _LOCK:
        _STATE.update(
            {
                "session": session,
                "game": None,
                "turn": None,
                "phase": "",
                "instruction": "",
                "raw": [],
                "strategy": "",
                "box_mode": "",
            }
        )
        _GAMES.clear()
        _GAME_ORDER.clear()


def set(**kwargs: Any) -> dict[str, Any]:
    """Update one or more context fields atomically and return a snapshot."""
    with _LOCK:
        for key, value in kwargs.items():
            if key == "raw":
                _STATE["raw"] = list(value or ())
            else:
                _STATE[key] = value
        return get()


def get() -> dict[str, Any]:
    """Return a shallow copy of the current diagnostic context."""
    with _LOCK:
        snap = dict(_STATE)
        snap["raw"] = list(_STATE.get("raw") or ())
        return snap


def bind_session(session_id: Optional[str]) -> None:
    set(session=session_id)


def bind_game(game_num: Optional[int]) -> None:
    if game_num is None:
        return
    try:
        num = int(game_num)
    except (TypeError, ValueError):
        return
    with _LOCK:
        _STATE["game"] = num
        if num not in _GAMES:
            note_game_start(num)


def bind_turn(turn_num: Optional[int]) -> None:
    if turn_num is None:
        return
    try:
        num = int(turn_num)
    except (TypeError, ValueError):
        return
    if num >= 0:
        set(turn=num)


def bind_phase(phase: str) -> None:
    set(phase=str(phase or "").strip())


def bind_instruction(instruction: str, raw: Optional[list[str]] = None) -> None:
    with _LOCK:
        _STATE["instruction"] = str(instruction or "").strip()
        if raw is not None:
            _STATE["raw"] = list(raw)


def note_game_start(game_num: int, ts: Optional[float] = None) -> dict[str, Any]:
    now = time.time() if ts is None else float(ts)
    with _LOCK:
        num = int(game_num)
        rec = _GAMES.get(num)
        if rec is None:
            rec = {
                "game": num,
                "start_ts": now,
                "end_ts": None,
                "result": "",
                "turns": None,
                "opponent_class": "",
                "incident_count": 0,
            }
            _GAMES[num] = rec
            _GAME_ORDER.append(num)
            if len(_GAME_ORDER) > 500:
                oldest = _GAME_ORDER.pop(0)
                _GAMES.pop(oldest, None)
        return dict(rec)


def note_game_end(
    game_num: Optional[int] = None,
    *,
    result: str = "",
    turns: Optional[int] = None,
    opponent_class: str = "",
    incident_count: int = 0,
    ts: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    now = time.time() if ts is None else float(ts)
    with _LOCK:
        num = _STATE.get("game") if game_num is None else game_num
        if num is None:
            return None
        num = int(num)
        rec = _GAMES.get(num)
        if rec is None:
            rec = note_game_start(num, ts=now)
            rec = _GAMES[num]
        rec["end_ts"] = now
        if result:
            rec["result"] = str(result)
        if turns is not None:
            rec["turns"] = int(turns)
        elif _STATE.get("turn") is not None:
            rec["turns"] = _STATE.get("turn")
        if opponent_class:
            rec["opponent_class"] = str(opponent_class)
        rec["incident_count"] = max(int(rec.get("incident_count") or 0), int(incident_count))
        return dict(rec)


def increment_game_incident(game_num: Optional[int] = None) -> None:
    with _LOCK:
        num = _STATE.get("game") if game_num is None else game_num
        if num is None:
            return
        rec = _GAMES.get(int(num))
        if rec is not None:
            rec["incident_count"] = int(rec.get("incident_count") or 0) + 1


def games_snapshot() -> list[dict[str, Any]]:
    with _LOCK:
        return [dict(_GAMES[num]) for num in _GAME_ORDER if num in _GAMES]
