"""Safe cross-session retention & cleanup for HearthPilot-Client logs and historical Hearthstone sessions.

Design invariants:
- Never touch the active app session (nor any file/directory modified within the recent grace window).
- Never touch the newest Hearthstone session directory (which Hearthstone.exe may be actively writing).
- Only delete explicitly allow-listed log artifacts (runtime JSONL, battle logs, incident dumps, feedback zips,
  and strictly validated `Hearthstone_YYYY_MM_DD_HH_MM_SS` session folders).
- Ignore OS file-lock / permission errors so locked Windows files never break cleanup or startup.
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

from .power_log import list_session_dirs

DEFAULT_APP_LOG_MAX_AGE_DAYS: float = 7.0
DEFAULT_APP_LOG_MAX_TOTAL_BYTES: int = 150 * 1024 * 1024  # 150 MB across app logs/
DEFAULT_APP_LOG_KEEP_RECENT: int = 5
DEFAULT_APP_ACTIVE_GRACE_SECONDS: float = 600.0  # 10 min

DEFAULT_HS_KEEP_RECENT_SESSIONS: int = 3
DEFAULT_HS_MAX_SESSIONS: int = 5
DEFAULT_HS_MAX_AGE_DAYS: float = 7.0
DEFAULT_HS_MAX_TOTAL_BYTES: int = 300 * 1024 * 1024  # 300 MB across *historical* Hearthstone sessions
DEFAULT_HS_ACTIVE_GRACE_SECONDS: float = 1800.0  # 30 min


@dataclass
class _CleanupUnit:
    kind: str  # "file" | "dir"
    category: str
    path: Path
    mtime: float
    size: int
    protected: bool = False


def _dir_stats(path: Path) -> tuple[int, float]:
    """Return `(total_bytes, newest_mtime)` for a directory tree, tolerating OS errors."""
    total = 0
    newest = 0.0
    try:
        newest = max(newest, path.stat().st_mtime)
    except OSError:
        pass
    try:
        for root, _dirs, files in os.walk(path):
            root_p = Path(root)
            for fname in files:
                fp = root_p / fname
                try:
                    st = fp.stat()
                    total += st.st_size
                    if st.st_mtime > newest:
                        newest = st.st_mtime
                except OSError:
                    continue
    except OSError:
        pass
    return total, newest


def _safe_remove_unit(unit: _CleanupUnit) -> tuple[bool, int, int]:
    """Delete a file or directory tree safely; returns `(ok, removed_files, removed_dirs)`."""
    try:
        if unit.kind == "dir":
            shutil.rmtree(unit.path)
            return True, 0, 1
        unit.path.unlink()
        return True, 1, 0
    except FileNotFoundError:
        return False, 0, 0
    except OSError:
        return False, 0, 0


def _collect_app_log_units(
    log_dir: Path,
    *,
    active_session: str,
    now_ts: float,
    active_grace_seconds: float,
) -> list[_CleanupUnit]:
    units: list[_CleanupUnit] = []
    if not log_dir.is_dir():
        return units

    def _is_recent(mtime: float) -> bool:
        return (now_ts - mtime) < active_grace_seconds

    # 1) Battle log files directly under logs/: 对战日志_*.jsonl / 对战日志_*.txt
    try:
        for entry in log_dir.iterdir():
            if not entry.is_file():
                continue
            name = entry.name
            if not name.startswith("对战日志_") or not (name.endswith(".jsonl") or name.endswith(".txt")):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            protected = bool((active_session and active_session in name) or _is_recent(st.st_mtime))
            units.append(_CleanupUnit("file", "battle", entry, st.st_mtime, st.st_size, protected=protected))
    except OSError:
        pass

    # 2) Structured runtime JSONL & crash files under logs/runtime/
    runtime_dir = log_dir / "runtime"
    if runtime_dir.is_dir():
        try:
            for entry in runtime_dir.iterdir():
                if not entry.is_file():
                    continue
                name = entry.name
                is_runtime_file = (
                    ".jsonl" in name
                    or name.endswith(".crash.txt")
                    or name.endswith(".log")
                )
                if not is_runtime_file:
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                protected = bool((active_session and name.startswith(active_session)) or _is_recent(st.st_mtime))
                units.append(_CleanupUnit("file", "runtime", entry, st.st_mtime, st.st_size, protected=protected))
        except OSError:
            pass

    # 3) Per-session incident dumps under logs/incidents/<session>/
    incidents_dir = log_dir / "incidents"
    if incidents_dir.is_dir():
        try:
            for entry in incidents_dir.iterdir():
                if not entry.is_dir():
                    continue
                size, newest = _dir_stats(entry)
                protected = bool((active_session and entry.name == active_session) or _is_recent(newest))
                units.append(_CleanupUnit("dir", "incidents", entry, newest, size, protected=protected))
        except OSError:
            pass

    # 4) Exported diagnostic bundles under logs/反馈包/*.zip
    bundle_dir = log_dir / "反馈包"
    if bundle_dir.is_dir():
        try:
            for entry in bundle_dir.iterdir():
                if not entry.is_file() or not entry.name.lower().endswith(".zip"):
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                units.append(_CleanupUnit("file", "bundle", entry, st.st_mtime, st.st_size, protected=_is_recent(st.st_mtime)))
        except OSError:
            pass

    return units


def cleanup_app_logs(
    log_dir: Union[str, Path],
    *,
    active_session: Optional[str] = None,
    max_age_days: float = DEFAULT_APP_LOG_MAX_AGE_DAYS,
    max_total_bytes: int = DEFAULT_APP_LOG_MAX_TOTAL_BYTES,
    keep_recent_per_category: int = DEFAULT_APP_LOG_KEEP_RECENT,
    active_grace_seconds: float = DEFAULT_APP_ACTIVE_GRACE_SECONDS,
    now: Optional[float] = None,
) -> dict[str, int]:
    """Prune expired or oversized HearthPilot-Client historical logs under `log_dir` safely."""
    now_ts = time.time() if now is None else float(now)
    age_cutoff = now_ts - max(0.0, float(max_age_days)) * 86400.0
    byte_cap = max(0, int(max_total_bytes))
    keep_n = max(0, int(keep_recent_per_category))
    active_key = str(active_session or "").strip()

    units = _collect_app_log_units(
        Path(log_dir),
        active_session=active_key,
        now_ts=now_ts,
        active_grace_seconds=max(0.0, float(active_grace_seconds)),
    )
    if not units:
        return {"removed_files": 0, "removed_dirs": 0, "freed_bytes": 0}

    removed_files = 0
    removed_dirs = 0
    freed_bytes = 0
    kept: list[_CleanupUnit] = []

    # Protect the newest `keep_n` entries per category from age-only deletion (size cap still applies below).
    age_exempt: set[Path] = set()
    if keep_n > 0:
        by_cat: dict[str, list[_CleanupUnit]] = {}
        for u in units:
            by_cat.setdefault(u.category, []).append(u)
        for cat_units in by_cat.values():
            cat_units.sort(key=lambda item: item.mtime, reverse=True)
            for u in cat_units[:keep_n]:
                age_exempt.add(u.path)

    # Pass 1: Age-based cleanup
    for unit in sorted(units, key=lambda item: item.mtime):
        if unit.protected or unit.path in age_exempt or unit.mtime >= age_cutoff:
            kept.append(unit)
            continue
        ok, rf, rd = _safe_remove_unit(unit)
        if ok:
            removed_files += rf
            removed_dirs += rd
            freed_bytes += unit.size
        else:
            kept.append(unit)

    # Pass 2: Total size cap across all non-protected logs (oldest first)
    if byte_cap > 0:
        total_bytes = sum(u.size for u in kept)
        if total_bytes > byte_cap:
            for unit in sorted(kept, key=lambda item: item.mtime):
                if total_bytes <= byte_cap:
                    break
                if unit.protected:
                    continue
                ok, rf, rd = _safe_remove_unit(unit)
                if ok:
                    removed_files += rf
                    removed_dirs += rd
                    freed_bytes += unit.size
                    total_bytes = max(0, total_bytes - unit.size)

    return {
        "removed_files": removed_files,
        "removed_dirs": removed_dirs,
        "freed_bytes": freed_bytes,
    }


def cleanup_old_hearthstone_sessions(
    log_root: Union[str, Path],
    *,
    keep_recent: int = DEFAULT_HS_KEEP_RECENT_SESSIONS,
    max_sessions: int = DEFAULT_HS_MAX_SESSIONS,
    max_age_days: float = DEFAULT_HS_MAX_AGE_DAYS,
    max_total_bytes: int = DEFAULT_HS_MAX_TOTAL_BYTES,
    active_grace_seconds: float = DEFAULT_HS_ACTIVE_GRACE_SECONDS,
    now: Optional[float] = None,
) -> dict[str, int]:
    """Prune old non-active `Hearthstone_YYYY_MM_DD_HH_MM_SS` session directories.

    NEVER touches the newest session directory (index 0) or any directory modified within
    `active_grace_seconds`, and NEVER touches files/folders outside the exact timestamp pattern.
    """
    if not log_root:
        return {"removed_dirs": 0, "freed_bytes": 0}
    sessions = list_session_dirs(log_root)
    if len(sessions) <= 1:
        return {"removed_dirs": 0, "freed_bytes": 0}

    now_ts = time.time() if now is None else float(now)
    age_cutoff = now_ts - max(0.0, float(max_age_days)) * 86400.0
    grace = max(0.0, float(active_grace_seconds))
    keep_min = max(1, int(keep_recent))
    keep_max = max(keep_min, int(max_sessions))
    byte_cap = max(0, int(max_total_bytes))

    # Index 0 is ALWAYS the active/newest session directory — strictly off-limits.
    historical: list[tuple[int, _CleanupUnit]] = []
    for idx, (_ts, sess_dir) in enumerate(sessions[1:], start=1):
        size, newest = _dir_stats(sess_dir)
        protected = (now_ts - newest) < grace
        historical.append(
            (idx, _CleanupUnit("dir", "hs_session", sess_dir, newest, size, protected=protected))
        )

    removed_dirs = 0
    freed_bytes = 0
    survivors: list[_CleanupUnit] = []

    # Pass 1: Remove historical sessions exceeding max_sessions OR (beyond keep_min and older than max_age_days)
    for idx, unit in historical:
        should_remove = (idx >= keep_max) or (idx >= keep_min and unit.mtime < age_cutoff)
        if unit.protected or not should_remove:
            survivors.append(unit)
            continue
        ok, _rf, rd = _safe_remove_unit(unit)
        if ok:
            removed_dirs += rd
            freed_bytes += unit.size
        else:
            survivors.append(unit)

    # Pass 2: Enforce total byte budget across historical sessions (oldest first)
    if byte_cap > 0:
        hist_bytes = sum(u.size for u in survivors)
        if hist_bytes > byte_cap:
            for unit in sorted(survivors, key=lambda item: item.mtime):
                if hist_bytes <= byte_cap:
                    break
                if unit.protected:
                    continue
                ok, _rf, rd = _safe_remove_unit(unit)
                if ok:
                    removed_dirs += rd
                    freed_bytes += unit.size
                    hist_bytes = max(0, hist_bytes - unit.size)

    return {"removed_dirs": removed_dirs, "freed_bytes": freed_bytes}


def run_log_retention(
    app_log_dir: Union[str, Path],
    hs_log_root: Optional[Union[str, Path]] = None,
    *,
    active_session: Optional[str] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Run both app-log and old Hearthstone session retention and return combined stats."""
    app_res = cleanup_app_logs(app_log_dir, active_session=active_session, now=now)
    hs_res = (
        cleanup_old_hearthstone_sessions(hs_log_root, now=now)
        if hs_log_root
        else {"removed_dirs": 0, "freed_bytes": 0}
    )
    return {
        "app": app_res,
        "hearthstone": hs_res,
        "total_freed_bytes": int(app_res["freed_bytes"]) + int(hs_res["freed_bytes"]),
        "total_removed_items": (
            int(app_res["removed_files"])
            + int(app_res["removed_dirs"])
            + int(hs_res["removed_dirs"])
        ),
    }


__all__ = [
    "cleanup_app_logs",
    "cleanup_old_hearthstone_sessions",
    "run_log_retention",
]
