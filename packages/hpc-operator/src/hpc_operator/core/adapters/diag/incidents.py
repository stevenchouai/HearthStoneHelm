# -*- coding: utf-8 -*-
"""Display-side deduplication and fingerprint-based incident aggregation."""

from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

from . import codes as diag_codes

_SEVERITY_WEIGHT = {"CRITICAL": 4, "ERROR": 3, "WARN": 2, "WARNING": 2, "INFO": 1, "DEBUG": 0}


class DisplayDeduplicator:
    """5s sliding-window deduplicator for UI/console text only (never drops JSONL/incidents)."""

    def __init__(self, window_seconds: float = 5.0) -> None:
        self.window_seconds = max(0.1, float(window_seconds))
        self._lock = threading.Lock()
        self._last_key: Optional[tuple[str, str]] = None
        self._last_msg: str = ""
        self._first_at: float = 0.0
        self._suppressed: int = 0

    def filter(
        self, level: str, fp: str, msg: str, now: Optional[float] = None
    ) -> list[tuple[str, str]]:
        ts = time.time() if now is None else float(now)
        if level in ("ERROR", "CRITICAL"):
            flushed = self.flush()
            flushed.append((level, msg))
            return flushed
        key = (level, fp or msg)
        with self._lock:
            if (
                self._last_key == key
                and (ts - self._first_at) < self.window_seconds
            ):
                self._suppressed += 1
                return []
            out: list[tuple[str, str]] = []
            if self._last_key is not None and self._suppressed > 0:
                out.append(
                    (
                        self._last_key[0],
                        f"{self._last_msg}（5s内折叠 ×{self._suppressed + 1}）",
                    )
                )
            self._last_key = key
            self._last_msg = msg
            self._first_at = ts
            self._suppressed = 0
            out.append((level, msg))
            return out

    def flush(self) -> list[tuple[str, str]]:
        with self._lock:
            if self._last_key is None or self._suppressed <= 0:
                self._last_key = None
                self._suppressed = 0
                return []
            out = [
                (
                    self._last_key[0],
                    f"{self._last_msg}（5s内折叠 ×{self._suppressed + 1}）",
                )
            ]
            self._last_key = None
            self._suppressed = 0
            return out


def _safe_slug(text: str, maxlen: int = 40) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "")).strip("._-")
    return (cleaned[:maxlen] or "incident")


def _extract_powerlog_tail(powerlog_dir: Optional[Path], max_lines: int = 200) -> str:
    if powerlog_dir is None:
        return ""
    p = Path(powerlog_dir)
    target = p / "Power.log" if p.is_dir() else p
    if not target.is_file():
        return ""
    try:
        from hpc_operator.perception.power_log import read_tail_lines

        lines = read_tail_lines(target, max_lines=max(10, int(max_lines)))
        return ("\n".join(lines) + "\n") if lines else ""
    except OSError:
        return ""


class IncidentAggregator:
    """Aggregate WARN/ERROR/CRITICAL events by canonical fingerprint with 1/10/100 screenshot policy."""

    def __init__(
        self,
        incidents_root: Path,
        *,
        flight_recorder: Any = None,
        capture_provider: Optional[Callable[[Path, str], Optional[str]]] = None,
        powerlog_provider: Optional[Callable[[], Optional[Path]]] = None,
        redactor: Any = None,
        max_unique_incidents: int = 50,
    ) -> None:
        self.incidents_root = Path(incidents_root)
        self.flight_recorder = flight_recorder
        self.capture_provider = capture_provider
        self.powerlog_provider = powerlog_provider
        self.redactor = redactor
        self.max_unique_incidents = max(5, int(max_unique_incidents))
        self._lock = threading.RLock()
        self._session: str = "unknown"
        self._by_fp: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._last_disk_write: dict[str, float] = {}
        self._signal_counts: dict[str, int] = {}

    def reset(self, session_id: str) -> None:
        with self._lock:
            self._session = str(session_id or "unknown")
            self._by_fp.clear()
            self._order.clear()
            self._last_disk_write.clear()
            self._signal_counts.clear()

    def set_providers(
        self,
        *,
        capture_provider: Optional[Callable[[Path, str], Optional[str]]] = None,
        powerlog_provider: Optional[Callable[[], Optional[Path]]] = None,
        redactor: Any = None,
    ) -> None:
        with self._lock:
            if capture_provider is not None:
                self.capture_provider = capture_provider
            if powerlog_provider is not None:
                self.powerlog_provider = powerlog_provider
            if redactor is not None:
                self.redactor = redactor

    def note_signal(self, code: str) -> None:
        if not code:
            return
        with self._lock:
            self._signal_counts[code] = self._signal_counts.get(code, 0) + 1

    def signals_snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._signal_counts)

    def record(
        self,
        event: dict[str, Any],
        *,
        allow_capture: bool = True,
        now: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        lvl = str(event.get("lvl") or "INFO").upper()
        if lvl == "WARNING":
            lvl = "WARN"
        if lvl not in ("WARN", "ERROR", "CRITICAL"):
            return None
        ts = time.time() if now is None else float(now)
        code = str(event.get("code") or "")
        exc = event.get("exc") or {}
        exc_type = str(exc.get("type") or "")
        stack = str(exc.get("stack") or "")
        msg = str(event.get("msg") or "")
        src = str(event.get("src") or "")
        fp = str(event.get("fp") or "") or diag_codes.compute_fingerprint(
            code=code, exc_type=exc_type, stack_text=stack, msg=msg, src=src
        )
        spec = diag_codes.spec_for(code)
        auto_reportable = bool(
            (spec.auto_report if spec else False)
            or (
                lvl in ("ERROR", "CRITICAL")
                and code not in diag_codes.NON_BUG_CODES
                and (bool(stack) or bool(exc_type))
            )
        )

        with self._lock:
            existing = self._by_fp.get(fp)
            if existing is None:
                if len(self._order) >= self.max_unique_incidents:
                    return None
                idx = len(self._order) + 1
                fp_hash = diag_codes.fingerprint_hash(fp)
                folder_name = f"{idx:02d}_{_safe_slug(fp, 48)}"
                folder_path = self.incidents_root / self._session / folder_name
                item: dict[str, Any] = {
                    "index": idx,
                    "fp": fp,
                    "fp_hash": fp_hash,
                    "code": code,
                    "severity": lvl,
                    "count": 1,
                    "first_ts": event.get("ts") or "",
                    "last_ts": event.get("ts") or "",
                    "first_t": ts,
                    "last_t": ts,
                    "games": [event["game"]] if event.get("game") is not None else [],
                    "turns": [event["turn"]] if event.get("turn") is not None else [],
                    "phases": [event["phase"]] if event.get("phase") else [],
                    "instruction": event.get("instruction") or "",
                    "src": src or diag_codes.extract_project_top_frame(stack),
                    "hint": spec.hint if spec else "",
                    "auto_reportable": auto_reportable,
                    "sample": dict(event),
                    "last_sample": dict(event),
                    "stack": stack,
                    "shots": [],
                    "folder": folder_name,
                    "flight_dump": None,
                    "powerlog_dump": None,
                }
                self._by_fp[fp] = item
                self._order.append(fp)
                self._persist_first_occurrence_locked(item, folder_path, allow_capture=allow_capture)
                self._last_disk_write[fp] = ts
                return dict(item)

            existing["count"] += 1
            existing["last_ts"] = event.get("ts") or existing["last_ts"]
            existing["last_t"] = ts
            existing["last_sample"] = dict(event)
            if _SEVERITY_WEIGHT.get(lvl, 0) > _SEVERITY_WEIGHT.get(existing["severity"], 0):
                existing["severity"] = lvl
            if auto_reportable:
                existing["auto_reportable"] = True
            if stack and not existing["stack"]:
                existing["stack"] = stack
            if src and not existing["src"]:
                existing["src"] = src
            if event.get("game") is not None and event["game"] not in existing["games"]:
                existing["games"].append(event["game"])
            if event.get("turn") is not None and event["turn"] not in existing["turns"]:
                existing["turns"].append(event["turn"])
            if event.get("phase") and event["phase"] not in existing["phases"]:
                existing["phases"].append(event["phase"])

            count = existing["count"]
            folder_path = self.incidents_root / self._session / existing["folder"]
            if allow_capture and count in (10, 100):
                self._capture_shot_locked(existing, folder_path, f"shot_x{count}")
            if (ts - self._last_disk_write.get(fp, 0.0)) >= 5.0 or count in (10, 100):
                self._write_incident_json(existing, folder_path)
                self._last_disk_write[fp] = ts
            return dict(existing)

    def _persist_first_occurrence_locked(
        self, item: dict[str, Any], folder_path: Path, *, allow_capture: bool
    ) -> None:
        try:
            folder_path.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        if self.flight_recorder is not None:
            try:
                snap = self.flight_recorder.snapshot(120.0, now=item["first_t"])
                if snap:
                    lines = [
                        json.dumps(e, ensure_ascii=False, separators=(",", ":"))
                        for e in snap
                    ]
                    payload = "\n".join(lines) + "\n"
                    if self.redactor is not None:
                        payload, _ = self.redactor.redact_text(payload)
                    (folder_path / "context.jsonl").write_text(payload, encoding="utf-8")
                    item["flight_dump"] = f"incidents/{item['folder']}/context.jsonl"
            except Exception:
                pass
        if self.powerlog_provider is not None:
            try:
                pl_dir = self.powerlog_provider()
                tail = _extract_powerlog_tail(pl_dir, max_lines=200)
                if tail:
                    if self.redactor is not None:
                        tail, _ = self.redactor.redact_text(tail)
                    (folder_path / "powerlog.txt").write_text(tail, encoding="utf-8")
                    item["powerlog_dump"] = f"incidents/{item['folder']}/powerlog.txt"
            except Exception:
                pass
        if allow_capture:
            self._capture_shot_locked(item, folder_path, "shot_first")
        self._write_incident_json(item, folder_path)

    def _capture_shot_locked(
        self, item: dict[str, Any], folder_path: Path, shot_name: str
    ) -> None:
        if self.capture_provider is None:
            return
        try:
            folder_path.mkdir(parents=True, exist_ok=True)
            res = self.capture_provider(folder_path, shot_name)
            if isinstance(res, dict):
                res = res.get("path") or res.get("relative")
            if res:
                filename = Path(str(res)).name
                rel = f"incidents/{item['folder']}/{filename}"
                if rel not in item["shots"]:
                    item["shots"].append(rel)
        except Exception:
            pass

    def _write_incident_json(self, item: dict[str, Any], folder_path: Path) -> None:
        try:
            folder_path.mkdir(parents=True, exist_ok=True)
            text = json.dumps(item, ensure_ascii=False, indent=2)
            if self.redactor is not None:
                text, _ = self.redactor.redact_text(text)
            (folder_path / "incident.json").write_text(text, encoding="utf-8")
        except Exception:
            pass

    def incidents_snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._by_fp[fp]) for fp in self._order if fp in self._by_fp]

    def top_incidents(self, limit: int = 20) -> list[dict[str, Any]]:
        items = self.incidents_snapshot()
        items.sort(
            key=lambda it: (
                _SEVERITY_WEIGHT.get(str(it.get("severity") or ""), 0),
                1 if it.get("auto_reportable") else 0,
                int(it.get("count") or 0),
            ),
            reverse=True,
        )
        return items[: max(1, int(limit))]

    def status(self) -> dict[str, Any]:
        with self._lock:
            items = [self._by_fp[fp] for fp in self._order if fp in self._by_fp]
            total_events = sum(int(i.get("count") or 0) for i in items)
            shots = sum(len(i.get("shots") or ()) for i in items)
            return {
                "session": self._session,
                "unique_incidents": len(items),
                "total_incident_events": total_events,
                "screenshots": shots,
                "signals": dict(self._signal_counts),
            }
