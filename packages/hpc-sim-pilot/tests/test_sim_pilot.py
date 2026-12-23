"""Unit tests for `hpc-sim-pilot` real migrated modules, guards, and shims."""

from __future__ import annotations

from pathlib import Path

from hpc_sim_pilot import (
    check_and_rebuild_experiment_dll,
    probe_hardware_acceleration,
    resolve_workspace_roots,
    upstream_patch_status,
)


def test_workspace_roots_and_hardware_probe():
    proj, runtime_root, pilot = resolve_workspace_roots()
    assert proj.is_dir()
    assert runtime_root.is_dir()
    assert pilot.is_dir()
    assert pilot == proj / "packages" / "hpc-sim-pilot" / "vendor" / "HearthPilot"

    hw = probe_hardware_acceleration()
    assert hw.recommended_device in ("cuda", "mps", "cpu")
    assert hw.platform in ("darwin", "windows", "linux")


def test_canonical_sim_pilot_modules_import_cleanly():
    import hpc_sim_pilot.advisor as canonical_advisor
    import hpc_sim_pilot.deck_utils as canonical_deck
    import hpc_sim_pilot.planner as canonical_planner
    import hpc_sim_pilot.training_service as canonical_ts
    import hpc_sim_pilot.training_worker as canonical_tw

    assert hasattr(canonical_planner, "HearthPilotPlanner")
    assert hasattr(canonical_advisor, "ReadOnlyAdvisor")
    assert hasattr(canonical_deck, "preview_builtin_or_custom_deck")
    assert hasattr(canonical_ts, "HearthPilotTrainingService")
    assert hasattr(canonical_tw, "main")


def test_dll_guard_detects_source_change_and_triggers_rebuild(tmp_path: Path):
    exp_dir = tmp_path / "exp"
    fs_dir = tmp_path / "fasterstone"
    exp_dir.mkdir()
    fs_dir.mkdir()
    (exp_dir / "Experiment.csproj").write_text("<Project />", encoding="utf-8")
    cs = exp_dir / "Sample.cs"
    cs.write_text("class A {}", encoding="utf-8")
    dll = exp_dir / "bin" / "Release" / "net10.0" / "Experiment.dll"

    calls: list[list[str]] = []

    def fake_build(cmd: list[str], cwd: Path) -> tuple[int, str]:
        calls.append(cmd)
        dll.parent.mkdir(parents=True, exist_ok=True)
        dll.write_bytes(b"MZ")
        return 0, "Build succeeded."

    st1 = check_and_rebuild_experiment_dll(tmp_path, auto_rebuild=True, run_cmd=fake_build)
    assert st1.rebuilt is True and st1.rebuild_ok is True
    assert len(calls) == 1

    st2 = check_and_rebuild_experiment_dll(tmp_path, auto_rebuild=True, run_cmd=fake_build)
    assert st2.rebuilt is False and st2.is_stale is False
    assert len(calls) == 1

    cs.write_text("class A { int x; }", encoding="utf-8")
    st3 = check_and_rebuild_experiment_dll(tmp_path, auto_rebuild=True, run_cmd=fake_build)
    assert st3.rebuilt is True and st3.rebuild_ok is True
    assert len(calls) == 2


def test_upstream_patch_status_reports_clean_hearthpilot_submodule():
    proj, _, _ = resolve_workspace_roots()
    st = upstream_patch_status(proj, "HearthPilot")
    assert st["ok"] is True
    assert len(st["head"]) >= 7


def test_real_fasterstone_sim_env_plays_full_standard_match(tmp_path: Path):
    """End-to-end proof: real .NET 10 FasterStone engine runs authentic Standard deckstrings (zero toy sim)."""
    import pytest
    from hpc_sim_pilot import HearthstoneSimEnv, evaluate_paired, resolve_dotnet_cli
    from hpc_strategies import create_builtin_strategy

    if not resolve_dotnet_cli():
        pytest.skip(".NET 10 SDK not installed on host")

    # Real Standard deckstrings (打脸法 vs 艾雅贼) on FasterStone .NET 10
    with HearthstoneSimEnv() as env:
        decks = env.list_builtin_decks()
        assert "打脸法" in decks and "艾雅贼" in decks
        obs = env.reset(deck1=decks["打脸法"], deck2=decks["艾雅贼"], seed=2026, agent_seat=1)
        assert obs.game_format == "STANDARD"
        assert obs.me is not None and obs.me.hero_class == "MAGE"
        assert obs.opponent is not None and obs.opponent.hero_class == "ROGUE"
        assert obs.metadata.get("engine") == "fasterstone-net10"
        assert obs.legal_actions is not None and len(obs.legal_actions) >= 1

    # Full paired evaluation (same seed, both seats) + real .jsonl.zst trajectory output
    strat = create_builtin_strategy("rule:tempo")
    report = evaluate_paired(
        strat,
        deck1="打脸法",
        deck2="艾雅贼",
        num_seeds=1,
        first_seed=2026,
        record_dir=tmp_path / "traj",
    )
    assert report["engine"] == "fasterstone-net10"
    assert report["games"] == 2
    assert report["wins"] + report["losses"] + report["draws"] == 2
    assert report["avg_turns"] >= 4
    traj_files = list((tmp_path / "traj").glob("*.jsonl*"))
    assert len(traj_files) == 2

