"""Unit tests for `hpc-strategies` (migrated HsBox + built-in rule search)."""

from __future__ import annotations

from hpc_protocol import CardEntityView, EntityRef, GameAction, GameObservation, PlayerSideView
from hpc_strategies import (
    HsBoxStrategy,
    create_builtin_strategy,
    list_builtin_rule_strategies,
)
from hpc_strategies.hsbox.box_api.fields import parse_ai_win_rate


def _lethal_obs() -> GameObservation:
    minion = CardEntityView(
        slot=0,
        entity_id=201,
        card_id="CS2_182",
        name_zh="冰风雪人",
        card_type="MINION",
        cost=4,
        atk=4,
        health=5,
        max_health=5,
        can_attack=True,
    )
    spell = CardEntityView(
        slot=0,
        entity_id=101,
        card_id="CORE_CS2_029",
        name_zh="火球术",
        card_type="SPELL",
        cost=4,
        can_use=True,
    )
    me = PlayerSideView(
        player_id=1,
        hero_class="MAGE",
        hero=CardEntityView(entity_id=11, name_zh="吉安娜", card_type="HERO", health=25, max_health=30),
        mana=4,
        max_mana=4,
        hand=(spell,),
        hand_count=1,
        board=(minion,),
    )
    opp = PlayerSideView(
        player_id=2,
        hero_class="WARRIOR",
        hero=CardEntityView(entity_id=22, name_zh="加尔鲁什", card_type="HERO", health=4, max_health=30),
        board=(),
    )
    return GameObservation(phase="MAIN_ACTION", turn=4, is_my_turn=True, me=me, opponent=opp)


def test_rule_strategy_detects_lethal():
    assert "rule:tempo" in list_builtin_rule_strategies()
    strat = create_builtin_strategy("rule:tempo")
    trace = strat.decide(_lethal_obs())
    assert trace.action.type == "ATTACK"
    assert trace.action.target is not None
    assert trace.action.target.zone == "ENEMY_HERO"


def test_hsbox_strategy_uses_real_migrated_fields_parser():
    sample_dom = "AI预估胜率\n63.5%\n推荐步骤\n1. 冰风雪人 攻击 敌方英雄\n2. 结束回合"
    assert parse_ai_win_rate(sample_dom) == 63.5
    strat = HsBoxStrategy(text_reader=lambda _obs: sample_dom)
    trace = strat.decide(_lethal_obs())
    assert trace.action.type == "ATTACK"
    assert trace.action.source is not None and trace.action.source.entity_id == 201
    assert trace.action.target is not None and trace.action.target.zone == "ENEMY_HERO"
    assert trace.winrate is not None and abs(trace.winrate - 0.635) < 1e-6


def test_canonical_hsbox_modules_import_cleanly():
    import hpc_strategies.hsbox.box_api.health as health_mod
    import hpc_strategies.hsbox.box_api.launcher as launcher_mod
    import hpc_strategies.hsbox.box_api.reader as reader_mod
    import hpc_strategies.hsbox.ocr.paddle_adapter as paddle_mod

    assert hasattr(reader_mod, "BoxApiRecommendationReader")
    assert hasattr(health_mod, "box_health")
    assert hasattr(launcher_mod, "launch_box_for_mode")
    assert hasattr(paddle_mod, "PaddleOcrAdapter")
