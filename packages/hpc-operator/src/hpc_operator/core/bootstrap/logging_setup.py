# -*- coding: utf-8 -*-
"""Composition root for the unified v3 diagnostics & logging runtime."""

from __future__ import annotations

import subprocess
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, Optional

from hpc_operator.core.adapters.diag import (
    bundle as diag_bundle,
    codes as diag_codes,
    context as diag_context,
    flight as diag_flight,
    github_reporter as diag_reporter,
    hooks as diag_hooks,
    incidents as diag_incidents,
    redact as diag_redact,
)


def _detect_git_commit(root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


class DiagnosticsRuntime:
    """Coordinates FlightRecorder, RuntimeJsonlWriter, IncidentAggregator, Redactor, and Reporter."""

    def __init__(self, root: Path, log_dir: Optional[Path] = None) -> None:
        self.root = Path(root)
        self.log_dir = Path(log_dir) if log_dir is not None else (self.root / "logs")
        self.runtime_dir = self.log_dir / "runtime"
        self.incidents_dir = self.log_dir / "incidents"
        self.bundle_dir = self.log_dir / "反馈包"
        self.ledger_path = self.log_dir / "diag" / "reported_fingerprints.json"

        self._lock = threading.RLock()
        self._session: Optional[str] = None
        self._app_label: str = "HSLegendArriver"
        self._commit: str = _detect_git_commit(self.root)
        self.flight = diag_flight.FlightRecorder(maxlen=3000)
        self.writer = diag_flight.RuntimeJsonlWriter(self.runtime_dir)
        self.dedup = diag_incidents.DisplayDeduplicator(window_seconds=5.0)
        self.redactor = diag_redact.Redactor(
            session_salt="init", extra_paths={"<REPO>": str(self.root)}
        )
        self.aggregator = diag_incidents.IncidentAggregator(
            self.incidents_dir,
            flight_recorder=self.flight,
            redactor=self.redactor,
        )
        self.ledger = diag_reporter.DedupLedger(self.ledger_path)

        self._env_provider: Optional[Callable[[], dict[str, Any]]] = None
        self._config_provider: Optional[Callable[[], tuple[dict[str, Any], dict[str, Any]]]] = None
        self._powerlog_provider: Optional[Callable[[], Optional[Path]]] = None
        self._capture_provider: Optional[Callable[[Path, str], Optional[str]]] = None
        self._in_turn_phases = ("我方出牌", "对手回合")

    def configure(
        self,
        *,
        app_label: Optional[str] = None,
        capture_provider: Optional[Callable[[Path, str], Optional[str]]] = None,
        env_provider: Optional[Callable[[], dict[str, Any]]] = None,
        config_provider: Optional[Callable[[], tuple[dict[str, Any], dict[str, Any]]]] = None,
        powerlog_provider: Optional[Callable[[], Optional[Path]]] = None,
        extra_paths: Optional[dict[str, str]] = None,
        install_hooks: bool = False,
    ) -> None:
        with self._lock:
            if app_label:
                self._app_label = app_label
            if capture_provider is not None:
                self._capture_provider = capture_provider
            if env_provider is not None:
                self._env_provider = env_provider
            if config_provider is not None:
                self._config_provider = config_provider
            if powerlog_provider is not None:
                self._powerlog_provider = powerlog_provider
            merged_paths = {"<REPO>": str(self.root)}
            if extra_paths:
                merged_paths.update(extra_paths)
            self.redactor = diag_redact.Redactor(
                session_salt=self._session or "init", extra_paths=merged_paths
            )
            self.aggregator.set_providers(
                capture_provider=self._capture_provider,
                powerlog_provider=self._powerlog_provider,
                redactor=self.redactor,
            )
        if install_hooks:
            crash_path = (
                self.runtime_dir / f"{self._session}.crash.txt"
                if self._session
                else self.runtime_dir / "global.crash.txt"
            )
            diag_hooks.install_global_hooks(
                crash_file=crash_path,
                on_exception=self._on_hook_exception,
            )

    def _on_hook_exception(
        self, code: str, level: str, exc: BaseException, tb_text: str
    ) -> None:
        self.ingest(
            level,
            f"{type(exc).__name__}: {exc}",
            logger_name="runtime.hook",
            code=code,
            exc={"type": type(exc).__name__, "msg": str(exc), "stack": tb_text},
        )

    def start_session(self, session_id: str, meta: Optional[dict[str, Any]] = None) -> str:
        with self._lock:
            self._session = str(session_id)
            diag_context.reset(session=self._session)
            self.flight.clear()
            self.aggregator.reset(self._session)
            self.redactor = diag_redact.Redactor(
                session_salt=self._session, extra_paths={"<REPO>": str(self.root)}
            )
            self.aggregator.set_providers(redactor=self.redactor)
            self.writer.start(self._session)
            diag_hooks.set_exception_handler(self._on_hook_exception)
            start_ev = diag_flight.make_event(
                "INFO",
                "SYS",
                "diag.session",
                f"会话启动：{self._session}",
                kind="run_start",
                code="session.start",
                attrs={"app": self._app_label, "commit": self._commit, **(meta or {})},
                ctx=diag_context.get(),
            )
            self.flight.append(start_ev)
            self.writer.write(start_ev)
            return self._session

    def end_session(self, reason: str = "stopped", summary: Optional[dict[str, Any]] = None) -> None:
        with self._lock:
            if self._session is None:
                return
            end_ev = diag_flight.make_event(
                "INFO",
                "SYS",
                "diag.session",
                f"会话结束：{reason}",
                kind="run_end",
                code="session.end",
                attrs={"reason": reason, **(summary or {})},
                ctx=diag_context.get(),
            )
            self.flight.append(end_ev)
            self.writer.write(end_ev)
            self.writer.flush(timeout=1.5)

    def ingest(
        self,
        level: str,
        msg: str,
        *,
        logger_name: str = "legacy",
        tag: str = "",
        code: str = "",
        src: str = "",
        exc: Optional[dict[str, Any]] = None,
        attrs: Optional[dict[str, Any]] = None,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        eff_lvl, auto_code, is_noise = diag_codes.classify_legacy_message(msg, level)
        resolved_code = code or auto_code
        resolved_tag = tag or ("OCR" if resolved_code.startswith("ocr.") else "SYS")
        ctx = diag_context.get()
        event = diag_flight.make_event(
            eff_lvl,
            resolved_tag,
            logger_name,
            msg,
            code=resolved_code,
            src=src,
            attrs=attrs,
            exc=exc,
            ctx=ctx,
            ts=now,
        )
        self.flight.append(event)
        self.writer.write(event)
        if is_noise and resolved_code:
            self.aggregator.note_signal(resolved_code)
        if eff_lvl in ("WARN", "ERROR", "CRITICAL"):
            allow_cap = (ctx.get("phase") in self._in_turn_phases) or (eff_lvl == "CRITICAL")
            inc = self.aggregator.record(event, allow_capture=allow_cap, now=now)
            if inc is not None and inc.get("count") == 1:
                diag_context.increment_game_incident()
        return event

    def unclean_previous_session(self) -> Optional[dict[str, Any]]:
        return diag_flight.find_unclean_previous_session(
            self.runtime_dir, current_session=self._session
        )

    def export_bundle(
        self,
        dst: Optional[Path] = None,
        *,
        session_id: Optional[str] = None,
        redact_screenshots: bool = True,
        unclean_exit: Optional[bool] = None,
        legacy_files: Optional[list[tuple[str, str]]] = None,
        extra_entries: Optional[list[tuple[str, bytes]]] = None,
    ) -> dict[str, Any]:
        self.writer.flush(timeout=1.5)
        target_session = session_id or self._session or "unknown"
        top = self.aggregator.top_incidents(limit=30) if target_session == self._session else []
        if dst is None:
            top_code = (
                str(top[0].get("code") or top[0].get("fp") or "正常")
                if top
                else "无异常"
            )
            safe_code = "".join(c if c.isalnum() or c in "._-" else "_" for c in top_code)[:32]
            day = target_session[:8] if len(target_session) >= 8 and target_session[:8].isdigit() else "bundle"
            dst = self.bundle_dir / f"{day}-{safe_code}-反馈包.zip"

        env_info = self._env_provider() if self._env_provider is not None else {}
        cfg_snap, cfg_def = (
            self._config_provider() if self._config_provider is not None else ({}, {})
        )
        is_unclean = (
            unclean_exit
            if unclean_exit is not None
            else (
                diag_flight.find_unclean_previous_session(self.runtime_dir) is not None
                if target_session != self._session
                else False
            )
        )
        meta = {
            "session": target_session,
            "app": self._app_label,
            "commit": self._commit,
        }
        return diag_bundle.export_v3_bundle(
            Path(dst),
            session_id=target_session,
            meta=meta,
            env_info=env_info,
            incidents=top,
            games=diag_context.games_snapshot(),
            signals=self.aggregator.signals_snapshot(),
            runtime_dir=self.runtime_dir,
            incidents_root=self.incidents_dir,
            fallback_events=self.flight.snapshot(window_seconds=0),
            config_snapshot=cfg_snap,
            config_defaults=cfg_def,
            redactor=self.redactor,
            redact_screenshots=redact_screenshots,
            unclean_exit=is_unclean,
            legacy_files=legacy_files,
            extra_entries=extra_entries,
        )

    def report_to_github(
        self,
        *,
        repo: str,
        token: str = "",
        dry_run: bool = True,
        cooldown_hours: float = 24.0,
        max_per_day: int = 3,
        http_client: Any = None,
    ) -> list[dict[str, Any]]:
        env_info = self._env_provider() if self._env_provider is not None else {}
        meta = {
            "session": self._session or "",
            "app": self._app_label,
            "commit": self._commit,
        }
        return diag_reporter.report_session_incidents(
            self.aggregator.top_incidents(limit=10),
            meta,
            env_info,
            repo=repo,
            token=token,
            ledger=self.ledger,
            redactor=self.redactor,
            dry_run=dry_run,
            cooldown_hours=cooldown_hours,
            max_per_day=max_per_day,
            http_client=http_client,
        )


_GLOBAL_LOCK = threading.Lock()
_GLOBAL_RUNTIME: Optional[DiagnosticsRuntime] = None


def get_runtime(root: Optional[Path] = None) -> DiagnosticsRuntime:
    global _GLOBAL_RUNTIME
    with _GLOBAL_LOCK:
        if _GLOBAL_RUNTIME is None:
            resolved_root = (
                Path(root)
                if root is not None
                else __import__('hpc_operator.paths', fromlist=['resolve_runtime_dir']).resolve_runtime_dir()
            )
            _GLOBAL_RUNTIME = DiagnosticsRuntime(resolved_root)
        return _GLOBAL_RUNTIME


def reset_runtime_for_tests(root: Path, log_dir: Optional[Path] = None) -> DiagnosticsRuntime:
    global _GLOBAL_RUNTIME
    with _GLOBAL_LOCK:
        if _GLOBAL_RUNTIME is not None:
            _GLOBAL_RUNTIME.writer.close()
        _GLOBAL_RUNTIME = DiagnosticsRuntime(root, log_dir=log_dir)
        return _GLOBAL_RUNTIME
