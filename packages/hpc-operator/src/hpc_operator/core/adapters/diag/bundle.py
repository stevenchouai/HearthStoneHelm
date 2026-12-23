# -*- coding: utf-8 -*-
"""v3 diagnostic bundle assembly, TRIAGE.md generation, redaction, and 10 MB budget enforcement."""

from __future__ import annotations

import json
import os
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import codes as diag_codes
from .flight import read_session_events
from .redact import Redactor, redact_screenshot_file

MAX_BUNDLE_BYTES = 10 * 1024 * 1024


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h{m:02d}m"
    if m > 0:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _short_time(ts: str) -> str:
    s = str(ts or "")
    if "T" in s:
        part = s.split("T", 1)[1]
        return part[:8]
    if " " in s:
        return s.split(" ", 1)[1][:8]
    return s[:8]


def _render_timeline_text(events: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for ev in events:
        t = _short_time(ev.get("ts") or "")
        lvl = str(ev.get("lvl") or "INFO")[:3]
        tag = str(ev.get("tag") or "SYS")
        turn = ev.get("turn")
        game = ev.get("game")
        ctx_parts = []
        if game is not None:
            ctx_parts.append(f"G{game}")
        if turn is not None:
            ctx_parts.append(f"T{turn}")
        if ev.get("phase"):
            ctx_parts.append(str(ev["phase"]))
        ctx_s = f"[{'|'.join(ctx_parts)}] " if ctx_parts else ""
        code = f" ({ev['code']})" if ev.get("code") else ""
        lines.append(f"{t} {lvl} [{tag}] {ctx_s}{ev.get('msg', '')}{code}")
    return ("\n".join(lines) + "\n") if lines else ""


def _timeline_window_around(
    events: list[dict[str, Any]], target_t: float, radius: int = 8
) -> list[str]:
    if not events:
        return []
    best_idx = 0
    best_dist = float("inf")
    for idx, ev in enumerate(events):
        dist = abs(float(ev.get("t") or 0.0) - float(target_t))
        if dist < best_dist:
            best_dist = dist
            best_idx = idx
    lo = max(0, best_idx - radius)
    hi = min(len(events), best_idx + radius + 1)
    out: list[str] = []
    for i in range(lo, hi):
        ev = events[i]
        marker = "  ←" if i == best_idx else ""
        t = _short_time(ev.get("ts") or "")
        lvl = str(ev.get("lvl") or "INFO")[:3]
        tag = str(ev.get("tag") or "SYS")
        out.append(f"  {t} {lvl} [{tag}] {ev.get('msg', '')}{marker}")
    return out


def build_triage_markdown(
    *,
    meta: dict[str, Any],
    env_info: dict[str, Any],
    games: list[dict[str, Any]],
    incidents: list[dict[str, Any]],
    signals: dict[str, int],
    events: list[dict[str, Any]],
    unclean_exit: bool = False,
) -> str:
    """Render a compact ``TRIAGE.md`` (<=300 lines) for 1-pass AI root-cause diagnosis."""
    app = meta.get("app") or "HSLegendArriver"
    commit = meta.get("commit") or ""
    session = meta.get("session") or ""
    head = f"# 反馈包 · {app}" + (f" (commit {commit})" if commit else "")

    duration_s = 0.0
    if len(events) >= 2:
        duration_s = max(0.0, float(events[-1].get("t") or 0.0) - float(events[0].get("t") or 0.0))
    wins = sum(1 for g in games if "胜" in str(g.get("result") or "") or "win" in str(g.get("result") or "").lower())
    losses = sum(1 for g in games if "负" in str(g.get("result") or "") or "loss" in str(g.get("result") or "").lower())
    exit_label = "⚠ 异常退出" if unclean_exit else "正常停止"
    run_line = f"会话 `{session}` · 运行 {_format_duration(duration_s)} · {len(games)} 局（胜 {wins} / 负 {losses}）· {exit_label}"

    env_parts = [
        env_info.get("os") or env_info.get("平台") or "",
        env_info.get("resolution") or env_info.get("分辨率") or "",
        env_info.get("hs_lang") or "",
        env_info.get("box_mode") or "",
        env_info.get("strategy") or "",
    ]
    env_line = " · ".join(str(p) for p in env_parts if p) or "环境信息见 env.json"

    out = [head, run_line, f"环境：{env_line}", ""]

    if not incidents:
        out.extend(["## Top 问题", "（本次运行没有捕获到 WARN/ERROR/CRITICAL 异常。）", ""])
    else:
        out.extend(
            [
                "## Top 问题（按 严重度 × 次数 排序）",
                "| # | 级别 | 次数 | 首次 → 末次 | 诊断码 / 指纹 | 位置 | 说明 |",
                "|---|---|---|---|---|---|---|",
            ]
        )
        for rank, inc in enumerate(incidents[:15], 1):
            first_t = _short_time(inc.get("first_ts") or "")
            last_t = _short_time(inc.get("last_ts") or "")
            code_or_fp = inc.get("code") or inc.get("fp") or "-"
            src = inc.get("src") or "-"
            msg = str((inc.get("sample") or {}).get("msg") or "").replace("|", "/").replace("\n", " ")[:60]
            out.append(
                f"| {rank} | {inc.get('severity')} | {inc.get('count')} | {first_t} → {last_t} | `{code_or_fp}` | `{src}` | {msg} |"
            )
        out.append("")

        for rank, inc in enumerate(incidents[:5], 1):
            sample = inc.get("sample") or {}
            g_str = f"第 {sample['game']} 局" if sample.get("game") is not None else "局号未知"
            t_str = f"第 {sample['turn']} 回合" if sample.get("turn") is not None else "回合未知"
            p_str = sample.get("phase") or "-"
            ins_str = sample.get("instruction") or "-"
            out.append(f"## #{rank} 详情：`{inc.get('fp')}` (`×{inc.get('count')}`)")
            out.append(f"- 首次：{g_str} · {t_str} · {p_str} · 推荐「{ins_str}」")
            stack = str(inc.get("stack") or "").strip()
            if stack:
                out.append("- 堆栈（末 10 帧）：")
                out.append("```python")
                out.extend(stack.splitlines()[-10:])
                out.append("```")
            if inc.get("hint"):
                out.append(f"- 排查提示：{inc['hint']}")
            evidences = []
            if inc.get("flight_dump"):
                evidences.append(inc["flight_dump"])
            if inc.get("powerlog_dump"):
                evidences.append(inc["powerlog_dump"])
            for shot in inc.get("shots") or []:
                evidences.append(shot)
            if evidences:
                out.append(f"- 证据：{' · '.join(evidences)}")
            ctx_lines = _timeline_window_around(events, float(inc.get("first_t") or 0.0), radius=6)
            if ctx_lines:
                out.append("- 首次出现前后时间线：")
                out.append("```text")
                out.extend(ctx_lines)
                out.append("```")
            out.append("")

    if signals:
        sig_parts = [f"{k}×{v}" for k, v in sorted(signals.items(), key=lambda kv: -kv[1])[:8]]
        out.extend(["## 折叠信号与自愈统计", "- " + " · ".join(sig_parts), ""])

    out.extend(
        [
            "## 包内文件说明（AI 读包顺序）",
            "`TRIAGE.md` → `incidents/<n>/incident.json` → `context.jsonl` → `events.jsonl`（按 `ts` 检索）",
        ]
    )
    if len(out) > 300:
        out = out[:297] + ["", "…（已截断至 300 行，完整明细见 incidents/ 与 events.jsonl）"]
    return "\n".join(out) + "\n"


def _add_file_or_bytes(
    entries: list[tuple[str, bytes]], arcname: str, payload: str | bytes, redactor: Optional[Redactor]
) -> dict[str, int]:
    if isinstance(payload, bytes):
        entries.append((arcname, payload))
        return {}
    text = payload
    hits: dict[str, int] = {}
    if redactor is not None:
        text, hits = redactor.redact_text(text)
    entries.append((arcname, text.encode("utf-8")))
    return hits


def export_v3_bundle(
    dst: Path,
    *,
    session_id: str,
    meta: dict[str, Any],
    env_info: dict[str, Any],
    incidents: list[dict[str, Any]],
    games: Optional[list[dict[str, Any]]] = None,
    signals: Optional[dict[str, int]] = None,
    runtime_dir: Optional[Path] = None,
    incidents_root: Optional[Path] = None,
    fallback_events: Optional[list[dict[str, Any]]] = None,
    config_snapshot: Optional[dict[str, Any]] = None,
    config_defaults: Optional[dict[str, Any]] = None,
    redactor: Optional[Redactor] = None,
    redact_screenshots: bool = True,
    unclean_exit: bool = False,
    extra_entries: Optional[list[tuple[str, bytes]]] = None,
    legacy_files: Optional[list[tuple[str, str]]] = None,
    max_bytes: int = MAX_BUNDLE_BYTES,
) -> dict[str, Any]:
    """Assemble and atomically write a v3 diagnostic zip bundle."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    red = redactor or Redactor(session_salt=session_id)
    games_list = list(games or ())
    signals_map = dict(signals or ())

    disk_events: list[dict[str, Any]] = []
    if runtime_dir is not None:
        disk_events = read_session_events(Path(runtime_dir), session_id)
    events = disk_events if disk_events else list(fallback_events or ())
    info_events = [
        e for e in events if str(e.get("lvl") or "INFO").upper() != "DEBUG"
    ]
    if not info_events and events:
        info_events = list(events)

    redaction_totals: dict[str, int] = {}

    def _merge_hits(h: dict[str, int]) -> None:
        for k, v in h.items():
            redaction_totals[k] = redaction_totals.get(k, 0) + v

    triage_md = build_triage_markdown(
        meta=meta,
        env_info=env_info,
        games=games_list,
        incidents=incidents,
        signals=signals_map,
        events=info_events,
        unclean_exit=unclean_exit,
    )

    cfg_redacted, cfg_hits = red.redact_config(config_snapshot or {}, config_defaults)
    _merge_hits(cfg_hits)

    entries: list[tuple[str, bytes]] = []
    _merge_hits(_add_file_or_bytes(entries, "TRIAGE.md", triage_md, red))
    _merge_hits(
        _add_file_or_bytes(
            entries, "env.json", json.dumps(env_info, ensure_ascii=False, indent=2), red
        )
    )
    _merge_hits(
        _add_file_or_bytes(
            entries,
            "config.redacted.json",
            json.dumps(cfg_redacted, ensure_ascii=False, indent=2),
            red,
        )
    )
    games_jsonl = "\n".join(json.dumps(g, ensure_ascii=False) for g in games_list)
    if games_jsonl:
        games_jsonl += "\n"
    _merge_hits(_add_file_or_bytes(entries, "games.jsonl", games_jsonl, red))

    events_jsonl = "\n".join(
        json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in info_events
    )
    if events_jsonl:
        events_jsonl += "\n"
    _merge_hits(_add_file_or_bytes(entries, "events.jsonl", events_jsonl, red))
    _merge_hits(
        _add_file_or_bytes(entries, "timeline.txt", _render_timeline_text(info_events), red)
    )

    # Crash file if present
    if runtime_dir is not None:
        crash_file = Path(runtime_dir) / f"{session_id}.crash.txt"
        if crash_file.is_file() and crash_file.stat().st_size > 0:
            try:
                _merge_hits(
                    _add_file_or_bytes(
                        entries,
                        "crash.txt",
                        crash_file.read_text(encoding="utf-8", errors="replace"),
                        red,
                    )
                )
            except OSError:
                pass

    # Incident directories
    shot_count = 0
    if incidents_root is not None:
        sess_inc_dir = Path(incidents_root) / session_id
        if sess_inc_dir.is_dir():
            with tempfile.TemporaryDirectory() as tmp_shots:
                for folder in sorted(sess_inc_dir.iterdir()):
                    if not folder.is_dir():
                        continue
                    for item in sorted(folder.iterdir()):
                        if not item.is_file():
                            continue
                        arc = f"incidents/{folder.name}/{item.name}"
                        if item.suffix.lower() in (".png", ".jpg", ".jpeg"):
                            shot_count += 1
                            target_file = item
                            if redact_screenshots:
                                out_shot = Path(tmp_shots) / f"{folder.name}_{item.name}"
                                if redact_screenshot_file(item, out_shot):
                                    target_file = out_shot
                            entries.append((arc, target_file.read_bytes()))
                        else:
                            try:
                                raw_txt = item.read_text(encoding="utf-8", errors="replace")
                                _merge_hits(_add_file_or_bytes(entries, arc, raw_txt, red))
                            except OSError:
                                pass

    for arc, raw_txt in legacy_files or ():
        _merge_hits(_add_file_or_bytes(entries, arc, raw_txt, red))
    for arc, data in extra_entries or ():
        entries.append((arc, data))

    # Enforce 10 MB budget
    truncated: list[str] = []
    total_raw = sum(len(b) for _n, b in entries)
    if total_raw > max_bytes:
        # 1. Drop legacy/ entries
        before = len(entries)
        entries = [(n, b) for (n, b) in entries if not n.startswith("legacy/")]
        if len(entries) < before:
            truncated.append("dropped_legacy_logs")
        total_raw = sum(len(b) for _n, b in entries)
    if total_raw > max_bytes and incidents:
        # 2. Trim events.jsonl to +-10 min around incidents
        inc_times = [float(i.get("first_t") or 0.0) for i in incidents]
        trimmed_events = [
            e
            for e in info_events
            if any(abs(float(e.get("t") or 0.0) - t0) <= 600.0 for t0 in inc_times)
        ]
        trimmed_jsonl = "\n".join(
            json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in trimmed_events
        )
        if trimmed_jsonl:
            trimmed_jsonl += "\n"
        cleaned_trimmed, _ = red.redact_text(trimmed_jsonl)
        entries = [
            ("events.jsonl", cleaned_trimmed.encode("utf-8")) if n == "events.jsonl" else (n, b)
            for (n, b) in entries
        ]
        truncated.append("trimmed_events_to_incident_windows")

    manifest = {
        "schema": 3,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "session": session_id,
        "app": meta.get("app") or "",
        "commit": meta.get("commit") or "",
        "unclean_exit": bool(unclean_exit),
        "events_source": "disk" if disk_events else "memory",
        "events_count": len(info_events),
        "games_count": len(games_list),
        "unique_incidents": len(incidents),
        "total_incident_events": sum(int(i.get("count") or 0) for i in incidents),
        "screenshots": shot_count,
        "redaction": redaction_totals,
        "truncated": truncated,
        "files": sorted([n for n, _b in entries] + ["manifest.json"]),
    }
    entries.insert(
        1, ("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    )

    tmp_zip = dst.with_name(dst.name + ".tmp")
    with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, payload in entries:
            zf.writestr(arcname, payload)
    os.replace(tmp_zip, dst)

    return {
        "ok": True,
        "bundle_version": 3,
        "path": str(dst),
        "name": dst.name,
        "incidents": sum(int(i.get("count") or 0) for i in incidents),
        "unique_incidents": len(incidents),
        "screenshots": shot_count,
        "redactions": sum(redaction_totals.values()),
        "top_fingerprints": [
            {"fp": i.get("fp"), "count": i.get("count"), "severity": i.get("severity")}
            for i in incidents[:5]
        ],
        "truncated": truncated,
        "error": "",
    }
