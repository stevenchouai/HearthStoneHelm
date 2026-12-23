"""Tests verifying the clean `hpc-strategy-template` manifest, subprocess isolation, and real SimEnv."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from hpc_operator import SubprocessStrategyRunner
from hpc_protocol import CardEntityView, EntityRef, GameAction, GameObservation, PlayerSideView, load_manifest

TEMPLATE_DIR = Path(__file__).resolve().parents[1]


def test_template_manifest_and_subprocess_worker():
    m = load_manifest(TEMPLATE_DIR)
    assert m.id == "community.burn-mage-starter"
    assert m.entrypoint == "strategy:BurnMageStarterStrategy"
    assert m.default_deck.startswith("AAE")

    # Verify zero committed model/trajectory junk inside template dir
    assert not list(TEMPLATE_DIR.rglob("*.pt"))
    assert not list(TEMPLATE_DIR.rglob("*.jsonl.zst"))

    obs = GameObservation(
        phase="MAIN_ACTION",
        turn=4,
        is_my_turn=True,
        me=PlayerSideView(
            hero=CardEntityView(entity_id=1, card_type="HERO", health=30, max_health=30),
            mana=4,
            max_mana=4,
        ),
        opponent=PlayerSideView(
            hero=CardEntityView(entity_id=2, card_type="HERO", health=10, max_health=30),
        ),
        legal_actions=(
            GameAction.attack(
                EntityRef(zone="OWN_BOARD", slot=0, entity_id=10),
                EntityRef(zone="ENEMY_HERO", slot=0, entity_id=2),
            ),
            GameAction.end_turn(),
        ),
    )
    runner = SubprocessStrategyRunner(TEMPLATE_DIR)
    try:
        runner.start()
        trace = runner.decide(obs)
        assert trace.action.type == "ATTACK"
        assert trace.action.target is not None and trace.action.target.zone == "ENEMY_HERO"
    finally:
        runner.close()


def test_template_plays_real_fasterstone_paired_eval():
    import importlib.util
    from hpc_sim_pilot import evaluate_paired, resolve_dotnet_cli

    if not resolve_dotnet_cli():
        pytest.skip(".NET 10 SDK not installed")

    spec = importlib.util.spec_from_file_location("hpc_template_strategy", TEMPLATE_DIR / "strategy.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    BurnMageStarterStrategy = mod.BurnMageStarterStrategy

    report = evaluate_paired(
        BurnMageStarterStrategy(),
        deck1="打脸法",
        deck2="海盗战",
        num_seeds=1,
        first_seed=777,
    )
    assert report["engine"] == "fasterstone-net10"
    assert report["games"] == 2
    assert report["games_per_sec"] > 0
