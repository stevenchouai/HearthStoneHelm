"""Comprehensive unit, stress, and migration-identity tests for `hpc-operator`."""

from __future__ import annotations

import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_operator import (
    HearthstoneLiveEnv,
    PluginRegistryManager,
    ProtocolEngineBridge,
    SubprocessStrategyRunner,
    game_action_to_proposed_action,
    is_safe_browser_port,
    observation_from_strategy_state,
    pick_safe_port,
)
from hpc_operator.cli import replay_power_log_file
from hpc_protocol import (
    CardEntityView,
    DecisionTrace,
    EntityRef,
    GameAction,
    GameObservation,
    PlayerSideView,
    StrategyProvider,
)


class _DummyFallback(StrategyProvider):
    provider_id = "dummy:fallback"

    def decide(self, obs: GameObservation) -> DecisionTrace:
        return DecisionTrace(action=GameAction.end_turn(), winrate=0.52, reason="fast-fallback", provider_id=self.provider_id)


def _sample_obs(*, turn: int = 4, phase: str = "MAIN_ACTION", rope_sec: float | None = 50.0, rope_burning: bool = False) -> GameObservation:
    me = PlayerSideView(
        player_id=1,
        hero_class="MAGE",
        hero=CardEntityView(entity_id=11, name_zh="吉安娜", card_type="HERO", health=28, max_health=30),
        mana=4,
        max_mana=4,
        hand=(CardEntityView(slot=0, entity_id=101, card_id="CORE_CS2_029", name_zh="火球术", card_type="SPELL", cost=4, can_use=True),),
        hand_count=1,
        board=(CardEntityView(slot=0, entity_id=201, card_id="CS2_120", name_zh="淡水鳄", card_type="MINION", atk=2, health=3, max_health=3, can_attack=True),),
    )
    opp = PlayerSideView(
        player_id=2,
        hero_class="WARRIOR",
        hero=CardEntityView(entity_id=22, name_zh="加尔鲁什", card_type="HERO", health=12, max_health=30),
        board=(),
    )
    legal = (
        GameAction.play_card(0, entity_id=101, card_id="CORE_CS2_029", name="火球术", target=EntityRef(zone="ENEMY_HERO", slot=0, entity_id=22), label="火球术->敌方英雄"),
        GameAction.attack(EntityRef(zone="OWN_BOARD", slot=0, entity_id=201), EntityRef(zone="ENEMY_HERO", slot=0, entity_id=22), label="淡水鳄->敌方英雄"),
        GameAction.end_turn(),
    )
    return GameObservation(
        match_id="op-test-1",
        log_revision=turn * 10,
        phase=phase,  # type: ignore[arg-type]
        turn=turn,
        is_my_turn=True,
        rope_remaining_sec=rope_sec,
        rope_burning=rope_burning,
        me=me,
        opponent=opp,
        legal_actions=legal,
    )


def test_safe_port_skips_chromium_unsafe_ports():
    assert not is_safe_browser_port(6000)
    assert not is_safe_browser_port(6665)
    port = pick_safe_port(preferred=6000)
    assert is_safe_browser_port(port)


def test_subprocess_runner_no_deadlock_over_300kb_stderr(tmp_path: Path):
    """Regression proof: >64KB plugin stderr must NEVER deadlock the pipe."""
    (tmp_path / "hpc.toml").write_text(
        '[strategy]\nid = "stress.noisy"\nname = "Noisy Stress"\nentrypoint = "strategy:NoisyStress"\n',
        encoding="utf-8",
    )
    (tmp_path / "strategy.py").write_text(
        "import sys\n"
        "from hpc_protocol import DecisionTrace, GameAction, StrategyProvider\n"
        "class NoisyStress(StrategyProvider):\n"
        "    def decide(self, obs):\n"
        "        # Emit >300KB of stderr noise (5x macOS/Linux pipe buffer)\n"
        "        chunk = 'X' * 1024 + '\\n'\n"
        "        for _ in range(320):\n"
        "            sys.stderr.write(chunk)\n"
        "        sys.stderr.flush()\n"
        "        return DecisionTrace(action=GameAction.end_turn(), reason=f'ok-t{obs.turn}')\n",
        encoding="utf-8",
    )
    runner = SubprocessStrategyRunner(tmp_path, timeout_ms=5000)
    try:
        runner.start()
        trace = runner.decide(_sample_obs(turn=5))
        assert trace.action.type == "END_TURN"
        assert trace.reason == "ok-t5"
        assert len(runner.recent_stderr()) > 0
    finally:
        runner.close()


def test_subprocess_runner_discards_stale_timed_out_response(tmp_path: Path):
    """Regression proof: delayed response from timed-out Turn 1 cannot corrupt Turn 2."""
    (tmp_path / "hpc.toml").write_text(
        '[strategy]\nid = "stress.stale"\nname = "Stale Response Test"\nentrypoint = "strategy:StaleBot"\n',
        encoding="utf-8",
    )
    (tmp_path / "strategy.py").write_text(
        "import time\n"
        "from hpc_protocol import DecisionTrace, GameAction, StrategyProvider\n"
        "class StaleBot(StrategyProvider):\n"
        "    def decide(self, obs):\n"
        "        if obs.turn == 1:\n"
        "            time.sleep(0.6)\n"
        "            return DecisionTrace(action=GameAction.end_turn(), reason='STALE-TURN-1')\n"
        "        return DecisionTrace(action=GameAction.end_turn(), reason='FRESH-TURN-2')\n",
        encoding="utf-8",
    )
    runner = SubprocessStrategyRunner(tmp_path, timeout_ms=250, fallback_provider=_DummyFallback())
    try:
        runner.start()
        t1 = runner.decide(_sample_obs(turn=1))
        assert "兜底" in t1.reason
        # Give Turn 1's delayed reply time to arrive in stdout reader and be discarded
        time.sleep(0.55)
        t2 = runner.decide(_sample_obs(turn=2))
        assert t2.reason == "FRESH-TURN-2"
    finally:
        runner.close()


def test_plugin_registry_zip_slip_blocked_and_valid_zip_lifecycle(tmp_path: Path):
    reg = PluginRegistryManager(tmp_path / "plugins_home")

    # 1. Malicious Zip Slip must be rejected
    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwned")
    with pytest.raises(ValueError, match="安全拦截"):
        reg.import_zip_package(bad_zip)

    # 2. Valid zip mounts, creates provider, reloads, and removes cleanly
    good_zip = tmp_path / "bot.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr(
            "mybot/hpc.toml",
            '[strategy]\nid = "zip.bot"\nname = "Zip Bot"\nentrypoint = "strategy:Bot"\n',
        )
        zf.writestr(
            "mybot/strategy.py",
            "from hpc_protocol import DecisionTrace, GameAction, StrategyProvider\n"
            "class Bot(StrategyProvider):\n"
            "    def decide(self, obs):\n"
            "        return DecisionTrace(action=GameAction.end_turn(), reason='from-zip')\n",
        )
    rec = reg.import_zip_package(good_zip)
    assert rec.key == "ext:zip.bot"
    prov = reg.create_provider(rec.key)
    try:
        tr = prov.decide(_sample_obs())
        assert tr.reason == "from-zip"
    finally:
        prov.close()
    assert reg.remove_plugin(rec.key, delete_files=True) is True
    assert reg.get_plugin(rec.key) is None


def test_entity_id_drift_proof_relocation_and_vanish_abort():
    # Entity 102 shifted from slot 0 to slot 2 (1-based slot 3) due to draws
    state = SimpleNamespace(
        my_hand_cards=[
            SimpleNamespace(entity_id=100, card_id="A"),
            SimpleNamespace(entity_id=101, card_id="B"),
            SimpleNamespace(entity_id=102, card_id="CORE_CS2_029"),
        ],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
    )
    act = GameAction.play_card(0, entity_id=102, card_id="CORE_CS2_029")
    proposed = game_action_to_proposed_action(act, state)
    assert proposed is not None
    assert proposed.source is not None and proposed.source.index == 3

    # Vanished entity must safely return None (no misclick!)
    vanished = GameAction.play_card(0, entity_id=999, card_id="MISSING")
    assert game_action_to_proposed_action(vanished, state) is None


def test_live_env_advise_actuate_and_real_power_log_replay():
    obs = _sample_obs(turn=4)
    executed: list[GameAction] = []
    env = HearthstoneLiveEnv(
        mode="actuate",
        observer=lambda: obs,
        actuator=lambda act, _o: (executed.append(act), True)[1],
    )
    trace, info = env.run_single_step(_DummyFallback())
    assert trace is not None
    assert info["executed"] is True
    assert executed[0].type == "END_TURN"

    # Real fixture replay via migrated LogState parser
    fixture = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    view = replay_power_log_file(fixture)
    assert view["turn"] >= 1
    assert "me" in view and "opponent" in view


def test_canonical_operator_modules_and_assets_resolve_cleanly():
    import hpc_operator.actuator.click_driver as canon_click
    import hpc_operator.actuator.fsm_action as canon_fsm
    import hpc_operator.perception.config as canon_config
    from hpc_operator.paths import resolve_card_rules_path, resolve_cards_json_path

    assert hasattr(canon_fsm, "get_decision_engine")
    assert hasattr(canon_config, "strategy_options")
    assert hasattr(canon_click, "side_point")
    assert resolve_cards_json_path().is_file()
    assert resolve_card_rules_path().is_file()
