# -*- coding: utf-8 -*-
"""Unified stdlib-backed structured logging, buffered runtime log IO, and context tags.

Design goals:
  1. Single source of formatting: ``YYYY-MM-DD HH:MM:SS.mmm [LEVEL] [ctx] message``
  2. Context propagation via ``contextvars`` (``log_context(phase=..., turn=..., comp=...)``)
  3. Persistent buffered file writer for ``ui_log_last.txt`` (no open/close per line)
  4. Fast byte-level log trimming (no full-file UTF-8 decode on trim)
  5. Complete exception & traceback capture so stack traces never vanish to uncaptured stderr
"""

from __future__ import annotations

import atexit
import contextlib
import contextvars
import logging
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable

SYS_LEVEL = 25
logging.addLevelName(SYS_LEVEL, "SYS")
logging.addLevelName(logging.WARNING, "WARN")

_PHASE_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("hs_log_phase", default="")
_TURN_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("hs_log_turn", default="")
_COMP_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("hs_log_comp", default="")
_CTX_DEPTH = 0

_LEVEL_MAP = {
    "ERROR": logging.ERROR,
    "WARN": logging.WARNING,
    "WARNING": logging.WARNING,
    "SYS": SYS_LEVEL,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
}


def current_context_tag() -> str:
    """Return compact ``[T3|COMBAT|RESIDENT]`` tag if any contextvar is set, else ``''``."""
    if _CTX_DEPTH == 0:
        return ""
    parts: list[str] = []
    turn = _TURN_CTX.get()
    phase = _PHASE_CTX.get()
    comp = _COMP_CTX.get()
    if turn:
        parts.append(f"T{turn}")
    if phase:
        parts.append(phase)
    if comp:
        parts.append(comp)
    return f"[{'|'.join(parts)}]" if parts else ""


@contextlib.contextmanager
def log_context(*, phase: str | None = None, turn: int | str | None = None, comp: str | None = None):
    """Attach structured context (turn/phase/component) to all logs in the current scope."""
    global _CTX_DEPTH
    tokens = []
    if phase is not None:
        tokens.append((_PHASE_CTX, _PHASE_CTX.set(str(phase))))
    if turn is not None:
        tokens.append((_TURN_CTX, _TURN_CTX.set(str(turn))))
    if comp is not None:
        tokens.append((_COMP_CTX, _COMP_CTX.set(str(comp))))
    _CTX_DEPTH += 1
    try:
        yield
    finally:
        _CTX_DEPTH -= 1
        for var, tok in reversed(tokens):
            var.reset(tok)


def format_log_line(level: str, msg: str, now: datetime | None = None) -> str:
    """Format a single structured log line with millisecond timestamp and optional context."""
    ts = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    ctx = current_context_tag()
    if ctx:
        return f"{ts} [{level}] {ctx} {msg}\n"
    return f"{ts} [{level}] {msg}\n"


def trim_runtime_log_bytes(
    path: Path,
    *,
    max_bytes: int,
    keep_bytes: int,
    keep_lines: int,
) -> bool:
    """Trim ``path`` to the last ``keep_lines`` lines using byte-level rsplit (atomic replace)."""
    try:
        size = path.stat().st_size
        if size <= max_bytes:
            return False
        with open(path, "rb") as fh:
            if size > keep_bytes:
                fh.seek(-keep_bytes, os.SEEK_END)
            tail = fh.read()
        lines = tail.splitlines(keepends=True)[-keep_lines:]
        payload = b"".join(lines)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "wb") as out:
            out.write(payload)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


class BufferedRuntimeFileWriter:
    """Thread-safe persistent buffered writer for ``ui_log_last.txt``.

    Eliminates per-line ``open()/close()`` syscalls while flushing immediately on
    ``WARN``/``ERROR`` or every ``flush_every`` lines / ``flush_interval_s`` seconds.
    """

    def __init__(
        self,
        *,
        max_bytes: int = 2 * 1024 * 1024,
        keep_bytes: int = 512 * 1024,
        keep_lines: int = 800,
        trim_interval_s: float = 15.0,
        flush_every: int = 64,
        flush_interval_s: float = 0.25,
    ) -> None:
        self._lock = threading.Lock()
        self._path: Path | None = None
        self._fh = None
        self._pending_lines = 0
        self._last_flush = 0.0
        self._last_trim = 0.0
        self.max_bytes = max_bytes
        self.keep_bytes = keep_bytes
        self.keep_lines = keep_lines
        self.trim_interval_s = trim_interval_s
        self.flush_every = flush_every
        self.flush_interval_s = flush_interval_s

    def _close_locked(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
                self._fh.close()
            except OSError:
                pass
            self._fh = None
            self._pending_lines = 0

    def _ensure_open_locked(self, path: Path):
        if self._fh is not None and self._path == path:
            return self._fh
        self._close_locked()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8", buffering=65536)
        self._path = path
        return self._fh

    def write(self, path: Path, level: str, msg: str, now: float | None = None) -> None:
        line = format_log_line(level, msg)
        urgent = level in ("ERROR", "WARN", "WARNING", "SYS")
        with self._lock:
            try:
                fh = self._ensure_open_locked(path)
                fh.write(line)
                self._pending_lines += 1
                if urgent or self._pending_lines >= self.flush_every:
                    fh.flush()
                    self._pending_lines = 0
            except OSError:
                self._close_locked()

    def flush(self) -> None:
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.flush()
                    self._pending_lines = 0
                    self._last_flush = time.time()
                except OSError:
                    self._close_locked()

    def close(self) -> None:
        with self._lock:
            self._close_locked()


_WRITER = BufferedRuntimeFileWriter()
atexit.register(_WRITER.close)


def write_runtime_log(path: Path, level: str, msg: str, now: float | None = None) -> None:
    _WRITER.write(path, level, msg, now=now)


def flush_runtime_log() -> None:
    _WRITER.flush()


def close_runtime_log() -> None:
    _WRITER.close()


class DuplicateSuppressor:
    """Collapse consecutive identical polling lines and report ``(×N)`` on change/flush."""

    def __init__(self, emit_fn: Callable[[str, str], None]) -> None:
        self._lock = threading.Lock()
        self._emit = emit_fn
        self._last_key: tuple[str, str] | None = None
        self._suppressed = 0

    def emit(self, level: str, msg: str, *, dedup: bool = True) -> None:
        if not dedup or level in ("ERROR", "WARN", "WARNING"):
            self.flush()
            self._emit(level, msg)
            return
        key = (level, msg)
        with self._lock:
            if self._last_key == key:
                self._suppressed += 1
                return
            prev = self._last_key
            count = self._suppressed
            self._last_key = key
            self._suppressed = 0
        if prev is not None and count > 0:
            self._emit(prev[0], f"{prev[1]} (×{count + 1})")
        self._emit(level, msg)

    def flush(self) -> None:
        with self._lock:
            prev = self._last_key
            count = self._suppressed
            self._last_key = None
            self._suppressed = 0
        if prev is not None and count > 0:
            self._emit(prev[0], f"{prev[1]} (×{count + 1})")


def get_logger(name: str = "hslegend") -> logging.Logger:
    """Return a configured stdlib logger under the ``hslegend`` hierarchy."""
    logger = logging.getLogger(name)
    if not logging.getLogger("hslegend").handlers:
        configure_logging()
    return logger


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    root = logging.getLogger("hslegend")
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter("%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s", "%H:%M:%S")
        )
        root.addHandler(handler)
    root.propagate = False
    return root


_LEADING_LOG_PREFIX_RE = re.compile(
    r"^\s*(?:\[\d{2}:\d{2}:\d{2}(?:\.\d{3})?\s+(?:SYS|INFO|WARN|WARNING|ERROR|DEBUG)\]"
    r"|\[(?:SYS|INFO|WARN|WARNING|ERROR|DEBUG)\])\s*"
)


def strip_log_prefixes(text: str) -> str:
    """Strip redundant leading ``[HH:MM:SS LEVEL]`` / ``[LEVEL]`` prefixes, preserving semantic tags."""
    out = str(text or "")
    while True:
        nxt = _LEADING_LOG_PREFIX_RE.sub("", out, count=1)
        if nxt == out:
            return out
        out = nxt


def format_exception_tail(exc: BaseException | None = None, max_frames: int = 3) -> str:
    """Return a compact ``file:line:func`` tail for the last ``max_frames`` traceback frames."""
    tb = exc.__traceback__ if exc is not None else sys.exc_info()[2]
    if tb is None:
        return ""
    frames = traceback.extract_tb(tb)
    if not frames:
        return ""
    tail = frames[-max(1, int(max_frames)):]
    return " -> ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in tail)


def log_exception(msg: str, exc: BaseException | None = None, *, emit_fn: Callable[[str, str], None] | None = None) -> str:
    """Format full traceback and route it to ``emit_fn`` (or stderr + logger) so nothing vanishes."""
    tb = traceback.format_exc() if exc is None else "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    tb = tb.rstrip()
    header = f"{msg}: {exc}" if exc is not None else msg
    if emit_fn is not None:
        emit_fn("ERROR", header)
        for line in tb.splitlines():
            if line.strip():
                emit_fn("ERROR", f"  {line}")
    else:
        logger = get_logger("hslegend.error")
        logger.error("%s\n%s", header, tb)
    return tb
