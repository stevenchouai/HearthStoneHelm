# -*- coding: utf-8 -*-
"""Unified event builder, 120s/3000-entry flight recorder, and non-blocking rotating JSONL writer."""

from __future__ import annotations

import atexit
import json
import os
import queue
import threading
import time

_REAL_THREAD_CLS = threading.Thread
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import codes as diag_codes


def iso_timestamp(ts: Optional[float] = None) -> str:
    now = time.time() if ts is None else float(ts)
    try:
        return datetime.fromtimestamp(now, tz=timezone.utc).astimezone().isoformat(timespec="milliseconds")
    except (OSError, ValueError, OverflowError):
        return datetime.now(tz=timezone.utc).astimezone().isoformat(timespec="milliseconds")


def make_event(
    lvl: str,
    tag: str,
    logger_name: str,
    msg: str,
    *,
    kind: str = "log",
    code: str = "",
    fp: str = "",
    src: str = "",
    attrs: Optional[dict[str, Any]] = None,
    exc: Optional[dict[str, Any]] = None,
    ctx: Optional[dict[str, Any]] = None,
    ts: Optional[float] = None,
    thread_name: Optional[str] = None,
) -> dict[str, Any]:
    now = time.time() if ts is None else float(ts)
    c = ctx or {}
    clean_msg = diag_codes.strip_prefixes(msg) or str(msg or "").strip()
    exc_type = str((exc or {}).get("type") or "")
    stack_text = str((exc or {}).get("stack") or "")
    resolved_fp = fp or (
        diag_codes.compute_fingerprint(
            code=code, exc_type=exc_type, stack_text=stack_text, msg=clean_msg, src=src
        )
        if lvl in ("WARN", "WARNING", "ERROR", "CRITICAL")
        else ""
    )
    event: dict[str, Any] = {
        "ts": iso_timestamp(now),
        "t": round(now, 3),
        "kind": kind,
        "lvl": str(lvl or "INFO").upper(),
        "tag": str(tag or "SYS"),
        "logger": str(logger_name or "root"),
        "msg": clean_msg,
        "code": str(code or ""),
        "fp": resolved_fp,
        "src": str(src or ""),
        "thread": thread_name or threading.current_thread().name,
        "session": c.get("session"),
        "game": c.get("game"),
        "turn": c.get("turn"),
        "phase": c.get("phase") or "",
        "instruction": c.get("instruction") or "",
    }
    if attrs:
        event["attrs"] = dict(attrs)
    if exc:
        event["exc"] = dict(exc)
    return event


class FlightRecorder:
    """In-memory ring buffer retaining recent DEBUG+ events (default 3000 items / 120s)."""

    def __init__(self, maxlen: int = 3000) -> None:
        self._lock = threading.Lock()
        self._buf: deque[dict[str, Any]] = deque(maxlen=max(1, int(maxlen)))

    def append(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._buf.append(event)

    def snapshot(
        self, window_seconds: float = 120.0, now: Optional[float] = None
    ) -> list[dict[str, Any]]:
        cutoff = (time.time() if now is None else float(now)) - max(0.0, float(window_seconds))
        with self._lock:
            if window_seconds <= 0:
                return [dict(e) for e in self._buf]
            return [dict(e) for e in self._buf if float(e.get("t") or 0.0) >= cutoff]

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()


class RuntimeJsonlWriter:
    """Non-blocking background JSONL writer with 10 MB size rotation and atexit drain."""

    def __init__(
        self,
        runtime_dir: Path,
        *,
        max_bytes: int = 10 * 1024 * 1024,
        backup_count: int = 5,
        queue_size: int = 10000,
    ) -> None:
        self.runtime_dir = Path(runtime_dir)
        self.max_bytes = max(1024, int(max_bytes))
        self.backup_count = max(1, int(backup_count))
        self._queue: queue.Queue = queue.Queue(maxsize=max(100, int(queue_size)))
        self._lock = threading.Lock()
        self._session: Optional[str] = None
        self._path: Optional[Path] = None
        self._fh = None
        self._bytes_written = 0
        self._dropped = 0
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._atexit_registered = False

    def start(self, session_id: str) -> Path:
        with self._lock:
            self._close_fh_locked()
            self._session = str(session_id)
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            self._path = self.runtime_dir / f"{self._session}.jsonl"
            self._bytes_written = self._path.stat().st_size if self._path.exists() else 0
            self._ensure_worker_locked()
            return self._path

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = _REAL_THREAD_CLS(
            target=self._run, name="diag-jsonl-writer", daemon=True
        )
        self._worker.start()
        if not self._atexit_registered:
            atexit.register(self.close)
            self._atexit_registered = True

    def write(self, event: dict[str, Any]) -> None:
        if self._session is None:
            return
        try:
            self._queue.put_nowait(("event", event))
        except queue.Full:
            self._dropped += 1

    def flush(self, timeout: float = 2.0) -> bool:
        if self._worker is None or not self._worker.is_alive():
            return True
        ev = threading.Event()
        try:
            self._queue.put(("flush", ev), timeout=max(0.1, timeout))
        except queue.Full:
            return False
        return ev.wait(timeout=max(0.1, timeout))

    def close(self) -> None:
        self.flush(timeout=1.5)
        self._stop.set()
        try:
            self._queue.put_nowait(("stop", None))
        except queue.Full:
            pass
        worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.5)
        with self._lock:
            self._close_fh_locked()

    def dropped_count(self) -> int:
        return self._dropped

    def session_files(self, session_id: str) -> list[Path]:
        """Return all JSONL files for ``session_id`` ordered oldest backup -> current."""
        base = self.runtime_dir / f"{session_id}.jsonl"
        files: list[Path] = []
        for idx in range(self.backup_count, 0, -1):
            cand = self.runtime_dir / f"{session_id}.jsonl.{idx}"
            if cand.is_file():
                files.append(cand)
        if base.is_file():
            files.append(base)
        return files

    def _close_fh_locked(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def _rotate_locked(self) -> None:
        if self._path is None or self._session is None:
            return
        self._close_fh_locked()
        for idx in range(self.backup_count - 1, 0, -1):
            src = self.runtime_dir / f"{self._session}.jsonl.{idx}"
            dst = self.runtime_dir / f"{self._session}.jsonl.{idx + 1}"
            if src.exists():
                try:
                    os.replace(src, dst)
                except OSError:
                    pass
        if self._path.exists():
            try:
                os.replace(self._path, self.runtime_dir / f"{self._session}.jsonl.1")
            except OSError:
                pass
        self._bytes_written = 0

    def _write_line(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        encoded_len = len(line.encode("utf-8"))
        with self._lock:
            if self._path is None:
                return
            if self._bytes_written + encoded_len > self.max_bytes and self._bytes_written > 0:
                self._rotate_locked()
            if self._fh is None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._fh = open(self._path, "a", encoding="utf-8", buffering=32768)
            self._fh.write(line)
            self._bytes_written += encoded_len
            if event.get("lvl") in ("WARN", "ERROR", "CRITICAL") or event.get("kind") in (
                "run_start",
                "run_end",
            ):
                self._fh.flush()

    def _run(self) -> None:  # pragma: no cover - background thread
        while True:
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                with self._lock:
                    if self._fh is not None:
                        try:
                            self._fh.flush()
                        except OSError:
                            pass
                if self._stop.is_set():
                    break
                continue
            kind, payload = item
            if kind == "stop":
                break
            if kind == "flush":
                with self._lock:
                    if self._fh is not None:
                        try:
                            self._fh.flush()
                        except OSError:
                            pass
                payload.set()
                continue
            if kind == "event":
                try:
                    self._write_line(payload)
                except Exception:
                    pass


def read_session_events(runtime_dir: Path, session_id: str, backup_count: int = 5) -> list[dict[str, Any]]:
    """Read all persisted JSONL events for ``session_id`` from disk."""
    writer = RuntimeJsonlWriter(runtime_dir, backup_count=backup_count)
    events: list[dict[str, Any]] = []
    for path in writer.session_files(session_id):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
    return events


def find_unclean_previous_session(
    runtime_dir: Path, current_session: Optional[str] = None
) -> Optional[dict[str, Any]]:
    """Return metadata if the latest prior session in ``runtime_dir`` lacks ``run_end``."""
    rdir = Path(runtime_dir)
    if not rdir.is_dir():
        return None
    candidates = sorted(
        (
            p
            for p in rdir.glob("*.jsonl")
            if current_session is None or p.stem != current_session
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return None
    latest = candidates[0]
    session_id = latest.stem
    has_start = False
    has_end = False
    started_at = ""
    try:
        with open(latest, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("kind") == "run_start":
                    has_start = True
                    started_at = str(obj.get("ts") or "")
                elif obj.get("kind") == "run_end":
                    has_end = True
    except OSError:
        return None
    crash_file = rdir / f"{session_id}.crash.txt"
    has_crash = crash_file.is_file() and crash_file.stat().st_size > 0
    if (has_start and not has_end) or has_crash:
        return {
            "session": session_id,
            "jsonl": str(latest),
            "crash_file": str(crash_file) if has_crash else None,
            "started_at": started_at,
        }
    return None
