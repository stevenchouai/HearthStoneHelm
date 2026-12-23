"""End-to-end SDK desktop engine integration, portless JSON-RPC stdio, & packaging smoke tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine import plugins as engine_plugins
from engine import state as engine_state
from hpc_operator.actuator import fsm_action
from hpc_operator.perception import config
from hpc_operator.runtime import sdk_host

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def isolated_engine_sdk(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "ui_config.json"
    cfg_file.write_text(
        json.dumps({"name": "Tester#1234", "log_root": str(tmp_path)}, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_file)
    monkeypatch.setattr(engine_state, "CONFIG_PATH", cfg_file)
    monkeypatch.setenv("HPC_PLUGINS_DIR", str(tmp_path / "plugins"))
    sdk_host._REGISTRY_SINGLETON = None
    sdk_host._REGISTRY_HOME = None
    old_engine = fsm_action._decision_engine
    old_key = fsm_action._decision_engine_strategy
    fsm_action._decision_engine = None
    fsm_action._decision_engine_strategy = None
    yield tmp_path
    if fsm_action._decision_engine is not None:
        try:
            fsm_action._decision_engine.close()
        except Exception:
            pass
    fsm_action._decision_engine = old_engine
    fsm_action._decision_engine_strategy = old_key
    sdk_host._REGISTRY_SINGLETON = None
    sdk_host._REGISTRY_HOME = None


def test_desktop_engine_plugins_lifecycle_and_no_mcp(isolated_engine_sdk: Path):
    # 1. Overview contains built-in rules and zero MCP hosting fields
    ov = engine_plugins.api_plugins_overview()
    assert ov["ok"] is True
    assert any(r["key"] == "rule:tempo" for r in ov["builtin_rules"])
    assert "mcp_hosting" not in ov

    # 2. Mount local plugin dir and run decision through fsm_action.get_decision_engine
    plugin_dir = isolated_engine_sdk / "my_plugin"
    plugin_dir.mkdir()
    (plugin_dir / "hpc.toml").write_text(
        '[strategy]\nid = "demo.local"\nname = "本地测试策略"\nversion = "0.1.0"\nentrypoint = "strategy:LocalBot"\n',
        encoding="utf-8",
    )
    (plugin_dir / "strategy.py").write_text(
        "from hpc_protocol import DecisionTrace, GameAction, StrategyProvider\n"
        "class LocalBot(StrategyProvider):\n"
        "    def decide(self, obs):\n"
        "        return DecisionTrace(action=GameAction.end_turn(), winrate=0.77, reason='本地插件收尾')\n",
        encoding="utf-8",
    )

    mounted, code = engine_plugins.api_plugins_mount_dir({"path": str(plugin_dir), "activate": True})
    assert code == 200 and mounted["ok"] is True
    assert config.strategy_setting() == "ext:demo.local"

    engine = fsm_action.get_decision_engine("ext:demo.local")
    dummy_state = SimpleNamespace(
        game_num_turns_in_play=3,
        is_my_turn=True,
        is_end=False,
        game_step="MAIN_ACTION",
        log_revision=33,
        my_total_mana=3,
        my_used_mana=0,
        my_temp_mana=0,
        my_last_mana=3,
        my_hand_cards=[],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id=11, health=30, max_health=30, damage=0, armor=0, attack=0),
        oppo_hero=SimpleNamespace(entity_id=22, health=30, max_health=30, damage=0, armor=0, attack=0),
    )
    actions, score = engine.plan(dummy_state)
    assert len(actions) == 1
    assert abs(score - 0.77) < 1e-6

    # 3. Reload & remove cleanly
    reloaded, code = engine_plugins.api_plugins_reload({"key": "ext:demo.local"})
    assert code == 200 and reloaded["ok"] is True
    removed, code = engine_plugins.api_plugins_remove({"key": "ext:demo.local"})
    assert code == 200 and removed["ok"] is True

    # 4. Zip import API & Zip Slip rejection (supports zero-copy file_path or raw_bytes)
    bad_zip = isolated_engine_sdk / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../hack.txt", "nope")
    res_bad, code_bad = engine_plugins.api_plugins_import_zip({"file_path": str(bad_zip)})
    assert code_bad == 400 and res_bad["ok"] is False


def test_portless_json_rpc_stdio_engine_subprocess(tmp_path: Path):
    """End-to-end proof: desktop/engine/rpc_server.py serves NDJSON over stdio with zero ports."""
    env = dict(os.environ)
    env["HPC_HOME"] = str(tmp_path)
    env["HPC_PROJECT_ROOT"] = str(REPO_ROOT)
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "desktop" / "engine" / "rpc_server.py"), "--no-autostart"],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        ready_line = proc.stdout.readline()
        ready = json.loads(ready_line)
        assert ready["type"] == "ready"
        assert isinstance(ready["pid"], int) and ready["pid"] > 0
        if os.name == "nt":
            # Windows uv/venv python.exe shim spawns the real python.exe as a child process.
            import psutil

            assert ready["pid"] == proc.pid or psutil.Process(ready["pid"]).ppid() == proc.pid
        else:
            assert ready["pid"] == proc.pid

        # Send 3 requests concurrently to verify thread-pool dispatch + fd-1 isolation
        requests = [
            {"id": 1, "method": "GET", "path": "/api/version"},
            {"id": 2, "method": "GET", "path": "/api/plugins"},
            {"id": 3, "method": "GET", "path": "/api/status"},
        ]
        for req in requests:
            proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        proc.stdin.flush()

        responses: dict[int, dict] = {}
        for _ in requests:
            raw = proc.stdout.readline()
            frame = json.loads(raw)
            responses[frame["id"]] = frame

        assert responses[1]["status"] == 200
        assert "version" in responses[1]["data"]

        assert responses[2]["status"] == 200
        builtin_keys = [r["key"] for r in responses[2]["data"]["builtin_rules"]]
        assert {"rule:tempo", "rule:aggro", "rule:control", "rule:midrange"}.issubset(builtin_keys)
        assert "mcp_hosting" not in responses[2]["data"]

        assert responses[3]["status"] == 200
        assert responses[3]["data"]["hotkey_label"] == "Ctrl+Q"

        # Graceful shutdown via priority lane
        proc.stdin.write(json.dumps({"id": 99, "method": "POST", "path": "/api/serve/stop"}) + "\n")
        proc.stdin.flush()
        stop_frame = json.loads(proc.stdout.readline())
        assert stop_frame["id"] == 99 and stop_frame["data"]["ok"] is True
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_electron_packaging_config_and_cold_start_import_smoke(tmp_path: Path):
    """Prove packaged Electron `runtime-workspace` imports all 4 SDK packages & desktop/engine cleanly with ZERO `hslegend-arriver`."""
    pkg_json = json.loads((REPO_ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
    extra = pkg_json["build"]["extraResources"]
    assert any(item.get("from") == "../packages" and item.get("to") == "backend/packages" for item in extra)
    assert any(item.get("from") == "engine" and item.get("to") == "backend/desktop/engine" for item in extra)
    assert not any("hslegend-arriver" in str(item.get("from", "")) for item in extra)
    assert not (REPO_ROOT / "hslegend-arriver").exists()
    assert not (REPO_ROOT / "HearthPilot").exists()

    # Simulate an isolated packaged runtime-workspace outside the git checkout
    ws = tmp_path / "runtime-workspace"
    ws.mkdir()
    shutil.copy2(REPO_ROOT / "pyproject.toml", ws / "pyproject.toml")
    shutil.copytree(
        REPO_ROOT / "desktop" / "engine",
        ws / "desktop" / "engine",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(
        REPO_ROOT / "packages",
        ws / "packages",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "bin", "obj", "fasterstone", "goldens", "*.pt", "*.jsonl.zst"),
    )

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "HPC_PROJECT_ROOT", "HPC_HOME", "HPC_PILOT_DIR")
    }
    env["PYTHONUTF8"] = "1"
    env["HPC_PROJECT_ROOT"] = str(ws)
    env["HPC_HOME"] = str(ws)
    probe = (
        "import sys; sys.path.insert(0, 'desktop'); "
        "from engine import rpc_server, plugins, state, system; "
        "import hpc_protocol, hpc_operator, hpc_strategies, hpc_sim_pilot; "
        "from hpc_operator.paths import resolve_cards_json_path; "
        "assert 'runtime-workspace' in hpc_operator.__file__, hpc_operator.__file__; "
        "assert resolve_cards_json_path().is_file(); "
        "assert any(r['key'] == 'rule:tempo' for r in plugins.api_plugins_overview()['builtin_rules']); "
        "print('COLD_START_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", probe],
        cwd=str(ws),
        env=env,
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc.returncode == 0, f"Cold-start failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "COLD_START_OK" in proc.stdout


def test_real_strategy_entities_str_entity_id_board_entry_and_adapt_roundtrip():
    """Regression: real `StrategyEntity` uses `str` entity_id and `ordered_board` yields `BoardEntry`."""
    from hpc_operator.core.adapters.legacy.actions import (
        AttackAction,
        DiscoverChoiceAction,
        HeroPowerAction,
        PlayCardAction,
        UseLocationAction,
    )
    from hpc_operator.core.adapters.legacy.recommendation import adapt_action
    from hpc_operator.perception.observation_adapter import (
        game_action_to_proposed_action,
        observation_from_strategy_state,
    )
    from hpc_operator.perception.strategy_entity import (
        StrategyHero,
        StrategyHeroPower,
        StrategyLocation,
        StrategyMinion,
        StrategySpell,
        StrategyWeapon,
    )
    from hpc_protocol import EntityRef, GameAction, GameObservation

    hand_minion = StrategyMinion(
        entity_id="16",
        card_id="BE_193",
        zone="HAND",
        zone_pos=1,
        current_cost=1,
        overload=0,
        is_mine=True,
        attack=2,
        max_health=3,
    )
    hand_spell = StrategySpell(
        entity_id="22",
        card_id="BE_208",
        zone="HAND",
        zone_pos=2,
        current_cost=2,
        overload=0,
        is_mine=True,
    )
    my_board_minion = StrategyMinion(
        entity_id="26",
        card_id="EDR_849",
        zone="PLAY",
        zone_pos=1,
        current_cost=2,
        overload=0,
        is_mine=True,
        attack=6,
        max_health=4,
        life_steal=1,
        exhausted=0,
        num_turns_in_play=2,
    )
    my_location = StrategyLocation(
        entity_id="31",
        card_id="TLC_451",
        zone="PLAY",
        zone_pos=2,
        current_cost=2,
        overload=0,
        is_mine=True,
        max_health=3,
        damage=1,
        action_cooldown=0,
        exhausted=0,
    )
    opp_taunt = StrategyMinion(
        entity_id="34",
        card_id="CS2_182",
        zone="PLAY",
        zone_pos=1,
        current_cost=4,
        overload=0,
        is_mine=False,
        attack=3,
        max_health=10,
        taunt=1,
        exhausted=1,
    )
    my_hero = StrategyHero(
        entity_id="64",
        card_id="HERO_06",
        zone="PLAY",
        zone_pos=0,
        current_cost=0,
        overload=0,
        is_mine=True,
        max_health=30,
        damage=5,
        armor=8,
        attack=2,
        exhausted=0,
    )
    opp_hero = StrategyHero(
        entity_id="66",
        card_id="HERO_08",
        zone="PLAY",
        zone_pos=0,
        current_cost=0,
        overload=0,
        is_mine=False,
        max_health=30,
        damage=0,
        armor=4,
    )
    my_hp = StrategyHeroPower(
        entity_id="65",
        card_id="HERO_06bp",
        zone="PLAY",
        zone_pos=0,
        current_cost=2,
        overload=0,
        is_mine=True,
        exhausted=0,
    )
    my_weapon = StrategyWeapon(
        entity_id="70",
        card_id="CS2_091",
        zone="PLAY",
        zone_pos=0,
        current_cost=1,
        overload=0,
        is_mine=True,
        attack=1,
        durability=4,
        damage=1,
    )
    state = SimpleNamespace(
        game_num_turns_in_play=8,
        is_my_turn=True,
        is_end=False,
        game_step="MAIN_ACTION",
        log_revision=108,
        my_player_id="1",
        my_total_mana=6,
        my_used_mana=1,
        my_temp_mana=0,
        my_last_mana=5,
        my_hand_cards=[hand_minion, hand_spell],
        my_minions=[my_board_minion],
        my_locations=[my_location],
        oppo_minions=[opp_taunt],
        oppo_locations=[],
        my_hero=my_hero,
        oppo_hero=opp_hero,
        my_hero_power=my_hp,
        my_hero_powers=[my_hp],
        oppo_hero_power=None,
        my_weapon=my_weapon,
        oppo_weapon=None,
        my_secrets=[],
        oppo_secrets=[object()],
        oppo_hand_card_num=4,
        discover_choice_count=None,
        discover_choice_pending=False,
        general_choice_cards={},
        general_choice_entity_ids={},
        power_options={},
    )

    # 1. Verify observation unwraps BoardEntry, normalizes entity_id to int, doesn't double-count armor, & reads location/weapon
    obs = GameObservation.from_dict(observation_from_strategy_state(state).to_dict())
    assert obs.me is not None and obs.opponent is not None
    assert [c.entity_id for c in obs.me.hand] == [16, 22]
    assert len(obs.me.board) == 2
    assert obs.me.board[0].entity_id == 26
    assert obs.me.board[0].atk == 6 and obs.me.board[0].health == 4
    assert obs.me.board[0].can_attack is True and obs.me.board[0].lifesteal is True
    assert obs.me.board[1].entity_id == 31
    assert obs.me.board[1].is_location is True and obs.me.board[1].can_use is True and obs.me.board[1].health == 2
    assert obs.opponent.board[0].entity_id == 34 and obs.opponent.board[0].taunt is True
    assert obs.me.hero.health == 25 and obs.me.hero.armor == 8 and obs.me.hero.can_attack is True
    assert obs.opponent.hero.health == 30 and obs.opponent.hero.armor == 4
    assert obs.me.weapon is not None and obs.me.weapon.atk == 1 and obs.me.weapon.health == 3
    assert obs.opponent.secret_count == 1

    # 2. Subprocess/JSON returns int entity_id; relocation against str StrategyEntity.entity_id MUST succeed & adapt!
    play_act = GameAction.from_dict(
        GameAction.play_card(0, entity_id=16, card_id="BE_193", name="膨水鳐", board_position=2).to_dict()
    )
    play_prop = game_action_to_proposed_action(play_act, state)
    assert play_prop is not None and play_prop.entity_id == "16"
    assert isinstance(adapt_action(play_prop, state).manual_action, PlayCardAction)

    atk_act = GameAction.from_dict(
        GameAction.attack(
            EntityRef(zone="OWN_BOARD", slot=0, entity_id=26, card_id="EDR_849"),
            EntityRef(zone="ENEMY_BOARD", slot=0, entity_id=34, card_id="CS2_182"),
        ).to_dict()
    )
    atk_prop = game_action_to_proposed_action(atk_act, state)
    assert atk_prop is not None and atk_prop.entity_id == "26" and atk_prop.target_entity_id == "34"
    assert isinstance(adapt_action(atk_prop, state).manual_action, AttackAction)

    loc_act = GameAction.from_dict(
        GameAction(
            type="ACTIVATE_OBJECT",
            source=EntityRef(zone="OWN_BOARD", slot=1, entity_id=31, card_id="TLC_451"),
        ).to_dict()
    )
    loc_prop = game_action_to_proposed_action(loc_act, state)
    assert loc_prop is not None
    assert isinstance(adapt_action(loc_prop, state).manual_action, UseLocationAction)

    hp_act = GameAction.from_dict(
        GameAction.use_hero_power(
            source=EntityRef(zone="OWN_HERO_POWER", slot=0, entity_id=65, card_id="HERO_06bp")
        ).to_dict()
    )
    hp_prop = game_action_to_proposed_action(hp_act, state)
    assert hp_prop is not None and hp_prop.entity_id == "65"
    assert isinstance(adapt_action(hp_prop, state).manual_action, HeroPowerAction)

    # 3. Real StrategyState discover choice cards (`general_choice_cards` dict) map into ChoiceOptionView & adapt
    state.discover_choice_count = 3
    state.general_choice_cards = {0: "BE_193", 1: "EDR_849", 2: "BE_208"}
    state.general_choice_entity_ids = {0: "201", 1: "202", 2: "203"}
    choice_obs = GameObservation.from_dict(observation_from_strategy_state(state).to_dict())
    assert choice_obs.phase == "CHOICE"
    assert [(o.slot, o.entity_id, o.card_id) for o in choice_obs.choice_options] == [
        (0, 201, "BE_193"),
        (1, 202, "EDR_849"),
        (2, 203, "BE_208"),
    ]
    choose_prop = game_action_to_proposed_action(GameAction.choose_option(1, choice_card_id="EDR_849"), state)
    assert choose_prop is not None
    assert isinstance(adapt_action(choose_prop, state).manual_action, DiscoverChoiceAction)

    # 4. Timeline Rewind prompt (Power.log slot 0=TIME_000ta Keep / slot 1=TIME_000tb Rewind, reversed from screen UI)
    state.discover_choice_count = 2
    state.general_choice_cards = {0: "TIME_000ta", 1: "TIME_000tb"}
    state.general_choice_entity_ids = {0: "132", 1: "133"}
    tl_obs = GameObservation.from_dict(observation_from_strategy_state(state).to_dict())
    assert tl_obs.phase == "CHOICE" and tl_obs.choice_kind == "REWIND"
    rewind_prop = game_action_to_proposed_action(GameAction.choose_option(1, label="选择我方2号位卡牌"), state)
    assert rewind_prop is not None
    assert rewind_prop.raw_instruction == "时间线：回溯（点左侧「回溯」）"
    rewind_adapted = adapt_action(rewind_prop, state).manual_action
    assert isinstance(rewind_adapted, DiscoverChoiceAction) and rewind_adapted.timeline_card_id == "TIME_000tb"
    keep_prop = game_action_to_proposed_action(GameAction.choose_option(0, label="选择我方1号位卡牌"), state)
    assert keep_prop is not None
    assert keep_prop.raw_instruction == "时间线：维持（点右侧「维持」）"
    keep_adapted = adapt_action(keep_prop, state).manual_action
    assert isinstance(keep_adapted, DiscoverChoiceAction) and keep_adapted.timeline_card_id == "TIME_000ta"


def test_sdk_readonly_advisor_publishes_live_advice_and_ignores_log_noise(tmp_path: Path):
    """SdkReadOnlyAdvisor produces non-empty live recommendations without flickering on trivial log lines."""
    fixture = (REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log").read_bytes()
    session = tmp_path / "Hearthstone_2026_12_20_00_10_00"
    session.mkdir()
    log = session / "Power.log"
    log.write_bytes(b"".join(fixture.splitlines(keepends=True)[:90]))

    emitted: list[str] = []
    advisor = sdk_host.SdkReadOnlyAdvisor(tmp_path, "rule:tempo", emitted.append)
    try:
        advisor.poll()
        assert advisor.match is not None
        assert advisor.match["turn"] == 3
        assert advisor.match["our_turn"] is True
        rec = advisor.match["recommendation"]
        assert rec and "[策略推荐] T3 当前推荐：" in rec

        before_count = len(emitted)
        with log.open("ab") as fh:
            fh.write(
                b"D 23:00:09.0000000 GameState.DebugPrintPower() - "
                b"TAG_CHANGE Entity=GameEntity tag=NUM_OPTIONS_PLAYED_THIS_TURN value=0 \n"
            )
        advisor.poll()
        assert advisor.match["recommendation"] == rec
        assert len(emitted) == before_count

        with log.open("ab") as fh:
            fh.write(
                b"D 23:00:11.0000000 GameState.DebugPrintPower() - "
                b"TAG_CHANGE Entity=GameEntity tag=STATE value=COMPLETE \n"
            )
        advisor.poll()
        assert advisor.match is None
    finally:
        advisor.close()


def test_protocol_engine_bridge_respects_blocked_action_keys():
    """ProtocolEngineBridge skips blacklisted actions, tries candidates, and safely falls back to END_TURN."""
    from types import SimpleNamespace

    from hpc_operator.core.domain.recommendation import ActionKind
    from hpc_operator.perception.observation_adapter import observation_from_strategy_state
    from hpc_operator.runtime.bridge import ProtocolEngineBridge
    from hpc_protocol import CandidateScore, DecisionTrace, EntityRef, GameAction, StrategyProvider

    card1 = SimpleNamespace(entity_id="30", card_id="CATA_136", cardtype="SPELL", current_cost=1, name="艾萨拉的胜利", zone_pos=1)
    card2 = SimpleNamespace(entity_id="31", card_id="GAME_005", cardtype="SPELL", current_cost=0, name="幸运币", zone_pos=2)
    state = SimpleNamespace(
        is_end=False,
        is_my_turn=True,
        game_step="MAIN_ACTION",
        game_num_turns_in_play=2,
        game_generation=1,
        log_revision=10,
        my_player_id="1",
        oppo_player_id="2",
        my_total_mana=1,
        my_used_mana=0,
        my_temp_mana=0,
        my_last_mana=1,
        my_hand_cards=[card1, card2],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=SimpleNamespace(entity_id="68", card_id="HERO_06", cardtype="HERO", health=30, max_health=30, armor=0, attack=0, name="克苏恩"),
        oppo_hero=SimpleNamespace(entity_id="69", card_id="HERO_02", cardtype="HERO", health=30, max_health=30, armor=0, attack=0, name="萨尔"),
        my_hero_power=SimpleNamespace(entity_id="70", card_id="HERO_06bp", cardtype="HERO_POWER", current_cost=2, exhausted=False, name="变形"),
        oppo_hero_power=None,
        my_weapon=None,
        oppo_weapon=None,
        my_secrets=[],
        oppo_secrets=[],
        oppo_secret_num=0,
        my_deck_card_num=25,
        oppo_deck_card_num=25,
        oppo_hand_card_num=4,
        discover_choice_count=None,
        general_choice_cards={},
        general_choice_entity_ids={},
        blocked_action_keys=set(),
    )

    play_c1 = GameAction.play_card(0, entity_id=30, card_id="CATA_136", label="打出手牌1号法术（艾萨拉的胜利）")
    play_c2 = GameAction.play_card(1, entity_id=31, card_id="GAME_005", label="打出手牌2号法术（幸运币）")

    class StubProvider(StrategyProvider):
        provider_id = "stub"

        def __init__(self, trace: DecisionTrace) -> None:
            self._trace = trace
            self.last_obs = None

        def decide(self, obs):
            self.last_obs = obs
            return self._trace

    # 1) Unblocked -> returns play_c1 normally
    logs: list[str] = []
    p1 = StubProvider(DecisionTrace(action=play_c1, candidates=(CandidateScore(label="coin", action=play_c2),)))
    bridge = ProtocolEngineBridge(p1, strategy_key="ext:stub", report=logs.append)
    actions, _ = bridge.plan(state)
    assert len(actions) == 1 and actions[0].entity_id == "30"

    # 2) Blacklist untargeted play_c1 -> observation filters that exact action from legal_actions AND bridge picks candidate play_c2
    state.blocked_action_keys = {bridge.identity_key(state, actions[0])}
    obs = observation_from_strategy_state(state)
    assert obs.metadata.get("blocked_action_keys")
    assert all(
        not (a.type == "PLAY_CARD" and a.source and a.source.entity_id == 30 and a.target is None)
        for a in (obs.legal_actions or ())
    )

    actions2, _ = bridge.plan(state)
    assert len(actions2) == 1 and actions2[0].entity_id == "31"
    assert any("改用备选" in msg for msg in logs)

    # 3) No candidates (like external rule engine) & primary is blacklisted -> safely falls back to END_TURN
    logs.clear()
    p2 = StubProvider(DecisionTrace(action=play_c1))
    bridge2 = ProtocolEngineBridge(p2, strategy_key="ext:stub2", report=logs.append)
    actions3, _ = bridge2.plan(state)
    assert len(actions3) == 1 and actions3[0].action == ActionKind.END_TURN
    assert any("安全结束回合" in msg for msg in logs)


def test_rewind_reset_game_resolves_updated_choice_cards_and_clears_consumed():
    """After Rewind (RESET_GAME), reused entity IDs get their real new CardIDs and do not stall on already_consumed."""
    from types import SimpleNamespace

    from hpc_operator.core.adapters.legacy.recommendation import adapt_action
    from hpc_operator.core.application.consumed_actions import ConsumedActionStore
    from hpc_operator.core.application.recommendation_flow import FlowStepStatus, RecommendationFlow
    from hpc_operator.core.domain.recommendation import ActionKind, ProposedAction, SlotRef
    from hpc_operator.perception import log_op
    from hpc_operator.perception.log_state import LogState, update_state
    from hpc_operator.perception.strategy import StrategyState

    # 1) Reproduce exact Hearthstone Rewind Power.log sequence:
    #    - Pre-rewind Discover id=3 with entity 100=CORE_GIL_623, 101=TIME_058, 102=EDR_849
    #    - Rewind chosen -> RESET_GAME
    #    - Post-rewind FULL_ENTITY - Updating reuses entity IDs 100/101/102 with NEW CardIDs
    #      TLC_246 (远古翼手龙), CORE_EX1_014 (穆克拉), DINO_421 (震地雷龙)
    #    - DebugPrintEntityChoices id=3 prints STALE pre-rewind cardId= inside [...]!
    sample_lines = [
        "D 01:36:01.0000000 GameState.DebugPrintPower() - CREATE_GAME",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -         tag=NUM_TURNS_IN_PLAY value=5",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -         tag=STEP value=MAIN_ACTION",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -         tag=RESOURCES value=3",
        "D 01:36:01.0000000 GameState.DebugPrintPower() -         tag=RESOURCES_USED value=3",
        "D 01:37:33.0000000 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=100 CardID=CORE_GIL_623",
        "D 01:37:33.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 01:37:33.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
        "D 01:37:33.0000000 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=101 CardID=TIME_058",
        "D 01:37:33.0000000 GameState.DebugPrintPower() -     FULL_ENTITY - Creating ID=102 CardID=EDR_849",
        "D 01:37:33.1000000 GameState.DebugPrintEntityChoices() - id=3 Player=P2 TaskList=171 ChoiceType=GENERAL CountMin=1 CountMax=1",
        "D 01:37:33.1000000 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=女巫森林灰熊 id=100 zone=SETASIDE zonePos=0 cardId=CORE_GIL_623 player=2]",
        "D 01:37:33.1000000 GameState.DebugPrintEntityChoices() -   Entities[1]=[entityName=渺小的振翅蝶 id=101 zone=SETASIDE zonePos=0 cardId=TIME_058 player=2]",
        "D 01:37:33.1000000 GameState.DebugPrintEntityChoices() -   Entities[2]=[entityName=梦缚迅猛龙 id=102 zone=SETASIDE zonePos=0 cardId=EDR_849 player=2]",
        "D 01:37:35.0000000 ChoiceCardMgr.WaitThenShowChoices() - id=3 BEGIN",
    ]
    log_state = LogState()
    for line in sample_lines:
        rec = log_op.parse_line(line)
        if rec is not None:
            update_state(log_state, rec)
    log_state.my_player_id = "2"
    log_state.oppo_player_id = "1"

    pre_snap = StrategyState(log_state)
    assert pre_snap.reset_count == 0
    assert pre_snap.general_choice_cards == {0: "CORE_GIL_623", 1: "TIME_058", 2: "EDR_849"}

    # Simulate Rewind -> RESET_GAME -> FULL_ENTITY Updating -> stale DebugPrintEntityChoices id=3
    rewind_lines = [
        "D 01:37:38.3000000 GameState.SendChoices() - id=3 ChoiceType=GENERAL",
        "D 01:37:41.0721070 GameState.DebugPrintPower() -     RESET_GAME",
        "D 01:37:41.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=5 ",
        "D 01:37:41.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
        "D 01:37:41.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=3 tag=CURRENT_PLAYER value=1 ",
        "D 01:37:41.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=3 tag=RESOURCES value=3 ",
        "D 01:37:41.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=3 tag=RESOURCES_USED value=3 ",
        "D 01:37:41.3718620 GameState.DebugPrintPower() -             FULL_ENTITY - Updating [entityName=女巫森林灰熊 id=100 zone=HAND zonePos=5 cardId=CORE_GIL_623 player=2] CardID=TLC_246",
        "D 01:37:41.3718620 GameState.DebugPrintPower() -             FULL_ENTITY - Updating [entityName=渺小的振翅蝶 id=101 zone=SETASIDE zonePos=0 cardId=TIME_058 player=2] CardID=CORE_EX1_014",
        "D 01:37:41.3718620 GameState.DebugPrintPower() -             FULL_ENTITY - Updating [entityName=梦缚迅猛龙 id=102 zone=SETASIDE zonePos=0 cardId=EDR_849 player=2] CardID=DINO_421",
        "D 01:37:41.3885210 GameState.DebugPrintEntityChoices() - id=3 Player=P2 TaskList=198 ChoiceType=GENERAL CountMin=1 CountMax=1",
        "D 01:37:41.3885210 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=女巫森林灰熊 id=100 zone=HAND zonePos=5 cardId=CORE_GIL_623 player=2]",
        "D 01:37:41.3885210 GameState.DebugPrintEntityChoices() -   Entities[1]=[entityName=渺小的振翅蝶 id=101 zone=SETASIDE zonePos=0 cardId=TIME_058 player=2]",
        "D 01:37:41.3885210 GameState.DebugPrintEntityChoices() -   Entities[2]=[entityName=梦缚迅猛龙 id=102 zone=SETASIDE zonePos=0 cardId=EDR_849 player=2]",
        "D 01:37:45.7888860 ChoiceCardMgr.WaitThenShowChoices() - id=3 BEGIN",
    ]
    for line in rewind_lines:
        rec = log_op.parse_line(line)
        if rec is not None:
            update_state(log_state, rec)

    post_snap = StrategyState(log_state)
    assert post_snap.reset_count == 1
    assert post_snap.discover_choice_count == 3
    assert post_snap.general_choice_cards == {0: "TLC_246", 1: "CORE_EX1_014", 2: "DINO_421"}
    assert post_snap.general_choice_entity_ids == {0: "100", 1: "101", 2: "102"}

    # 2) Verify RecommendationFlow clears consumed on reset_count advance so even identical
    #    (turn=5, choice_slot=1, entity_id=100) executes cleanly instead of looping already_consumed!
    pre_pa = ProposedAction(
        action_id="disc-1",
        frame_id="f1",
        created_at=0.0,
        turn_number=5,
        log_revision=10,
        raw_instruction="选择我方1号位卡牌",
        normalized_instruction="选择我方1号位卡牌",
        action=ActionKind.CHOOSE_DISCOVER,
        source=SlotRef("discover_slot", owner="friendly", index=1),
    )
    post_pa = ProposedAction(
        action_id="disc-2",
        frame_id="f2",
        created_at=0.0,
        turn_number=5,
        log_revision=20,
        raw_instruction="选择我方1号位卡牌",
        normalized_instruction="选择我方1号位卡牌",
        action=ActionKind.CHOOSE_DISCOVER,
        source=SlotRef("discover_slot", owner="friendly", index=1),
    )
    consumed = ConsumedActionStore()
    pre_adapted = adapt_action(pre_pa, pre_snap)
    consumed.mark_consumed(consumed.key_for(pre_pa, pre_adapted))
    assert consumed.contains(consumed.key_for(post_pa, adapt_action(post_pa, post_snap)))

    executed_calls: list[object] = []

    class DummyController:
        output = staticmethod(lambda _msg: None)

        def execute(self, action, _state):
            executed_calls.append(action)
            return SimpleNamespace(executed=True, recovery_needed=False, cancelled=False, message="ok")

    class DummyPlanner:
        def plan(self, _state, _mana, stopped=None):
            return [post_pa], 0.5

        def describe(self, act):
            return act.raw_instruction

        def identity_key(self, _state, act):
            return (act.action.value, "discover_slot:friendly:1", "", "")

    slept: list[float] = []
    flow = RecommendationFlow(
        capture=None,
        reader=None,
        parser=None,
        state_supplier=lambda: (post_snap, 20),
        adapter=adapt_action,
        validator=None,
        controller=DummyController(),
        sleep=slept.append,
        consumed=consumed,
        box_ai=False,
        planner=DummyPlanner(),
    )
    res = flow.run_player_turn_step()
    assert res.diagnostics != "already_consumed"
    assert len(executed_calls) == 1
    assert any(s >= 1.0 for s in slept), f"Expected post-Rewind choice settle sleep, got {slept}"
    assert res.status in (FlowStepStatus.EXECUTED, FlowStepStatus.OBSERVE)
