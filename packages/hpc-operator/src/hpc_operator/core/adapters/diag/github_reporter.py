# -*- coding: utf-8 -*-
"""Zero-spam GitHub Issue auto-reporter with 6-layer deduplication and redaction gate."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import codes as diag_codes
from .redact import Redactor, assert_redacted_clean


class DedupLedger:
    """Persistent local ledger preventing duplicate reports across restarts and runs."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load_locked(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"fingerprints": {}, "daily_counts": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("fingerprints", {})
                data.setdefault("daily_counts", {})
                return data
        except Exception:
            pass
        return {"fingerprints": {}, "daily_counts": {}}

    def _save_locked(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def can_report(
        self,
        fp_hash: str,
        version: str,
        *,
        now: Optional[float] = None,
        cooldown_hours: float = 24.0,
        max_per_day: int = 3,
    ) -> tuple[bool, str]:
        ts = time.time() if now is None else float(now)
        day_key = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        with self._lock:
            data = self._load_locked()
            daily = int(data["daily_counts"].get(day_key) or 0)
            if daily >= max(1, int(max_per_day)):
                return (False, "daily_cap_reached")
            entry = data["fingerprints"].get(fp_hash)
            if isinstance(entry, dict):
                last_at = float(entry.get("last_reported_at") or 0.0)
                if (ts - last_at) < max(0.0, float(cooldown_hours)) * 3600.0:
                    return (False, "cooldown_active")
                if version and entry.get("version") == version and entry.get("issue_number"):
                    return (False, "already_reported_in_version")
        return (True, "ok")

    def record_report(
        self,
        fp_hash: str,
        version: str,
        *,
        issue_number: Optional[int],
        issue_url: str,
        action: str,
        now: Optional[float] = None,
    ) -> None:
        ts = time.time() if now is None else float(now)
        day_key = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        with self._lock:
            data = self._load_locked()
            data["daily_counts"][day_key] = int(data["daily_counts"].get(day_key) or 0) + 1
            data["fingerprints"][fp_hash] = {
                "last_reported_at": ts,
                "version": str(version or ""),
                "issue_number": issue_number,
                "issue_url": str(issue_url or ""),
                "action": str(action or ""),
            }
            # Keep last 30 days of daily_counts
            for k in sorted(data["daily_counts"].keys())[:-30]:
                data["daily_counts"].pop(k, None)
            self._save_locked(data)


def is_auto_report_eligible(incident: dict[str, Any]) -> tuple[bool, str]:
    """Layer 1 gate: only real ERROR/CRITICAL bugs with stack/code are eligible."""
    severity = str(incident.get("severity") or "").upper()
    if severity not in ("ERROR", "CRITICAL"):
        return (False, "non_error_severity")
    code = str(incident.get("code") or "")
    if code in diag_codes.NON_BUG_CODES:
        return (False, "known_non_bug_code")
    stack = str(incident.get("stack") or "")
    if not incident.get("auto_reportable") and not diag_codes.extract_project_top_frame(stack):
        return (False, "no_project_stack_or_code")
    return (True, "eligible")


def build_issue_payload(
    incident: dict[str, Any],
    meta: dict[str, Any],
    env_info: dict[str, Any],
    redactor: Redactor,
) -> dict[str, Any]:
    """Build redacted GitHub Issue title, body, labels, and verify zero PII leaks."""
    fp = str(incident.get("fp") or incident.get("code") or "unknown")
    fp_hash = str(incident.get("fp_hash") or diag_codes.fingerprint_hash(fp))
    code = str(incident.get("code") or "")
    src = str(incident.get("src") or "")
    severity = str(incident.get("severity") or "ERROR")
    app = str(meta.get("app") or "HSLegendArriver")
    commit = str(meta.get("commit") or "")
    count = int(incident.get("count") or 1)
    sample = incident.get("sample") or {}
    msg = str(sample.get("msg") or "")
    stack = str(incident.get("stack") or "")

    short_title = f"[{severity}] {code or fp}"
    if src and src not in short_title:
        short_title += f" ({src})"
    if msg:
        short_title += f": {msg[:60]}"
    title, _ = redactor.redact_text(short_title)
    title = title[:120]

    stack_lines = stack.strip().splitlines()[-15:] if stack else []
    stack_block = "\n".join(stack_lines) if stack_lines else "(no Python traceback)"
    env_summary = ", ".join(
        f"{k}={v}"
        for k, v in (
            ("os", env_info.get("os")),
            ("res", env_info.get("resolution")),
            ("box", env_info.get("box_mode")),
            ("algo", env_info.get("strategy")),
        )
        if v
    )

    raw_body = "\n".join(
        [
            f"<!-- auto-triage [fp:{fp_hash}] -->",
            f"**Marker**: `[fp:{fp_hash}]`",
            f"**Fingerprint**: `{fp}`",
            f"**App**: `{app}`" + (f" (`{commit}`)" if commit else ""),
            f"**Severity**: `{severity}` · **Occurrences**: `{count}`",
            f"**Location**: `{src or 'unknown'}`",
            f"**Phase / Turn**: `{incident.get('phases') or []}` / turns `{incident.get('turns') or []}`",
            f"**Environment**: {env_summary or 'unknown'}",
            "",
            "### Message",
            f"```text\n{msg}\n```",
            "",
            "### Stack Tail",
            f"```python\n{stack_block}\n```",
        ]
    )
    body, _ = redactor.redact_text(raw_body)
    leaks = assert_redacted_clean(title + "\n" + body)
    if leaks:
        raise ValueError(f"redaction_check_failed: {leaks}")
    return {
        "title": title,
        "body": body,
        "labels": ["auto-triage", "bug"],
        "fp_hash": fp_hash,
    }


def build_prefilled_issue_url(
    repo: str,
    incident: dict[str, Any],
    meta: dict[str, Any],
    env_info: dict[str, Any],
    redactor: Redactor,
) -> str:
    payload = build_issue_payload(incident, meta, env_info, redactor)
    params = urllib.parse.urlencode(
        {
            "title": payload["title"],
            "body": payload["body"][:3000],
            "labels": ",".join(payload["labels"]),
        }
    )
    return f"https://github.com/{repo}/issues/new?{params}"


def _default_http_request(
    method: str, url: str, headers: dict[str, str], data: Optional[dict[str, Any]] = None
) -> tuple[int, dict[str, Any]]:
    body_bytes = None
    if data is not None:
        body_bytes = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {"message": raw}
        return exc.code, parsed


def report_incident(
    incident: dict[str, Any],
    meta: dict[str, Any],
    env_info: dict[str, Any],
    *,
    repo: str,
    token: str = "",
    ledger: Optional[DedupLedger] = None,
    redactor: Optional[Redactor] = None,
    dry_run: bool = False,
    cooldown_hours: float = 24.0,
    max_per_day: int = 3,
    http_client: Optional[Callable[..., tuple[int, dict[str, Any]]]] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Report one unique incident with 6-layer anti-spam protection."""
    red = redactor or Redactor(session_salt=str(meta.get("session") or "report"))
    eligible, reason = is_auto_report_eligible(incident)
    fp = str(incident.get("fp") or incident.get("code") or "")
    fp_hash = str(incident.get("fp_hash") or diag_codes.fingerprint_hash(fp))
    if not eligible:
        return {"ok": False, "action": "skipped", "reason": reason, "fp_hash": fp_hash}

    version = str(meta.get("app") or "")
    if ledger is not None:
        can, why = ledger.can_report(
            fp_hash,
            version,
            now=now,
            cooldown_hours=cooldown_hours,
            max_per_day=max_per_day,
        )
        if not can:
            return {"ok": False, "action": "dedup_skipped", "reason": why, "fp_hash": fp_hash}

    try:
        payload = build_issue_payload(incident, meta, env_info, red)
    except ValueError as exc:
        return {"ok": False, "action": "blocked", "reason": str(exc), "fp_hash": fp_hash}

    prefilled_url = build_prefilled_issue_url(repo, incident, meta, env_info, red)
    if dry_run:
        return {
            "ok": True,
            "action": "dry_run",
            "fp_hash": fp_hash,
            "payload": payload,
            "issue_url": prefilled_url,
        }

    if not str(token or "").strip():
        return {
            "ok": False,
            "action": "manual_url",
            "reason": "no_token",
            "fp_hash": fp_hash,
            "issue_url": prefilled_url,
        }

    client = http_client or _default_http_request
    headers = {
        "Authorization": f"Bearer {token.strip()}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "HSLegendArriver-AutoTriage/3.0",
    }
    query = urllib.parse.quote(f'repo:{repo} is:issue "[fp:{fp_hash}]" in:body')
    search_url = f"https://api.github.com/search/issues?q={query}&per_page=1"
    status, data = client("GET", search_url, headers, None)
    items = (data or {}).get("items") or [] if status == 200 else []

    if items:
        issue = items[0]
        num = issue.get("number")
        issue_url = str(issue.get("html_url") or "")
        comment_url = f"https://api.github.com/repos/{repo}/issues/{num}/comments"
        comment_body = (
            f"Automated occurrence update (`[fp:{fp_hash}]`): "
            f"+{incident.get('count', 1)} occurrences on `{version}`."
        )
        c_status, _c_data = client("POST", comment_url, headers, {"body": comment_body})
        if c_status not in (200, 201):
            return {"ok": False, "action": "error", "reason": f"http_{c_status}", "fp_hash": fp_hash}
        if ledger is not None:
            ledger.record_report(
                fp_hash, version, issue_number=num, issue_url=issue_url, action="commented", now=now
            )
        return {
            "ok": True,
            "action": "commented",
            "fp_hash": fp_hash,
            "issue_number": num,
            "issue_url": issue_url,
        }

    create_url = f"https://api.github.com/repos/{repo}/issues"
    c_status, c_data = client(
        "POST",
        create_url,
        headers,
        {"title": payload["title"], "body": payload["body"], "labels": payload["labels"]},
    )
    if c_status not in (200, 201):
        return {"ok": False, "action": "error", "reason": f"http_{c_status}", "fp_hash": fp_hash}
    num = c_data.get("number")
    issue_url = str(c_data.get("html_url") or "")
    if ledger is not None:
        ledger.record_report(
            fp_hash, version, issue_number=num, issue_url=issue_url, action="created", now=now
        )
    return {
        "ok": True,
        "action": "created",
        "fp_hash": fp_hash,
        "issue_number": num,
        "issue_url": issue_url,
    }


def report_session_incidents(
    incidents: list[dict[str, Any]],
    meta: dict[str, Any],
    env_info: dict[str, Any],
    *,
    repo: str,
    token: str = "",
    ledger: Optional[DedupLedger] = None,
    redactor: Optional[Redactor] = None,
    dry_run: bool = False,
    cooldown_hours: float = 24.0,
    max_per_day: int = 3,
    http_client: Optional[Callable[..., tuple[int, dict[str, Any]]]] = None,
    now: Optional[float] = None,
) -> list[dict[str, Any]]:
    """Evaluate all unique incidents and report eligible ones up to the daily cap."""
    results: list[dict[str, Any]] = []
    for inc in incidents:
        res = report_incident(
            inc,
            meta,
            env_info,
            repo=repo,
            token=token,
            ledger=ledger,
            redactor=redactor,
            dry_run=dry_run,
            cooldown_hours=cooldown_hours,
            max_per_day=max_per_day,
            http_client=http_client,
            now=now,
        )
        results.append(res)
        if res.get("reason") == "daily_cap_reached":
            break
    return results
