# -*- coding: utf-8 -*-
"""Global exception hooks (sys, threading, unraisable, faulthandler) and swallow()."""

from __future__ import annotations

import contextlib
import faulthandler
import sys
import threading
import traceback
from pathlib import Path
from typing import Callable, Iterator, Optional

_LOCK = threading.Lock()
_INSTALLED = False
_CRASH_FH = None
_ACTIVE_HANDLER: Optional[Callable[[str, str, BaseException, str], None]] = None


def set_exception_handler(
    handler: Optional[Callable[[str, str, BaseException, str], None]],
) -> None:
    """Register callback ``handler(code, level, exc, tb_text)`` for hooks & swallow()."""
    global _ACTIVE_HANDLER
    with _LOCK:
        _ACTIVE_HANDLER = handler


def install_global_hooks(
    crash_file: Optional[Path] = None,
    on_exception: Optional[Callable[[str, str, BaseException, str], None]] = None,
) -> None:
    """Install ``sys.excepthook``, ``threading.excepthook``, ``sys.unraisablehook``, and ``faulthandler``."""
    global _INSTALLED, _CRASH_FH
    with _LOCK:
        if on_exception is not None:
            _ACTIVE_HANDLER = on_exception
        if crash_file is not None:
            try:
                p = Path(crash_file)
                p.parent.mkdir(parents=True, exist_ok=True)
                if _CRASH_FH is not None:
                    try:
                        faulthandler.disable()
                        _CRASH_FH.close()
                    except Exception:
                        pass
                _CRASH_FH = open(p, "a", encoding="utf-8")
                faulthandler.enable(file=_CRASH_FH, all_threads=True)
            except Exception:
                pass
        if _INSTALLED:
            return
        orig_sys = sys.excepthook
        orig_threading = getattr(threading, "excepthook", None)
        orig_unraisable = getattr(sys, "unraisablehook", None)

        def _dispatch(code: str, level: str, exc: BaseException, tb_text: str) -> None:
            cb = _ACTIVE_HANDLER
            if cb is not None:
                try:
                    cb(code, level, exc, tb_text)
                except Exception:
                    pass

        def _sys_hook(exc_type, exc_value, exc_tb) -> None:
            tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            if exc_value is not None and not issubclass(exc_type, KeyboardInterrupt):
                _dispatch("runtime.unhandled_exception", "CRITICAL", exc_value, tb_text)
            if orig_sys is not None:
                orig_sys(exc_type, exc_value, exc_tb)

        def _thread_hook(args) -> None:
            tb_text = "".join(
                traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
            )
            if args.exc_value is not None and not issubclass(args.exc_type, SystemExit):
                _dispatch("runtime.unhandled_exception", "CRITICAL", args.exc_value, tb_text)
            if orig_threading is not None:
                orig_threading(args)

        def _unraisable_hook(args) -> None:
            tb_text = "".join(
                traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
            )
            if args.exc_value is not None:
                _dispatch("runtime.swallowed_exception", "WARN", args.exc_value, tb_text)
            if orig_unraisable is not None:
                orig_unraisable(args)

        sys.excepthook = _sys_hook
        if hasattr(threading, "excepthook"):
            threading.excepthook = _thread_hook
        if hasattr(sys, "unraisablehook"):
            sys.unraisablehook = _unraisable_hook
        _INSTALLED = True


@contextlib.contextmanager
def swallow(
    code: str = "runtime.swallowed_exception",
    *,
    level: str = "DEBUG",
    message: str = "",
    on_swallow: Optional[Callable[[str, str, BaseException, str], None]] = None,
) -> Iterator[None]:
    """Catch exceptions on non-fatal paths while recording structured diagnostics + traceback."""
    try:
        yield
    except Exception as exc:
        tb_text = traceback.format_exc()
        cb = on_swallow or _ACTIVE_HANDLER
        if cb is not None:
            try:
                cb(code, str(level or "DEBUG").upper(), exc, tb_text)
            except Exception:
                pass
        elif message:
            try:
                sys.stderr.write(f"[{level}] [{code}] {message}: {type(exc).__name__}: {exc}\n")
            except Exception:
                pass
