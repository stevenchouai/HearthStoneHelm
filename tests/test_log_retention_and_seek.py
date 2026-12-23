"""Tests for large Power.log reverse-seek readers and safe cross-session log retention."""

from __future__ import annotations

import os
import time
from pathlib import Path

from hpc_operator.core.adapters.diag.incidents import _extract_powerlog_tail
from hpc_operator.perception.log_cleanup import (
    cleanup_app_logs,
    cleanup_old_hearthstone_sessions,
    run_log_retention,
)
from hpc_operator.perception.power_log import (
    find_last_create_game_offset,
    read_tail_lines,
)


def _touch_mtime(path: Path, ts: float) -> None:
    os.utime(path, (ts, ts))


def test_find_last_create_game_offset_and_tail_lines_on_large_power_log(tmp_path: Path) -> None:
    plog = tmp_path / "Power.log"
    filler = "D 01:00:00.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=1 tag=STEP value=MAIN_ACTION\n"
    game1 = "D 01:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME\n" + filler * 4000
    game2_marker = "D 02:30:00.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"
    game2_tail = "".join(
        f"D 02:30:01.{i:07d} GameState.DebugPrintPower() -     TAG_CHANGE Entity=2 tag=NUM_TURNS_IN_PLAY value={i}\n"
        for i in range(1, 260)
    )
    plog.write_text(game1 + game2_marker + game2_tail, encoding="utf-8")

    # 1) Reverse-seek lands on the exact start of game 2's CREATE_GAME line
    off = find_last_create_game_offset(plog, min_bytes=64 * 1024, chunk_bytes=32 * 1024)
    assert off is not None and off > 0
    with plog.open("rb") as fh:
        fh.seek(off)
        first_line = fh.readline().decode("utf-8")
    assert first_line.rstrip("\r\n") == game2_marker.rstrip("\r\n")

    # 2) Tail reader returns exact last 50 lines without reading from byte 0
    tail = read_tail_lines(plog, max_lines=50)
    assert len(tail) == 50
    assert "value=210" in tail[0]
    assert "value=259" in tail[-1]

    # 3) Incident powerlog tail helper matches tail reader cleanly
    inc_tail = _extract_powerlog_tail(tmp_path, max_lines=25)
    inc_lines = inc_tail.strip().splitlines()
    assert len(inc_lines) == 25
    assert "value=235" in inc_lines[0]
    assert "value=259" in inc_lines[-1]


def test_advisor_and_planner_fast_seek_large_power_log(tmp_path: Path, monkeypatch) -> None:
    from hpc_operator.perception import config as op_cfg
    from hpc_sim_pilot.advisor import ReadOnlyAdvisor
    from hpc_sim_pilot.planner import HearthPilotPlanner

    sess = tmp_path / "Hearthstone_2026_12_23_01_00_00"
    sess.mkdir()
    plog = sess / "Power.log"
    filler = "D 01:00:00.0000001 GameState.DebugPrintPower() -     TAG_CHANGE Entity=1 tag=STEP value=MAIN_ACTION\n"
    old_game = (
        "D 01:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 01:00:00.0000001 GameState.DebugPrintPower() -     GameEntity EntityID=1\n"
        + filler * 4500
    )
    new_game = (
        "D 02:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 02:00:00.0000001 GameState.DebugPrintPower() -     GameEntity EntityID=1\n"
        "D 02:00:00.0000002 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]\n"
        "D 02:00:00.0000003 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=2 lo=2]\n"
    )
    plog.write_text(old_game + new_game, encoding="utf-8")
    expected_off = len(old_game.encode("utf-8"))

    # 1) HearthPilotPlanner live sync fast-seeks directly to latest CREATE_GAME
    monkeypatch.setattr(op_cfg, "HEARTHSTONE_LOG_ROOT", str(tmp_path))
    fed_lines: list[str] = []
    planner = HearthPilotPlanner(strategy_key="hearthpilot:克苏恩德", respect_wall_timers=False)
    monkeypatch.setattr(planner, "_feed_tracker_line", lambda ln: fed_lines.append(ln))
    planner.sync_power_log()
    assert planner._tailed_offset == plog.stat().st_size
    assert len(fed_lines) == 4
    assert fed_lines[0].endswith("CREATE_GAME")

    # 2) ReadOnlyAdvisor fast-seeks directly to latest CREATE_GAME instead of reading entire file
    adv = ReadOnlyAdvisor(root=tmp_path, strategy="hearthpilot:克苏恩德", emit=lambda _m: None)
    adv._read(plog)
    assert adv._offset == plog.stat().st_size
    assert adv._state.game_generation == 1
    assert expected_off > 256 * 1024
    adv.close()


def test_cleanup_app_logs_respects_active_grace_age_and_size_cap(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    day = 86400.0
    log_dir = tmp_path / "logs"
    (log_dir / "runtime").mkdir(parents=True)
    (log_dir / "incidents" / "20261201_000000").mkdir(parents=True)
    (log_dir / "incidents" / "20261223_active").mkdir(parents=True)
    (log_dir / "反馈包").mkdir(parents=True)

    # Non-log file that must NEVER be touched
    keep_note = log_dir / "custom_keep.txt"
    keep_note.write_text("do not delete", encoding="utf-8")
    _touch_mtime(keep_note, now - 30 * day)

    # Active session files (even if artificially old mtime) MUST be protected
    active_battle = log_dir / "对战日志_20261223_active.jsonl"
    active_battle.write_bytes(b"a" * 4096)
    _touch_mtime(active_battle, now - 15 * day)
    active_runtime = log_dir / "runtime" / "20261223_active.jsonl"
    active_runtime.write_bytes(b"b" * 4096)
    _touch_mtime(active_runtime, now - 15 * day)
    active_inc_file = log_dir / "incidents" / "20261223_active" / "incident.json"
    active_inc_file.write_text("{}", encoding="utf-8")
    _touch_mtime(active_inc_file, now - 15 * day)

    # Recent (< 10 min) file MUST be protected even if over size cap
    fresh_battle = log_dir / "对战日志_20261223_fresh.jsonl"
    fresh_battle.write_bytes(b"f" * 8192)
    _touch_mtime(fresh_battle, now - 60.0)

    # Old expired files (> 7 days)
    old_battle = log_dir / "对战日志_20261201_000000.jsonl"
    old_battle.write_bytes(b"x" * 2048)
    _touch_mtime(old_battle, now - 12 * day)
    old_runtime = log_dir / "runtime" / "20261201_000000.jsonl"
    old_runtime.write_bytes(b"y" * 2048)
    _touch_mtime(old_runtime, now - 12 * day)
    old_zip = log_dir / "反馈包" / "diag_old.zip"
    old_zip.write_bytes(b"z" * 2048)
    _touch_mtime(old_zip, now - 12 * day)
    old_inc = log_dir / "incidents" / "20261201_000000" / "incident.json"
    old_inc.write_text("{}", encoding="utf-8")
    _touch_mtime(old_inc, now - 12 * day)
    _touch_mtime(old_inc.parent, now - 12 * day)

    # Newer historical files (2 days old) that exceed size cap
    mid_battle = log_dir / "对战日志_20261221_000000.jsonl"
    mid_battle.write_bytes(b"m" * 20000)
    _touch_mtime(mid_battle, now - 2 * day)
    mid_runtime = log_dir / "runtime" / "20261221_000000.jsonl"
    mid_runtime.write_bytes(b"n" * 20000)
    _touch_mtime(mid_runtime, now - 1 * day)

    res = cleanup_app_logs(
        log_dir,
        active_session="20261223_active",
        max_age_days=7.0,
        max_total_bytes=40000,
        keep_recent_per_category=1,
        active_grace_seconds=600.0,
        now=now,
    )
    assert res["removed_files"] >= 3
    assert res["removed_dirs"] == 1
    assert res["freed_bytes"] > 20000

    # Protected & unrelated files MUST survive
    assert keep_note.exists()
    assert active_battle.exists()
    assert active_runtime.exists()
    assert active_inc_file.exists()
    assert fresh_battle.exists()
    # Expired files MUST be deleted
    assert not old_battle.exists()
    assert not old_runtime.exists()
    assert not old_zip.exists()
    assert not (log_dir / "incidents" / "20261201_000000").exists()
    # Oldest over-budget historical file pruned, newer one kept within budget
    assert not mid_battle.exists()
    assert mid_runtime.exists()


def test_cleanup_old_hearthstone_sessions_never_deletes_newest_or_non_session(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    day = 86400.0

    # Non-session directory & file must NEVER be touched
    unrelated_dir = tmp_path / "CustomBackup"
    unrelated_dir.mkdir()
    (unrelated_dir / "save.txt").write_text("keep", encoding="utf-8")
    _touch_mtime(unrelated_dir, now - 30 * day)
    cfg_file = tmp_path / "log.config"
    cfg_file.write_text("[Power]\n", encoding="utf-8")

    # Create 6 valid Hearthstone timestamped sessions (newest = 2026_12_23_12_00_00)
    specs = [
        ("Hearthstone_2026_12_23_12_00_00", now - 10 * day, 50000),  # newest -> MUST survive even if old/huge!
        ("Hearthstone_2026_12_22_12_00_00", now - 1 * day, 10000),   # index 1 -> keep
        ("Hearthstone_2026_12_21_12_00_00", now - 2 * day, 10000),   # index 2 -> keep
        ("Hearthstone_2026_12_20_12_00_00", now - 10 * day, 10000),  # index 3 + expired -> delete
        ("Hearthstone_2026_12_19_12_00_00", now - 3 * day, 10000),   # index 4 (within 5, not expired) -> keep
        ("Hearthstone_2026_12_18_12_00_00", now - 3 * day, 10000),   # index 5 (>= max_sessions=5) -> delete
    ]
    for name, mtime, sz in specs:
        d = tmp_path / name
        d.mkdir()
        p = d / "Power.log"
        p.write_bytes(b"0" * sz)
        _touch_mtime(p, mtime)
        _touch_mtime(d, mtime)

    # Also create a 7th very old-named session that was JUST modified 5 min ago -> grace protects it
    just_touched = tmp_path / "Hearthstone_2026_12_01_00_00_00"
    just_touched.mkdir()
    jt_log = just_touched / "Power.log"
    jt_log.write_bytes(b"1" * 5000)
    _touch_mtime(jt_log, now - 300.0)
    _touch_mtime(just_touched, now - 300.0)

    res = cleanup_old_hearthstone_sessions(
        tmp_path,
        keep_recent=3,
        max_sessions=5,
        max_age_days=7.0,
        max_total_bytes=100 * 1024 * 1024,
        active_grace_seconds=1800.0,
        now=now,
    )
    assert res["removed_dirs"] == 2
    assert res["freed_bytes"] == 20000

    assert unrelated_dir.exists() and cfg_file.exists()
    assert (tmp_path / "Hearthstone_2026_12_23_12_00_00").exists()
    assert (tmp_path / "Hearthstone_2026_12_22_12_00_00").exists()
    assert (tmp_path / "Hearthstone_2026_12_21_12_00_00").exists()
    assert not (tmp_path / "Hearthstone_2026_12_20_12_00_00").exists()
    assert (tmp_path / "Hearthstone_2026_12_19_12_00_00").exists()
    assert not (tmp_path / "Hearthstone_2026_12_18_12_00_00").exists()
    assert just_touched.exists()

    # Combined wrapper works cleanly on missing/empty paths too
    comb = run_log_retention(tmp_path / "no_such_logs", tmp_path, now=now)
    assert comb["total_removed_items"] == 0
