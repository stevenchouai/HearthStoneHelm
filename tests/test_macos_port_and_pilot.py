"""End-to-end verification tests for hs-mac-pilot (macOS port + decoupled HearthPilot).

Covers:
1. macOS 16:9 centered letterbox DisplayMapping (16:10 MacBook Pro, windowed titlebar, negative monitor).
2. Apple Vision OCR adapter + Assemble 2x2 & Start-game-error detectors.
3. Strict Operation Layer <-> Decision Layer decoupling (`OperationLayer` & `DecisionEnginePort`).
4. Full HSLegendArriver hotfix preservation through `HearthPilotPlanner -> RecommendationAdapter -> ManualController`:
   - All 4 Old Gods (`BE_013` incl. `BE_013t6` alias, `BE_017`, `BE_784`, and `BE_009` 40s quiet window)
   - Old God `ChoiceType=GENERAL` 4-skill popup -> `SKILL_CARD_POINTS[4]` (`choose_skill_card`)
   - Assemble 2x2 anti-stall fallback -> `choose_assemble_card`
   - Choose One (`chooseOne=1|2` -> `choice_card_id="#1"|"#2"`)
   - Location targeting friendly hand card (`hand_slot`) + enemy minion
   - Trade vs Tempt/Prepare (`PREPARE_CARD` -> `tempt_mana_spent` postcondition)
   - 11-card & 12-card hand coordinate layout (`HAND_CARD_X` + `hand_card_box`)
   - HearthPilot neural win probability bridged into `fsm_runtime.concede` + C'Thun quadruple guard
5. Real Apple Silicon MPS + .NET 10 offline Power.log replay via `replay_pilot.run_replay`.
"""

from __future__ import annotations

import os
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from hpc_operator.actuator import click_driver as hs_click  # noqa: E402
from hpc_operator.actuator.fsm_runtime import concede as fsm_concede  # noqa: E402
from hpc_operator.core.adapters.input.humanization.targeting import HAND_CARD_X, hand_card_box  # noqa: E402
from hpc_operator.core.adapters.platform import macos as mac_plat  # noqa: E402
from hpc_operator.core.domain.recommendation import ActionKind, ProposedAction, SlotRef  # noqa: E402
from hpc_operator.core.operation_api import DecisionEnginePort, OperationLayer  # noqa: E402
from hpc_operator.viewport import display_mapping  # noqa: E402
from hpc_sim_pilot.planner import (  # noqa: E402
    DEFAULT_PILOT_ROOT,
    HearthPilotPlanner,
    list_strategy_labels,
    probe_hearthpilot_environment,
)
from hpc_strategies.hsbox.ocr.paddle_adapter import PaddleOcrAdapter  # noqa: E402


class RecordingClickStub:
    _IS_MACOS = False
    _humanization_cfg = staticmethod(lambda: None)
    hearthstone_action_session = staticmethod(lambda **_kw: nullcontext())
    action_cancellation = staticmethod(lambda *_a, **_kw: nullcontext())

    def __init__(self) -> None:
        self.events: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        def _record(*args, **kwargs):
            self.events.append((name, args, kwargs))
            return True
        return _record


def _make_card(entity_id: str, card_id: str, cardtype: str, *, cost: int = 1, name: str = "", zone_pos: int = 1, is_coin: bool = False):
    return SimpleNamespace(
        entity_id=str(entity_id),
        card_id=card_id,
        cardtype=cardtype,
        current_cost=cost,
        name=name or card_id,
        zone_pos=zone_pos,
        is_coin=is_coin,
    )


def _make_state(
    *,
    turn: int = 7,
    revision: int = 10,
    hand=(),
    my_minions=(),
    my_locations=(),
    oppo_minions=(),
    oppo_locations=(),
    my_hero=None,
    oppo_hero=None,
    my_hero_power=None,
    discover_choice_count=None,
    general_choice_cards=None,
    general_choice_entity_ids=None,
    general_choice_source_card_id=None,
    target_choice_id=None,
    power_options=None,
):
    return SimpleNamespace(
        is_end=False,
        is_my_turn=True,
        game_num_turns_in_play=turn,
        log_revision=revision,
        my_player_id="1",
        my_last_mana=10,
        my_hand_cards=list(hand),
        my_minions=list(my_minions),
        my_locations=list(my_locations),
        oppo_minions=list(oppo_minions),
        oppo_locations=list(oppo_locations),
        my_hero=my_hero or _make_card("11", "HERO_06", "HERO", name="玛法里奥"),
        oppo_hero=oppo_hero or _make_card("12", "HERO_01", "HERO", name="加尔鲁什"),
        my_hero_power=my_hero_power or _make_card("13", "CS2_017", "HERO_POWER", name="变形"),
        my_hero_powers=[my_hero_power or _make_card("13", "CS2_017", "HERO_POWER", name="变形")],
        discover_choice_count=discover_choice_count,
        discover_choice_pending=False,
        general_choice_cards=dict(general_choice_cards or {}),
        general_choice_entity_ids=dict(general_choice_entity_ids or {}),
        general_choice_source_card_id=general_choice_source_card_id,
        target_choice_id=target_choice_id,
        power_options=dict(power_options or {}),
        cthun_quadruple=False,
    )


# ------------------------------------------------------------------ 1. macOS DisplayMapping & Letterbox
def test_macos_16_10_letterbox_display_mapping():
    mac_plat.clear_letterbox_cache()
    fake_win = mac_plat.MacWindowInfo(
        window_id=42, pid=999, left=0.0, top=33.0, width=1512.0, height=949.0,
        title="炉石传说", owner="Hearthstone",
    )
    # Case A: Native 16:10 (no black letterbox bars) -> height-fit across full 1512x949
    with (
        patch.object(mac_plat, "is_macos", return_value=True),
        patch.object(mac_plat, "find_window_by_id", return_value=fake_win),
        patch.object(mac_plat, "_capture_cg_window_rect_bgr", return_value=np.full((949, 1512, 3), 120, dtype=np.uint8)),
        patch.object(mac_plat, "_estimate_unity_fullscreen_insets", return_value=None),
    ):
        geom = mac_plat.get_letterbox_client_geometry(42)
    assert geom is not None
    rect, origin = geom
    assert rect == (0, 0, 1687, 949)
    assert -89 <= origin[0] <= -87
    assert origin[1] == 33

    mapping = display_mapping.display_mapping(
        42,
        rect_reader=lambda _h: rect,
        origin_reader=lambda _h, _l, _t: origin,
    )
    assert mapping is not None
    assert mapping.compatible()
    assert abs(mapping.scale_x - mapping.scale_y) < 0.01
    cx, cy = mapping.to_screen(960, 540)
    assert 754 <= cx <= 758
    assert 506 <= cy <= 510

    # Case B: MacBook Pro 14" 16:10 fullscreen running 16:9-ish Unity render target (3024x1718 -> 1512x859)
    # with symmetric 45pt pure-black Metal letterbox bars at top and bottom.
    mac_plat.clear_letterbox_cache()
    letterboxed_frame = np.zeros((949, 1512, 3), dtype=np.uint8)
    letterboxed_frame[45:904, :, :] = 140
    with (
        patch.object(mac_plat, "is_macos", return_value=True),
        patch.object(mac_plat, "find_window_by_id", return_value=fake_win),
        patch.object(mac_plat, "_capture_cg_window_rect_bgr", return_value=letterboxed_frame),
    ):
        lb_geom = mac_plat.get_letterbox_client_geometry(42)
    assert lb_geom is not None
    lb_rect, lb_origin = lb_geom
    assert lb_rect == (0, 0, 1527, 859)
    assert -9 <= lb_origin[0] <= -7
    assert lb_origin[1] == 78

    lb_map = display_mapping.display_mapping(
        42,
        rect_reader=lambda _h: lb_rect,
        origin_reader=lambda _h, _l, _t: lb_origin,
    )
    assert lb_map is not None and lb_map.compatible()
    # Hand slot 1 (y=1016) must land cleanly ABOVE the bottom 45pt black bar (y <= 937)!
    h1_box = hand_card_box(0, 5)
    hx, hy = lb_map.to_screen(*h1_box.center)
    assert 500 <= hx <= 560
    assert 860 <= hy <= 910


def test_macos_letterbox_detector_and_plist_fallback(tmp_path: Path):
    import plistlib

    # 1) Vertical symmetric letterbox (45pt bars on 1512x949)
    v_img = np.zeros((949, 1512, 3), dtype=np.uint8)
    v_img[45:904, :, :] = 90
    assert mac_plat._detect_letterbox_insets_from_image(v_img, client_w=1512.0, client_h=949.0) == (0.0, 45.0, 0.0, 45.0)

    # 2) Horizontal symmetric pillarbox on 21:9 ultrawide (440pt sidebars on 3440x1440)
    h_img = np.zeros((1440, 3440, 3), dtype=np.uint8)
    h_img[:, 440:3000, :] = 110
    assert mac_plat._detect_letterbox_insets_from_image(h_img, client_w=3440.0, client_h=1440.0) == (440.0, 0.0, 440.0, 0.0)

    # 3) All-black transition fade must return None so caller preserves last valid geometry
    black = np.zeros((949, 1512, 3), dtype=np.uint8)
    assert mac_plat._detect_letterbox_insets_from_image(black, client_w=1512.0, client_h=949.0) is None

    # 4) Unity plist fallback reproduces exact 45pt insets for 3024x1718 fullscreen on 1512x949
    plist_file = tmp_path / "unity.Hearthstone.plist"
    with plist_file.open("wb") as fh:
        plistlib.dump(
            {
                "Screenmanager Fullscreen mode": 1,
                "Screenmanager Resolution Width": 3024,
                "Screenmanager Resolution Height": 1718,
            },
            fh,
        )
    est = mac_plat._estimate_unity_fullscreen_insets(1512.0, 949.0, plist_path=plist_file)
    assert est is not None
    assert est[0] == 0.0 and abs(est[1] - 45.0) < 0.2 and abs(est[3] - 45.0) < 0.2


def test_macos_windowed_titlebar_and_negative_monitor():
    mac_plat.clear_letterbox_cache()
    # Windowed 1280x720 + 28pt titlebar on a left-side external display at x=-1920
    fake_win = mac_plat.MacWindowInfo(
        window_id=77, pid=1001, left=-1920.0, top=100.0, width=1280.0, height=748.0,
        title="Hearthstone", owner="Hearthstone",
    )
    with patch.object(mac_plat, "find_window_by_id", return_value=fake_win):
        geom = mac_plat.get_letterbox_client_geometry(77)
    assert geom is not None
    rect, origin = geom
    assert rect == (0, 0, 1280, 720)
    assert origin == (-1920, 128)


# ------------------------------------------------------------------ 2. Vision OCR & Detectors
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Vision.framework test")
def test_apple_vision_ocr_adapter_and_detectors():
    adapter = PaddleOcrAdapter()
    assert adapter.name == "apple_vision"
    adapter.load()

    # Mock vision_ocr_lines for deterministic panel detection tests
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[("选择一项替换", 0.99, ((700, 100), (1200, 100), (1200, 150), (700, 150)))],
    ):
        assert mac_plat.detect_assemble_panel_macos(img) is True

    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("开始游戏时发生了错误，请等待几分钟后重试", 0.95, ((600, 420), (1320, 420), (1320, 460), (600, 460))),
            ("确定", 0.98, ((900, 620), (1020, 620), (1020, 670), (900, 670))),
        ],
    ):
        pt = mac_plat.detect_start_game_error_macos(img)
        assert pt is not None
        assert 0.45 < pt[0] < 0.55 and 0.55 < pt[1] < 0.65

    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("重新连接", 0.50, ((900, 235), (1020, 235), (1020, 270), (900, 270))),
            ("当前处于离线状态", 1.00, ((800, 560), (1120, 560), (1120, 605), (800, 605))),
            ("距离你的上一次操作已经过了很长时间，游戏连接中断。", 1.00, ((650, 640), (1270, 640), (1270, 720), (650, 720))),
            ("重新连接", 1.00, ((720, 792), (880, 792), (880, 842), (720, 842))),
            ("取消", 1.00, ((1030, 792), (1180, 792), (1180, 842), (1030, 842))),
        ],
    ):
        rpt = mac_plat.detect_offline_reconnect_macos(img)
        assert rpt is not None
        # Must hit bottom-left '重新连接' (~0.416, ~0.757), NEVER top titlebar (y~0.23) or '取消' (x~0.58)
        assert 0.38 < rpt[0] < 0.46 and 0.72 < rpt[1] < 0.79

    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("有新版本可用", 1.00, ((810, 560), (1110, 560), (1110, 605), (810, 605))),
            ("请重新启动《炉石传说》以获取最新版本。", 1.00, ((660, 640), (1260, 640), (1260, 710), (660, 710))),
            ("退出游戏", 1.00, ((870, 795), (1050, 795), (1050, 848), (870, 848))),
        ],
    ):
        upt = mac_plat.detect_update_required_macos(img)
        assert upt is not None
        assert 0.45 < upt[0] < 0.55 and 0.72 < upt[1] < 0.80

    with patch.object(
        mac_plat,
        "vision_ocr_lines",
        return_value=[
            ("这张卡牌有所变动。", 1.00, ((780, 260), (1140, 260), (1140, 305), (780, 305))),
            ("确定", 1.00, ((890, 790), (1030, 790), (1030, 840), (890, 840))),
        ],
    ):
        cpt = mac_plat.detect_generic_confirm_modal_macos(img)
        assert cpt is not None
        assert 0.46 < cpt[0] < 0.54 and 0.72 < cpt[1] < 0.80


# ------------------------------------------------------------------ 3. Decoupling & Hotfix Preservation
def test_protocol_and_strategy_discovery():
    planner = HearthPilotPlanner(strategy_key="hearthpilot:克苏恩德")
    assert isinstance(planner, DecisionEnginePort)
    labels = list_strategy_labels()
    assert "hearthpilot:克苏恩德" in labels
    assert len(labels) >= 50
    env = probe_hearthpilot_environment()
    assert isinstance(env["ready"], bool)
    if not os.environ.get("CI"):
        assert env["ready"] is True


def test_old_god_all_four_and_yogg_quiet_window():
    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)

    # 1) C'Thun BE_013 with HearthPilot BE_013t6 alias -> normalized to BE_013t3 (slot 2) + enemy minion target
    cthun = _make_card("33", "BE_013", "MINION", name="克苏恩", zone_pos=1)
    yeti = _make_card("41", "CS2_182", "MINION", name="冰风雪人", zone_pos=1)
    st = _make_state(my_minions=[cthun], oppo_minions=[yeti])
    step = {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 33, "source": "BE_013", "ability": "BE_013t6", "targetEntityId": 41, "target": "CS2_182"}
    pa = planner._step_to_proposed_action(step, {}, st, revision=10)
    assert pa is not None and pa.action == ActionKind.USE_MINION_ABILITY
    assert pa.choice_card_id == "BE_013t3"
    res = op.execute_proposed(pa, st)
    assert res.executed is True
    assert [e[0] for e in click_stub.events] == [
        "cancel_click", "choose_my_board_entity", "choose_skill_card", "choose_opponent_minion"
    ]
    assert click_stub.events[2][1] == (2, 4)

    # 2) N'Zoth BE_017: BE_017t5 (untargeted slot 0) + BE_017t6 (targeted friendly minion slot 3)
    click_stub.events.clear()
    nzoth = _make_card("55", "BE_017", "MINION", name="恩佐斯", zone_pos=1)
    ally = _make_card("58", "BE_204", "MINION", name="友方随从", zone_pos=2)
    st2 = _make_state(my_minions=[nzoth, ally])
    pa2_untargeted = planner._step_to_proposed_action(
        {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 55, "source": "BE_017", "ability": "BE_017t5", "targetEntityId": 0},
        {}, st2, revision=10,
    )
    assert op.execute_proposed(pa2_untargeted, st2).executed is True
    assert click_stub.events[2][1] == (0, 4)

    click_stub.events.clear()
    pa2_targeted = planner._step_to_proposed_action(
        {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 55, "source": "BE_017", "ability": "BE_017t6", "targetEntityId": 58, "target": "BE_204"},
        {}, st2, revision=10,
    )
    assert op.execute_proposed(pa2_targeted, st2).executed is True
    assert [e[0] for e in click_stub.events] == [
        "cancel_click", "choose_my_board_entity", "choose_skill_card", "choose_my_minion"
    ]
    assert click_stub.events[2][1] == (3, 4)

    # 3) Y'Shaarj BE_784 (fixed panel order BE_784t1, BE_784t3, BE_784t2, BE_784t4)
    click_stub.events.clear()
    yshaarj = _make_card("56", "BE_784", "MINION", name="亚煞极", zone_pos=1)
    st3 = _make_state(my_minions=[yshaarj])
    step3 = {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 56, "source": "BE_784", "ability": "BE_784t3", "targetEntityId": 0}
    pa3 = planner._step_to_proposed_action(step3, {}, st3, revision=10)
    res3 = op.execute_proposed(pa3, st3)
    assert res3.executed is True
    assert click_stub.events[2][1] == (1, 4)

    # 4) Yogg-Saron BE_009 -> 40s quiet window blocks on play turn (num_turns_in_play=0),
    #    but allows manual activation on subsequent turns (num_turns_in_play=1, BE_009t2 targeted)!
    click_stub.events.clear()
    yogg_fresh = _make_card("57", "BE_009", "MINION", name="尤格-萨隆", zone_pos=1)
    yogg_fresh.num_turns_in_play = 0
    st4 = _make_state(my_minions=[yogg_fresh])
    pa4 = planner._step_to_proposed_action(
        {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 57, "source": "BE_009", "ability": "BE_009t1", "targetEntityId": 0},
        {}, st4, revision=10,
    )
    res4 = op.execute_proposed(pa4, st4)
    assert res4.accepted is False
    assert str(res4.error_code).startswith("ability_auto_resolved:")
    assert click_stub.events == []

    yogg_next_turn = _make_card("59", "BE_009", "MINION", name="尤格-萨隆", zone_pos=1)
    yogg_next_turn.num_turns_in_play = 1
    st5 = _make_state(my_minions=[yogg_next_turn])
    pa5 = planner._step_to_proposed_action(
        {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 59, "source": "BE_009", "ability": "BE_009t2", "targetEntityId": 12, "target": "__ENEMY_HERO__"},
        {}, st5, revision=10,
    )
    res5 = op.execute_proposed(pa5, st5)
    assert res5.executed is True
    assert [e[0] for e in click_stub.events] == [
        "cancel_click", "choose_my_board_entity", "choose_skill_card", "choose_oppo_hero"
    ]
    assert click_stub.events[2][1] == (1, 4)


def test_old_god_popup_uses_skill_panel_coordinates():
    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)
    st = _make_state(
        discover_choice_count=4,
        general_choice_cards={0: "BE_013t1", 1: "BE_013t2", 2: "BE_013t6", 3: "BE_013t4"},
        general_choice_entity_ids={0: "901", 1: "902", 2: "903", 3: "904"},
    )
    pa = ProposedAction(
        action_id="og-popup", frame_id="f1", created_at=0.0, turn_number=7, log_revision=10,
        raw_instruction="选择3号位", normalized_instruction="选择3号位卡牌",
        action=ActionKind.CHOOSE_DISCOVER,
        source=SlotRef("discover_slot", owner="friendly", index=3),
        choice_card_id="BE_013t6",
    )
    res = op.execute_proposed(pa, st)
    assert res.executed is True
    # MUST click SKILL_CARD_POINTS[4] via choose_skill_card (NOT choose_discover_card!)
    assert click_stub.events == [("choose_skill_card", (2, 4), {})]


def test_assemble_2x2_anti_stall_fallback():
    now_t = [100.0]
    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)
    planner = HearthPilotPlanner(
        client=SimpleNamespace(),
        assemble_detector=lambda: True,
        assemble_stall_seconds=2.5,
        respect_wall_timers=False,
        clock=lambda: now_t[0],
    )
    st = _make_state(turn=5, revision=12)
    # First poll starts timer
    acts, _ = planner.plan(st, 5)
    assert acts == []
    # Advance past 2.5s stall -> emits ASSEMBLE_CHOICE
    now_t[0] = 103.0
    acts, _ = planner.plan(st, 5)
    assert len(acts) == 1 and acts[0].action == ActionKind.ASSEMBLE_CHOICE
    res = op.execute_proposed(acts[0], st)
    assert res.executed is True
    assert click_stub.events == [("choose_assemble_card", (0,), {})]


def test_choose_one_location_hand_target_and_prepare_vs_trade():
    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)

    # 1) Choose One spell via HearthPilot chooseOne=2 (no name matching needed!)
    wrath = _make_card("61", "CORE_EX1_154", "SPELL", cost=2, name="愤怒", zone_pos=1)
    yeti = _make_card("41", "CS2_182", "MINION", name="冰风雪人", zone_pos=1)
    st = _make_state(
        hand=[wrath],
        oppo_minions=[yeti],
        power_options={
            "61": {
                "card_id": "CORE_EX1_154",
                "player": "1",
                "choices": {
                    0: {"card_id": "EX1_154a", "name": "愤怒A", "entity_id": "611", "error": "NONE"},
                    1: {"card_id": "EX1_154b", "name": "愤怒B", "entity_id": "612", "error": "NONE"},
                },
            }
        },
    )
    step = {"type": "PLAY_CARD", "sourceEntityId": 61, "source": "CORE_EX1_154", "targetEntityId": 41, "chooseOne": 2}
    pa = planner._step_to_proposed_action(step, {}, st, revision=10)
    assert pa is not None and pa.choice_card_id == "#2"
    adapted = op.adapt_action(pa, st)
    assert adapted.manual_action.choose_one is not None
    assert adapted.manual_action.choose_one.choice_index == 1

    # 2) Location targeting friendly hand card (upstream C# emits ACTIVATE_LOCATION)
    loc = _make_card("71", "CATA_400", "LOCATION", name="地标", zone_pos=1)
    minion_in_hand = _make_card("72", "CS2_182", "MINION", name="冰风雪人", zone_pos=1)
    st_loc = _make_state(hand=[minion_in_hand], my_locations=[loc])
    step_loc = {"type": "ACTIVATE_LOCATION", "sourceEntityId": 71, "source": "CATA_400", "targetEntityId": 72}
    pa_loc = planner._step_to_proposed_action(step_loc, {}, st_loc, revision=10)
    assert pa_loc is not None and pa_loc.target == SlotRef("hand_slot", owner="friendly", index=1)
    adapted_loc = op.adapt_action(pa_loc, st_loc)
    assert adapted_loc.manual_action.target.kind == "hand"

    # 3) PREPARE_CARD -> tempt_mana_spent postcondition vs TRADE_CARD -> hand_card_left
    card_t = _make_card("81", "CATA_131", "SPELL", name="预备卡", zone_pos=1)
    st_t = _make_state(hand=[card_t])
    pa_prep = planner._step_to_proposed_action({"type": "PREPARE_CARD", "sourceEntityId": 81, "source": "CATA_131"}, {}, st_t, revision=10)
    pa_trade = planner._step_to_proposed_action({"type": "TRADE_CARD", "sourceEntityId": 81, "source": "CATA_131"}, {}, st_t, revision=10)
    assert op.adapt_action(pa_prep, st_t).postcondition == "tempt_mana_spent"
    assert op.adapt_action(pa_trade, st_t).postcondition == "hand_card_left"


def test_11_and_12_card_hand_layout():
    assert len(HAND_CARD_X) == 13
    for hand_size in (11, 12):
        assert len(HAND_CARD_X[hand_size]) == hand_size
        assert len(hs_click.HAND_CARD_X[hand_size]) == hand_size
        xs = [hand_card_box(i, hand_size).center[0] for i in range(hand_size)]
        assert xs == sorted(xs)


def test_hearthpilot_winrate_bridges_to_concede():
    fake_fsm = SimpleNamespace(
        decision_engine_win_rate=lambda: 12.5,
        _read_box_dom_ai_win_rate=lambda: None,
        _box_dom_ocr_fallback=False,
    )
    assert fsm_concede.read_ai_win_rate(fake_fsm) == 12.5


def test_recommendation_flow_postconditions_for_old_god_discover_target_assemble_and_timeline():
    from hpc_operator.core.application.recommendation_flow import FlowStepStatus

    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)

    # 1) N'Zoth BE_017t3 (0 mana) opens a 3-card Discover popup -> ability_used confirms -> next step picks Discover!
    nzoth = _make_card("55", "BE_017", "MINION", name="恩佐斯", zone_pos=1)
    nzoth.num_attacks_this_turn = 0
    s_before = _make_state(turn=8, revision=1, my_minions=[nzoth])
    nzoth_after = _make_card("55", "BE_017", "MINION", name="恩佐斯", zone_pos=1)
    nzoth_after.num_attacks_this_turn = 1
    s_discover = _make_state(
        turn=8, revision=2, my_minions=[nzoth_after],
        discover_choice_count=3,
        general_choice_cards={0: "CS2_182", 1: "CS2_179", 2: "CORE_EX1_169"},
        general_choice_entity_ids={0: "801", 1: "802", 2: "803"},
    )
    s_after_discover = _make_state(
        turn=8, revision=3,
        my_minions=[nzoth_after, _make_card("802", "CS2_179", "MINION", zone_pos=2)],
        discover_choice_count=None,
    )

    states = [(s_before, 1), (s_discover, 2), (s_after_discover, 3)]
    cur_state = [states[0]]

    class ScriptedEngine:
        def __init__(self):
            self.calls = 0

        def choose_mulligan(self, _s):
            return []

        def win_prob_percent(self):
            return 60.0

        def reset_game(self):
            pass

        def engine_info(self):
            return {}

        def reload_checkpoint(self, _p=None):
            return {}

        def joint_plan(self, *_a):
            return None

        def describe(self, a):
            return a.raw_instruction

        def identity_key(self, _s, a):
            return (a.action.value, a.choice_card_id)

        def plan(self, state, _cost, stopped=None):
            del stopped
            self.calls += 1
            if self.calls == 1:
                return [
                    ProposedAction(
                        action_id="a1", frame_id="f1", created_at=0.0,
                        turn_number=state.game_num_turns_in_play, log_revision=state.log_revision,
                        raw_instruction="恩佐斯 t3", normalized_instruction="恩佐斯t3",
                        action=ActionKind.USE_MINION_ABILITY,
                        source=SlotRef("board_slot", owner="friendly", index=1),
                        choice_card_id="BE_017t3", entity_id="55",
                    )
                ], 60.0
            if self.calls == 2:
                return [
                    ProposedAction(
                        action_id="a2", frame_id="f2", created_at=0.0,
                        turn_number=state.game_num_turns_in_play, log_revision=state.log_revision,
                        raw_instruction="选2号发现", normalized_instruction="选择2号位卡牌",
                        action=ActionKind.CHOOSE_DISCOVER,
                        source=SlotRef("discover_slot", owner="friendly", index=2),
                        choice_card_id="CS2_179", entity_id="802",
                    )
                ], 65.0
            return [], 65.0

    engine = ScriptedEngine()
    flow = op.create_turn_flow(engine, state_supplier=lambda: cur_state[0], sleep=lambda _s: None)

    # Execute N'Zoth BE_017t3; simulate state transitioning to Discover before _verify_result
    orig_exec = op.controller.execute

    def _exec_and_advance(manual_action, st):
        res = orig_exec(manual_action, st)
        if cur_state[0][1] == 1:
            cur_state[0] = states[1]
        elif cur_state[0][1] == 2:
            cur_state[0] = states[2]
        return res

    with patch.object(op.controller, "execute", side_effect=_exec_and_advance):
        r1 = flow.run_player_turn_step()
        assert r1.status is FlowStepStatus.EXECUTED
        assert flow.pending_action is None  # Confirmed immediately without stalling!

        r2 = flow.run_player_turn_step()
        assert r2.status is FlowStepStatus.EXECUTED
        assert flow.pending_action is None

    # 2) Verify SELECT_TARGET postcondition ("target_selected") and Rewind TIMELINE_KEEP
    yeti_before = _make_card("41", "CS2_182", "MINION", zone_pos=1)
    yeti_before.damage = 0
    yeti_after = _make_card("41", "CS2_182", "MINION", zone_pos=1)
    yeti_after.damage = 3
    sb = _make_state(oppo_minions=[yeti_before])
    sa = _make_state(oppo_minions=[yeti_after])
    assert flow._postcondition("target_selected", sb, sa, None, "41") is True

    # Rewind timeline auto-keep from HearthPilotPlanner
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)
    st_tl = _make_state(
        turn=6, revision=9,
        discover_choice_count=2,
        general_choice_cards={0: "TIME_000tb", 1: "TIME_000ta"},
        general_choice_entity_ids={0: "910", 1: "911"},
    )
    tl_actions, _ = planner.plan(st_tl, 4)
    assert len(tl_actions) == 1 and tl_actions[0].action == ActionKind.TIMELINE_KEEP
    click_stub.events.clear()
    tl_out = op.execute_proposed(tl_actions[0], st_tl)
    assert tl_out.executed is True
    assert click_stub.events == [("choose_timeline", ("TIME_000ta",), {})]


# ------------------------------------------------------------------ 4. Live Apple Silicon MPS Replay
def test_real_mps_offline_power_log_replay():
    ckpt = DEFAULT_PILOT_ROOT / "checkpoints" / "hearthpilot-r12a-eotv3-mild-18k.pt"
    worker_dll = DEFAULT_PILOT_ROOT / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll"
    if os.environ.get("CI") and (not ckpt.exists() or not worker_dll.exists()):
        pytest.skip("Skipping live replay on CI without downloaded .pt checkpoint and built Experiment.dll")
    import replay_pilot

    fixture = REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    res = replay_pilot.run_replay(fixture, verbose=False)
    assert res["ok"] is True
    assert res["total_decisions"] == 4
    assert res["executed_decisions"] == 4
    types = [d["type"] for d in res["decisions"]]
    assert types == ["mulligan", "advise", "advise", "choose"]


def test_cosmetic_hero_skin_deckstring_normalization_and_decks_log(tmp_path):
    from hpc_sim_pilot.planner import (
        normalize_deckstring_hero,
        parse_decks_log_file,
    )

    # Generic cosmetic hero skin deckstring (any non-base HERO_* skin DBF ID, e.g. DBF 112753)
    cosmetic_skin_deckstring = (
        "AAECAfHwBgSyhweIvget2gfh9gcNs4cH+ZsH6KUHi7EH1rIH1rwHksQHrMYHqskHndkHk9oH+/UHv4wIAAA="
    )
    normalized = normalize_deckstring_hero(cosmetic_skin_deckstring)
    # Normalized header swaps cosmetic skin DBF -> class base hero DBF (DBF 637 -> AAECAf0EB...)
    assert normalized != cosmetic_skin_deckstring
    assert normalized.startswith("AAECAf0EB")

    decks_log = tmp_path / "Decks.log"
    decks_log.write_text(
        "I 23:16:25.5247230 Deck Contents Received:\n"
        "I 23:16:25.5247230 ### 测试卡组\n"
        f"I 23:16:25.5247230 {cosmetic_skin_deckstring}\n"
        "I 00:30:10.0000000 Finding Game With Deck:\n"
        "I 00:30:10.0000000 ### 测试卡组\n",
        encoding="utf-8",
    )
    codes, last_queued = parse_decks_log_file(decks_log)
    assert last_queued == "测试卡组"
    assert codes["测试卡组"] == normalized


def test_trained_deck_catalog_no_hardcoded_fallback():
    import pytest
    from hpc_operator.perception import config
    from hpc_sim_pilot.planner import HearthPilotPlanner, list_strategy_labels

    labels = list_strategy_labels()
    assert len(labels) >= 40
    assert "hearthpilot:打脸法" in labels
    assert "hearthpilot:防战" in labels
    assert "hearthpilot" not in config.strategy_choices()

    # Live planner without a selected trained deck must reject rather than hardcoding a deck
    with pytest.raises(ValueError, match="未选择 HearthPilot 训练卡组"):
        HearthPilotPlanner(strategy_key="")

    p = HearthPilotPlanner(strategy_key="hearthpilot:打脸法")
    assert p.tracker.deck_name == "打脸法"


def test_macos_hero_power_never_cancels_reticle_mid_gesture():
    """Regression: targeted Hero Power (e.g. Fireblast) must never emit a Button.right
    primer click between clicking the Hero Power and clicking the target, even if
    is_allowed_hearthstone_foreground() initially reports False.
    """
    from pynput.mouse import Button
    from hpc_operator.actuator.manual_controller import ClickExecutor, Target

    sent_clicks: list[tuple[int, int, object]] = []

    def fake_send(_mouse, x, y, button, **_kw):
        sent_clicks.append((int(x), int(y), button))

    fg_state = [False]

    def fake_move_fg(_hwnd, _title=""):
        # Even if foreground state stayed False (simulating stale frontmost bug),
        # mid-session click_button MUST NOT inject Button.right!
        return True

    fake_map = display_mapping.display_mapping(
        123147,
        rect_reader=lambda _h: (0, 0, 1920, 1080),
        origin_reader=lambda _h, _l, _t: (0, 0),
    )
    with (
        patch.object(hs_click, "_IS_MACOS", True),
        patch.object(hs_click, "get_HS_hwnd", return_value=123147),
        patch.object(hs_click, "is_allowed_hearthstone_foreground", side_effect=lambda _h: fg_state[0]),
        patch.object(hs_click, "move_window_foreground", side_effect=fake_move_fg),
        patch.object(hs_click, "point_targets_hearthstone", return_value=True),
        patch.object(hs_click, "_display_mapping", return_value=fake_map),
        patch.object(hs_click, "_send_physical_click", side_effect=fake_send),
        patch.object(hs_click, "rand_sleep", lambda _s: None),
        patch.object(hs_click, "park_mouse", lambda *_a, **_kw: None),
        patch.object(hs_click, "_default_mouse_controller", return_value=object()),
        patch.object(hs_click, "_humanization_cfg", return_value=SimpleNamespace(enabled=False)),
    ):
        ex = ClickExecutor(click_module=hs_click, sleep_func=lambda _s: None)
        ex.use_hero_power(target=Target("enemy", "hero", None), my_count=0, oppo_count=0)

    # Expected sequence:
    # 0: session-entry canvas primer right-click at (1800, 500)
    # 1: left-click Hero Power (~1150, 850)
    # 2: left-click Enemy Hero (~960, 200)   <-- NO Button.right before this!
    # 3: trailing safety cancel_click right-click at (1700, 400)
    buttons = [b for (_x, _y, b) in sent_clicks]
    assert buttons == [Button.right, Button.left, Button.left, Button.right], sent_clicks


def test_identity_key_matches_recommendation_flow_blacklist_format():
    """Ensure untargeted actions (e.g. PREPARE_CARD / TRADE_CARD) share identical
    identity keys between HearthPilotPlanner and RecommendationFlow._action_identity.
    """
    from hpc_operator.core.application.recommendation_flow import RecommendationFlow
    from hpc_operator.core.adapters.legacy.recommendation import RecommendationAdapter

    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)
    card_t = _make_card("81", "CATA_131", "SPELL", name="预备卡", zone_pos=1)
    st = _make_state(hand=[card_t])
    pa = planner._step_to_proposed_action(
        {"type": "PREPARE_CARD", "sourceEntityId": 81, "source": "CATA_131"},
        {}, st, revision=10,
    )
    op = OperationLayer(click_module=RecordingClickStub(), sleep_func=lambda _s: None, output_func=lambda _m: None)
    adapted = op.adapt_action(pa, st)
    flow = RecommendationFlow(
        capture=None, reader=None, parser=None,
        state_supplier=lambda: (st, 10),
        adapter=RecommendationAdapter(),
        validator=SimpleNamespace(),
        controller=SimpleNamespace(),
        box_ai=False, planner=planner,
    )
    assert planner.identity_key(st, pa) == flow._action_identity(pa, adapted)


# ------------------------------------------------------------------ 5. White-Box Review Regression Tests
def test_whitebox_planner_close_calls_decision_client_stop():
    stopped = []
    fake_client = SimpleNamespace(stop=lambda: stopped.append(True))
    planner = HearthPilotPlanner(strategy_key="hearthpilot:打脸法", respect_wall_timers=False)
    planner._client = fake_client
    planner.close()
    assert stopped == [True]
    assert planner._client is None


def test_whitebox_assemble_choice_routing_and_masked_options():
    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)

    # Case A: Known option cardIds from Power.log + choiceSource=BE_087 -> ASSEMBLE_CHOICE -> choose_assemble_card
    fake_client = SimpleNamespace(
        choose=lambda _req: {
            "ok": True,
            "options": [
                {"entityId": 702, "cardId": "BE_087t2", "recommended": True, "win_prob": 0.62},
                {"entityId": 701, "cardId": "BE_087t1", "recommended": False, "win_prob": 0.50},
            ],
            "win_prob": 0.62,
        }
    )
    planner = HearthPilotPlanner(client=fake_client, respect_wall_timers=False)
    st_known = _make_state(
        turn=5,
        revision=21,
        discover_choice_count=4,
        general_choice_source_card_id="BE_087",
        general_choice_cards={0: "BE_087t1", 1: "BE_087t2", 2: "BE_087t3", 3: "BE_087t4"},
        general_choice_entity_ids={0: "701", 1: "702", 2: "703", 3: "704"},
    )
    acts, _ = planner._plan_choose(
        fake_client,
        {"type": "choose", "choiceType": "GENERAL", "choiceSource": "BE_087"},
        st_known,
        21,
    )
    assert len(acts) == 1
    assert acts[0].action == ActionKind.ASSEMBLE_CHOICE
    assert acts[0].source == SlotRef("assemble_slot", owner="friendly", index=2)
    res = op.execute_proposed(acts[0], st_known)
    assert res.executed is True
    assert click_stub.events == [("choose_assemble_card", (1,), {})]

    # Case B: Masked option cardIds in Power.log with Assemble source BE_087 -> direct 2x2 Assemble cycling 1..4
    click_stub.events.clear()
    st_masked = _make_state(
        turn=5,
        revision=22,
        discover_choice_count=3,  # Even when <4 distinct options are valid
        general_choice_source_card_id="BE_087",
        general_choice_cards={0: None, 1: None, 2: None},
        general_choice_entity_ids={0: "801", 1: "802", 2: "803"},
    )
    acts1, _ = planner.plan(st_masked, 5)
    acts2, _ = planner.plan(st_masked, 5)
    assert acts1[0].action == ActionKind.ASSEMBLE_CHOICE and acts1[0].source.index == 1
    assert acts2[0].action == ActionKind.ASSEMBLE_CHOICE and acts2[0].source.index == 2
    assert op.execute_proposed(acts1[0], st_masked).executed is True
    assert click_stub.events == [("choose_assemble_card", (0,), {})]


def test_whitebox_windfury_repeat_attack_in_local_mode():
    from hpc_operator.core.application.recommendation_flow import FlowStepStatus

    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)

    def _wf_minion(attacks_done: int, exhausted: int):
        m = _make_card("301", "CS2_182", "MINION", name="风怒雪人", zone_pos=1)
        m.windfury = 1
        m.num_attacks_this_turn = attacks_done
        m.exhausted = exhausted
        m.attackable_by_rush = 0
        m.frozen = 0
        m.cant_attack = 0
        m.dormant = 0
        return m

    oppo0 = _make_card("12", "HERO_01", "HERO", name="加尔鲁什")
    oppo0.health, oppo0.damage, oppo0.armor = 30, 0, 0
    oppo1 = _make_card("12", "HERO_01", "HERO", name="加尔鲁什")
    oppo1.health, oppo1.damage, oppo1.armor = 30, 4, 0
    oppo2 = _make_card("12", "HERO_01", "HERO", name="加尔鲁什")
    oppo2.health, oppo2.damage, oppo2.armor = 30, 8, 0

    s0 = _make_state(turn=6, revision=1, my_minions=[_wf_minion(0, 0)], oppo_hero=oppo0)
    s1 = _make_state(turn=6, revision=2, my_minions=[_wf_minion(1, 0)], oppo_hero=oppo1)
    s2 = _make_state(turn=6, revision=3, my_minions=[_wf_minion(2, 1)], oppo_hero=oppo2)
    cur = [(s0, 1)]

    class WindfuryEngine:
        def choose_mulligan(self, _s):
            return []

        def win_prob_percent(self):
            return 75.0

        def reset_game(self):
            pass

        def engine_info(self):
            return {}

        def reload_checkpoint(self, _p=None):
            return {}

        def joint_plan(self, *_a):
            return None

        def describe(self, a):
            return a.normalized_instruction

        def identity_key(self, _s, a):
            return (a.action.value, a.entity_id, a.target_entity_id)

        def plan(self, state, _cost, stopped=None):
            del stopped
            return [
                ProposedAction(
                    action_id="wf",
                    frame_id="f",
                    created_at=0.0,
                    turn_number=state.game_num_turns_in_play,
                    log_revision=state.log_revision,
                    raw_instruction="我方1号位攻击敌方英雄",
                    normalized_instruction="我方1号位随从攻击对方英雄",
                    action=ActionKind.ATTACK,
                    source=SlotRef("board_slot", owner="friendly", index=1),
                    target=SlotRef("hero", owner="enemy"),
                    entity_id="301",
                    target_entity_id="12",
                )
            ], 75.0

    flow = op.create_turn_flow(WindfuryEngine(), state_supplier=lambda: cur[0], sleep=lambda _s: None)
    orig_exec = op.controller.execute

    def _advance(action, st):
        res = orig_exec(action, st)
        if cur[0][1] == 1:
            cur[0] = (s1, 2)
        elif cur[0][1] == 2:
            cur[0] = (s2, 3)
        return res

    with patch.object(op.controller, "execute", side_effect=_advance):
        r1 = flow.run_player_turn_step()
        assert r1.status is FlowStepStatus.EXECUTED
        r2 = flow.run_player_turn_step()
        assert r2.status is FlowStepStatus.EXECUTED
        # 3rd identical attack in same turn must now be blocked as already_consumed
        r3 = flow.run_player_turn_step()
        assert r3.diagnostics == "already_consumed"


def test_whitebox_blocked_primary_step_uses_candidates_not_premature_end_turn():
    c1 = _make_card("101", "CS2_029", "SPELL", cost=4, name="火球术", zone_pos=1)
    c2 = _make_card("102", "CS2_024", "SPELL", cost=2, name="寒冰箭", zone_pos=2)
    st = _make_state(turn=6, revision=15, hand=[c1, c2])

    blocked_step = {"type": "PLAY_CARD", "sourceEntityId": 101, "source": "CS2_029", "targetEntityId": 12}
    alt_root_step = {"type": "PLAY_CARD", "sourceEntityId": 102, "source": "CS2_024", "targetEntityId": 12}
    fake_client = SimpleNamespace(
        advise=lambda _req: {
            "ok": True,
            # Sequential line ends with END_TURN; if primary step 101 is blocked,
            # planner MUST try candidates[1] (102) rather than line[-1] (END_TURN)!
            "line": [blocked_step, {"type": "END_TURN"}],
            "candidates": [
                {"step": blocked_step, "win_prob": 0.70},
                {"step": alt_root_step, "win_prob": 0.66},
                {"step": {"type": "END_TURN"}, "win_prob": 0.40},
            ],
            "win_prob": 0.70,
        }
    )
    planner = HearthPilotPlanner(client=fake_client, respect_wall_timers=False)
    blocked_pa = planner._step_to_proposed_action(blocked_step, {}, st, revision=15)
    st.blocked_action_keys = {planner.identity_key(st, blocked_pa)}

    acts, _ = planner._plan_advise(fake_client, {"type": "advise"}, st, 15)
    assert len(acts) == 1
    assert acts[0].action == ActionKind.PLAY_CARD
    assert acts[0].entity_id == "102"


def test_whitebox_zone_position_minus_one_and_either_side_enemy_placement():
    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)

    # 1) ZonePosition = -1 must place at rightmost board slot (board_len = 2 -> index 3 -> gap_index 2)
    m1 = _make_card("201", "CS2_182", "MINION", zone_pos=1)
    m2 = _make_card("202", "CS2_179", "MINION", zone_pos=2)
    hand_m = _make_card("203", "CS2_120", "MINION", name="河口鳄", zone_pos=1)
    st = _make_state(hand=[hand_m], my_minions=[m1, m2])
    pa_right = planner._step_to_proposed_action(
        {"type": "PLAY_CARD", "sourceEntityId": 203, "source": "CS2_120", "position": -1},
        {}, st, revision=10,
    )
    assert pa_right.destination == SlotRef("board_gap", owner="friendly", index=3)
    adapted_right = op.adapt_action(pa_right, st)
    assert adapted_right.manual_action.gap_index == 2

    # 2) EitherSide minion (JAIL_442, tag 4690=1) with chooseOne=2 places onto ENEMY board without Choose-One popup
    sabotage = _make_card("204", "JAIL_442", "MINION", name="破坏随从", zone_pos=1)
    enemy_m = _make_card("205", "CS2_182", "MINION", zone_pos=1)
    st_either = _make_state(hand=[sabotage], my_minions=[m1, m2], oppo_minions=[enemy_m])
    pa_enemy = planner._step_to_proposed_action(
        {"type": "PLAY_CARD", "sourceEntityId": 204, "source": "JAIL_442", "position": -1, "chooseOne": 2},
        {}, st_either, revision=10,
    )
    assert pa_enemy.choice_card_id is None
    assert pa_enemy.destination == SlotRef("board_gap", owner="enemy", index=2)
    res = op.execute_proposed(pa_enemy, st_either)
    assert res.executed is True
    assert ("put_minion", (1, 1), {"board_side": "enemy"}) in click_stub.events


def test_whitebox_hand_target_play_card_cata161_board_vs_hand_location_target_and_warlock_rift():
    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)

    # 1) Spell targeting friendly hand card -> plays spell to middle, then clicks shifted hand card!
    spell_hand = _make_card("401", "RLK_516", "SPELL", name="碎骨手斧法术", zone_pos=1)
    target_in_hand = _make_card("402", "CS2_182", "MINION", name="手牌雪人", zone_pos=2)
    st_spell = _make_state(hand=[spell_hand, target_in_hand])
    pa_spell = planner._step_to_proposed_action(
        {"type": "PLAY_CARD", "sourceEntityId": 401, "source": "RLK_516", "targetEntityId": 402},
        {}, st_spell, revision=10,
    )
    assert pa_spell.target == SlotRef("hand_slot", owner="friendly", index=2)
    res_spell = op.execute_proposed(pa_spell, st_spell)
    assert res_spell.executed is True
    # Played card was index 0 of 2; target was index 1 -> shifts to index 0 of remaining 1 card!
    assert [e[:2] for e in click_stub.events] == [
        ("choose_card", (0, 2)),
        ("click_middle", ()),
        ("choose_card", (0, 1)),
        ("cancel_click", ()),
    ]

    # 2) CATA_161 (残恶梦魇, hand_or_board) targeting friendly BOARD minion vs HAND minion
    click_stub.events.clear()
    nightmare = _make_card("410", "CATA_161", "MINION", name="残恶梦魇", zone_pos=1)
    board_ally = _make_card("411", "CS2_182", "MINION", name="场上雪人", zone_pos=1)
    hand_ally = _make_card("412", "CS2_179", "MINION", name="手牌森金", zone_pos=2)
    st_cata = _make_state(hand=[nightmare, hand_ally], my_minions=[board_ally])

    pa_board = planner._step_to_proposed_action(
        {"type": "PLAY_CARD", "sourceEntityId": 410, "source": "CATA_161", "position": 0, "targetEntityId": 411},
        {}, st_cata, revision=10,
    )
    adapted_board = op.adapt_action(pa_board, st_cata)
    assert adapted_board.manual_action.target.kind == "minion"
    assert op.execute_proposed(pa_board, st_cata).executed is True

    pa_hand = planner._step_to_proposed_action(
        {"type": "PLAY_CARD", "sourceEntityId": 410, "source": "CATA_161", "position": 0, "targetEntityId": 412},
        {}, st_cata, revision=10,
    )
    adapted_hand = op.adapt_action(pa_hand, st_cata)
    assert adapted_hand.manual_action.target.kind == "hand"
    assert op.execute_proposed(pa_hand, st_cata).executed is True

    # 3) PLAY_CARD targeting an enemy Location (LocationRules.TargetsLocations)
    click_stub.events.clear()
    demo_card = _make_card("420", "VAC_529", "MINION", name="拆迁修理工", zone_pos=1)
    enemy_m = _make_card("421", "CS2_182", "MINION", zone_pos=1)
    enemy_loc = _make_card("422", "VAC_929", "LOCATION", name="敌方地标", zone_pos=2)
    st_loc_tgt = _make_state(hand=[demo_card], oppo_minions=[enemy_m], oppo_locations=[enemy_loc])
    pa_loc_tgt = planner._step_to_proposed_action(
        {"type": "PLAY_CARD", "sourceEntityId": 420, "source": "VAC_529", "position": -1, "targetEntityId": 422},
        {}, st_loc_tgt, revision=10,
    )
    assert pa_loc_tgt.target == SlotRef("board_slot", owner="enemy", index=2)
    assert op.execute_proposed(pa_loc_tgt, st_loc_tgt).executed is True
    assert ("choose_opponent_minion", (1, 2), {}) in click_stub.events

    # 4) Warlock Quest Rift TLC_446t1 (CARDTYPE=MINION emitted via ACTIVATE_LOCATION)
    click_stub.events.clear()
    rift = _make_card("430", "TLC_446t1", "MINION", name="虚空裂隙", zone_pos=2)
    st_rift = _make_state(hand=[hand_ally], my_minions=[board_ally, rift])
    pa_rift = planner._step_to_proposed_action(
        {"type": "ACTIVATE_LOCATION", "sourceEntityId": 430, "source": "TLC_446t1", "targetEntityId": 412},
        {}, st_rift, revision=10,
    )
    assert pa_rift.action == ActionKind.USE_LOCATION
    res_rift = op.execute_proposed(pa_rift, st_rift)
    assert res_rift.executed is True
    assert click_stub.events[0] == ("choose_my_board_entity", (1, 2), {})


def test_whitebox_hero_power_choose_one_hero_card_and_power_log_choice_lifecycle():
    from hpc_operator.perception import log_op, log_state
    from hpc_operator.core.application.recommendation_flow import RecommendationFlow

    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None, output_func=lambda _m: None)
    planner = HearthPilotPlanner(client=SimpleNamespace(), respect_wall_timers=False)

    # 1) HERO_POWER with chooseOne=2
    hp = _make_card("501", "EDR_847p", "HERO_POWER", name="抉择技能")
    st_hp = _make_state(
        my_hero_power=hp,
        power_options={
            "501": {
                "card_id": "EDR_847p",
                "player": "1",
                "choices": {
                    0: {"card_id": "EDR_847pa", "name": "选项A", "entity_id": "5011", "error": "NONE"},
                    1: {"card_id": "EDR_847pb", "name": "选项B", "entity_id": "5012", "error": "NONE"},
                },
            }
        },
    )
    pa_hp = planner._step_to_proposed_action(
        {"type": "HERO_POWER", "sourceEntityId": 501, "chooseOne": 2},
        {}, st_hp, revision=10,
    )
    assert pa_hp.choice_card_id == "#2"
    adapted_hp = op.adapt_action(pa_hp, st_hp)
    assert adapted_hp.manual_action.choose_one is not None
    assert adapted_hp.manual_action.choose_one.choice_index == 1

    # 2) HERO card (e.g. CATA_190h Deathwing) preserves choose_one / target
    hero_card = _make_card("510", "CATA_190h", "HERO", name="灭世者死亡之翼", zone_pos=1)
    st_hero = _make_state(
        hand=[hero_card],
        power_options={
            "510": {
                "card_id": "CATA_190h",
                "player": "1",
                "choices": {
                    0: {"card_id": "CATA_190ha", "name": "大灾变A", "entity_id": "5101", "error": "NONE"},
                    1: {"card_id": "CATA_190hb", "name": "大灾变B", "entity_id": "5102", "error": "NONE"},
                },
            }
        },
    )
    pa_hero = planner._step_to_proposed_action(
        {"type": "PLAY_CARD", "sourceEntityId": 510, "source": "CATA_190h", "chooseOne": 2},
        {}, st_hero, revision=10,
    )
    assert op.execute_proposed(pa_hero, st_hero).executed is True
    assert ("choose_discover_card", (1, 2), {}) in click_stub.events

    # 3) Power.log WAIT vs BEGIN + ChoiceType=TARGET clearing GENERAL choice + DebugPrintEntitiesChosen
    ls = log_state.LogState()
    ls.my_player_id = "1"
    ls.oppo_player_id = "2"
    for line in (
        "D 12:00:00.0000000 GameState.DebugPrintEntityChoices() - id=7 Player=Test#1 TaskList=10 ChoiceType=GENERAL CountMin=1 CountMax=1",
        "D 12:00:00.0000001 GameState.DebugPrintEntityChoices() -   Source=[entityName=克苏恩之眼 id=33 zone=HAND zonePos=1 cardId=BE_014 player=1]",
        "D 12:00:00.0000002 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=凝视 id=91 zone=SETASIDE zonePos=0 cardId=BE_013t3 player=1]",
        "D 12:00:00.0000003 ChoiceCardMgr.WaitThenShowChoices() - id=7 WAIT for taskList 10",
    ):
        parsed = log_op.parse_line(line)
        if parsed is not None:
            log_state.update_state(ls, parsed)
    # WAIT must NOT prematurely mark general_choice_ready!
    assert ls.general_choice_ready is False
    assert ls.discover_choice_count is None

    parsed_begin = log_op.parse_line("D 12:00:02.5000000 ChoiceCardMgr.WaitThenShowChoices() - id=7 BEGIN")
    assert parsed_begin is not None
    log_state.update_state(ls, parsed_begin)
    assert ls.general_choice_ready is True
    assert ls.discover_choice_count == 1

    # Transitioning directly into ChoiceType=TARGET clears GENERAL choice & sets target_choice_id
    parsed_target = log_op.parse_line(
        "D 12:00:03.0000000 GameState.DebugPrintEntityChoices() - id=8 Player=Test#1 TaskList=12 ChoiceType=TARGET CountMin=1 CountMax=1"
    )
    assert parsed_target is not None
    log_state.update_state(ls, parsed_target)
    assert ls.discover_choice_count is None
    assert ls.target_choice_id == "8"

    parsed_chosen = log_op.parse_line("D 12:00:04.0000000 GameState.DebugPrintEntitiesChosen() - id=8 Player=Test#1 EntitiesCount=1")
    assert parsed_chosen is not None
    log_state.update_state(ls, parsed_chosen)
    assert ls.target_choice_id is None

    # 4) Pure +Attack buff satisfies _postcondition("target_selected", ...)
    m_before = _make_card("601", "CS2_182", "MINION", zone_pos=1)
    m_before.attack, m_before.health, m_before.damage = 4, 5, 0
    m_after = _make_card("601", "CS2_182", "MINION", zone_pos=1)
    m_after.attack, m_after.health, m_after.damage = 7, 5, 0
    assert RecommendationFlow._postcondition(
        "target_selected",
        _make_state(my_minions=[m_before]),
        _make_state(my_minions=[m_after]),
        None,
        "601",
    ) is True


def test_macos_cmd_dot_hotkey_and_post_game_telemetry_reset() -> None:
    """Verify macOS Cmd+. hotkey detection and idle/post-game telemetry reset."""
    from types import SimpleNamespace
    from hpc_operator.core.adapters.platform.macos import (
        MAC_VK_LCMD,
        MAC_VK_PERIOD,
        MacOSHotkeyManager,
    )
    from engine import state as engine_state, system as engine_system
    from hpc_operator.actuator import fsm_action as FSM_action

    mgr = MacOSHotkeyManager()
    pressed = {MAC_VK_LCMD, MAC_VK_PERIOD}
    fake_quartz = SimpleNamespace(
        kCGEventSourceStateHIDSystemState=1,
        CGEventSourceKeyState=lambda _st, vk: vk in pressed,
    )
    assert mgr._is_combo_down(fake_quartz, "cmd+.") is True
    pressed.remove(MAC_VK_PERIOD)
    assert mgr._is_combo_down(fake_quartz, "cmd+.") is False

    # Post-game FSM_QUITTING_BATTLE resets time_begin so timer stops ticking
    FSM_action.time_begin = 12345.0
    FSM_action.FSM_state = FSM_action.FSM_QUITTING_BATTLE
    FSM_action.print_out()
    assert FSM_action.time_begin == 0.0

    # Even if fsm object retained old fields after stopping, status_snapshot reports clean idle values
    with engine_state.CTRL.lock:
        old_fsm = engine_state.CTRL.fsm
        old_thread = engine_state.CTRL.automation_thread
        old_phase = engine_state.CTRL.phase
        engine_state.CTRL.fsm = SimpleNamespace(
            FSM_state="Quitting Battle",
            game_count=11,
            win_count=4,
            concede_count=0,
            time_begin=1000.0,
            stop_after_current_game=False,
            concede_detection_state=lambda: {"enabled": False, "threshold": 15.0, "rounds": 2, "rate": 9.1, "streak": 0},
        )
        engine_state.CTRL.automation_thread = None
        engine_state.CTRL.phase = "idle"
    try:
        snap = engine_system.status_snapshot()
        assert snap["state_label"] == "待机"
        assert snap["in_game"] is False
        assert snap["game_elapsed_sec"] == 0
        assert snap["concede_detect"]["rate"] is None
    finally:
        with engine_state.CTRL.lock:
            engine_state.CTRL.fsm = old_fsm
            engine_state.CTRL.automation_thread = old_thread
            engine_state.CTRL.phase = old_phase


def test_env_bootstrap_covers_operation_and_hearthpilot_layers() -> None:
    """Verify env_bootstrap probes both Operation Layer and HearthPilot dependencies & mirrors."""
    import env_bootstrap

    mirrors = {m["key"]: m for m in env_bootstrap.mirror_options()}
    assert set(mirrors.keys()) == {"tuna", "ustc", "official"}
    assert "tuna.tsinghua.edu.cn" in mirrors["tuna"]["pypi_index"]
    assert "mirrors.ustc.edu.cn" in mirrors["ustc"]["pypi_index"]
    assert "pypi.org" in mirrors["official"]["pypi_index"]

    status = env_bootstrap.probe_environment()
    comp_keys = {c["key"] for c in status["components"]}
    assert {
        "uv",
        "op_python",
        "pilot_python",
        "dotnet",
        "simulator",
        "checkpoint",
    }.issubset(comp_keys)
    assert isinstance(status["ready"], bool)
    if not os.environ.get("CI"):
        assert status["ready"] is True


def test_strategy_options_include_deck_codes_and_theme_persistence(tmp_path) -> None:
    """Verify all 52 HearthPilot strategy options expose deck_code and theme_mode persists."""
    from engine import settings as engine_settings, system as engine_system
    from hpc_operator.perception import config

    opts = [o for o in config.strategy_options() if o["key"].startswith("hearthpilot:")]
    assert len(opts) >= 50
    for opt in opts:
        assert opt.get("deck_code", "").startswith("AAE"), f"Missing deck_code for {opt['key']}"

    orig_cfg_path = config.CONFIG_PATH
    try:
        config.CONFIG_PATH = tmp_path / "ui_config.json"
        assert config.theme_mode_setting() is None
        res = engine_settings.api_save_theme({"theme_mode": "light"})
        assert res == {"ok": True, "theme_mode": "light"}
        assert config.theme_mode_setting() == "light"
        assert engine_system.status_snapshot()["theme_mode"] == "light"
    finally:
        config.CONFIG_PATH = orig_cfg_path


def test_rewind_timeline_decision_and_game_reset_state_recovery() -> None:
    """Verify Death Knight Rewind (TIME_610 昨日之影) Keep/Undo evaluation & GAME_RESET phantom cleanup."""
    from hpc_operator.perception import log_op, log_state
    from hpc_operator.perception.strategy import StrategyState

    # 1) Feed a Death Knight turn with a pre-existing damaged minion + Rewind summoning 4 shadows (211..214)
    setup_lines = [
        "D 12:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=TURN value=6",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=STEP value=MAIN_ACTION",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
        "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2",
        "D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=1, PlayerName=Enemy#9999",
        "D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=2, PlayerName=哥的狂鼠贼坑#5367",
        "D 12:00:00.1000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=64 CardID=HERO_11",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=HEALTH value=30",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
        "D 12:00:00.1000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=66 CardID=HERO_08",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=HEALTH value=30",
        "D 12:00:00.1000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
        "D 12:00:00.1500000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=75 CardID=TIME_610",
        "D 12:00:00.1500000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
        "D 12:00:00.1500000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL",
        "D 12:00:00.1500000 GameState.DebugPrintPower() -     tag=COST value=5",
        "D 12:00:00.1500000 GameState.DebugPrintPower() -     tag=ZONE value=HAND",
        "D 12:00:00.1500000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1",
        "D 12:00:00.2000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=80 CardID=CS2_182",
        "D 12:00:00.2000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
        "D 12:00:00.2000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION",
        "D 12:00:00.2000000 GameState.DebugPrintPower() -     tag=ATK value=4",
        "D 12:00:00.2000000 GameState.DebugPrintPower() -     tag=HEALTH value=5",
        "D 12:00:00.2000000 GameState.DebugPrintPower() -     tag=DAMAGE value=3",
        "D 12:00:00.2000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
        "D 12:00:00.2000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1",
        # Death Knight plays TIME_610 昨日之影 -> spends mana & summons post-snapshot shadow token ID=211
        "D 12:00:00.3000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=哥的狂鼠贼坑#5367 tag=CURRENT_PLAYER value=1 ",
        "D 12:00:00.3000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=哥的狂鼠贼坑#5367 tag=RESOURCES value=6 ",
        "D 12:00:00.3000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=哥的狂鼠贼坑#5367 tag=RESOURCES_USED value=5 ",
        "D 12:00:00.3000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=哥的狂鼠贼坑#5367 tag=CORPSES value=2 ",
        "D 12:00:00.4000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=211 CardID=TIME_610t",
        "D 12:00:00.4000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
        "D 12:00:00.4000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION",
        "D 12:00:00.4000000 GameState.DebugPrintPower() -     tag=ATK value=3",
        "D 12:00:00.4000000 GameState.DebugPrintPower() -     tag=HEALTH value=2",
        "D 12:00:00.4000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
        "D 12:00:00.4000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=2",
        # Rewind Timeline Choice (TIME_000ta Keep / TIME_000tb Rewind)
        "D 12:00:00.5000000 GameState.DebugPrintEntityChoices() - id=9 Player=哥的狂鼠贼坑#5367 TaskList=88 ChoiceType=GENERAL CountMin=1 CountMax=1",
        "D 12:00:00.5000000 GameState.DebugPrintEntityChoices() -   Source=[entityName=昨日之影 id=90 zone=PLAY zonePos=0 cardId=TIME_610 player=2]",
        "D 12:00:00.5000000 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=维持时间线 id=215 zone=SETASIDE zonePos=0 cardId=TIME_000ta player=2]",
        "D 12:00:00.5000000 GameState.DebugPrintEntityChoices() -   Entities[1]=[entityName=回溯时间线 id=216 zone=SETASIDE zonePos=0 cardId=TIME_000tb player=2]",
        "D 12:00:00.9000000 ChoiceCardMgr.WaitThenShowChoices() - id=9 BEGIN",
    ]

    ls = log_state.LogState()
    ls.my_name = "哥的狂鼠贼坑#5367"
    orig_my_name = log_state.MY_NAME
    log_state.MY_NAME = "哥的狂鼠贼坑#5367"
    try:
        for line in setup_lines:
            parsed = log_op.parse_line(line)
            if parsed is not None:
                log_state.update_state(ls, parsed)

        snap = StrategyState(ls)
        snap.log_revision = ls.revision
        assert len(snap.my_minions) == 2  # ID=80 + shadow ID=211

        # Case A: Bad RNG roll (keep_win=31% vs pre_win=52%) -> planner chooses TIMELINE_UNDO -> clicks TIME_000tb!
        fake_bad_client = SimpleNamespace(
            ready_info={"device": "mps"},
            advise=lambda _req: {"ok": True, "winProb": 0.31},
            stop=lambda: None,
        )
        planner = HearthPilotPlanner(
            strategy_key="hearthpilot:兆示鲜血K",
            client=fake_bad_client,
            respect_wall_timers=False,
        )
        planner.feed_lines(setup_lines)
        planner._last_win_prob = 52.0
        actions, _ = planner.plan(snap)
        assert len(actions) == 1
        assert actions[0].action == ActionKind.TIMELINE_UNDO

        click_stub = RecordingClickStub()
        op = OperationLayer(
            click_module=click_stub,
            sleep_func=lambda _s: None,
            output_func=lambda _m: None,
        )
        res = op.execute_proposed(actions[0], snap)
        assert res.executed is True
        assert ("choose_timeline", ("TIME_000tb",), {}) in click_stub.events

        # Case B: Good RNG roll (keep_win=55% vs pre_win=52%) -> planner chooses TIMELINE_KEEP -> clicks TIME_000ta!
        planner._timeline_choice_cache.clear()
        fake_bad_client.advise = lambda _req: {"ok": True, "winProb": 0.55}
        actions_keep, _ = planner.plan(snap)
        assert actions_keep[0].action == ActionKind.TIMELINE_KEEP
        click_stub_keep = RecordingClickStub()
        op_keep = OperationLayer(
            click_module=click_stub_keep,
            sleep_func=lambda _s: None,
            output_func=lambda _m: None,
        )
        res_keep = op_keep.execute_proposed(actions_keep[0], snap)
        assert res_keep.executed is True
        assert ("choose_timeline", ("TIME_000ta",), {}) in click_stub_keep.events

        # Case C: GAME_RESET (Rewind triggers!) -> omits post-snapshot shadow ID=211, restores bare player tags & clears DAMAGE on ID=80
        reset_lines = [
            "D 12:00:02.0000000 GameState.DebugPrintEntitiesChosen() - id=9 Player=哥的狂鼠贼坑#5367 EntitiesCount=1",
            "D 12:00:02.1000000 GameState.DebugPrintPower() - BLOCK_START BlockType=GAME_RESET Entity=[entityName=昨日之影 id=90 zone=PLAY zonePos=0 cardId=TIME_610 player=2] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=-1 Target=0 SubOption=-1 ",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -     RESET_GAME",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -     FULL_ENTITY - Updating Enemy CardID=",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=66",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -     FULL_ENTITY - Updating 哥的狂鼠贼坑 CardID=",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=RESOURCES value=6",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=64",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CORPSES value=7",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -     FULL_ENTITY - Updating [entityName=巫妖王 id=64 zone=PLAY zonePos=0 cardId=HERO_11 player=2] CardID=HERO_11",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=HEALTH value=30",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -     FULL_ENTITY - Updating [entityName=吉安娜 id=66 zone=PLAY zonePos=0 cardId=HERO_08 player=1] CardID=HERO_08",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=HERO",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=HEALTH value=30",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -     FULL_ENTITY - Updating [entityName=冰风雪人 id=80 zone=PLAY zonePos=1 cardId=CS2_182 player=2] CardID=CS2_182",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=MINION",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=ATK value=4",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=HEALTH value=5",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY",
            "D 12:00:02.1000000 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=1",
            "D 12:00:02.1000000 GameState.DebugPrintPower() - BLOCK_END",
        ]
        for line in reset_lines:
            parsed = log_op.parse_line(line)
            if parsed is not None:
                log_state.update_state(ls, parsed)
        planner.feed_lines(reset_lines)

        snap_after = StrategyState(ls)
        # Arriver LogState: phantom shadow ID=211 is gone, ID=80 has damage=0, available mana restored to 6!
        assert [m.entity_id for m in snap_after.my_minions] == ["80"]
        assert snap_after.my_minions[0].damage == 0
        assert snap_after.my_total_mana == 6
        assert snap_after.my_used_mana == 0

        # HearthPilot PowerLogTracker: phantom shadow ID=211 is gone, ID=80 damage cleared, DK CORPSES=7 & mana=6 restored!
        adv_after = planner.tracker.build_advise_request()
        assert [m["entityId"] for m in adv_after["ownBoard"]] == [80]
        assert adv_after["ownBoard"][0]["health"] == 5
        assert adv_after["ownBoard"][0]["damage"] == 0
        assert adv_after["ownHero"]["baseMana"] == 6
        assert adv_after["ownHero"]["usedMana"] == 0
        assert adv_after["ownHero"]["corpses"] == 7
    finally:
        log_state.MY_NAME = orig_my_name


def test_ctrl_q_hotkey_greeting_emote_and_modal_unfold_delay(monkeypatch) -> None:
    """Verify unified Ctrl+Q emergency hotkey, start-of-game greeting emote, and modal unfold wait."""
    from types import SimpleNamespace
    from engine import state as engine_state, system as engine_system
    from hpc_operator.actuator import click_driver as click_mod
    from hpc_operator.actuator import manual_controller
    from hpc_operator.core.adapters.platform.macos import (
        MAC_VK_LCTRL,
        MAC_VK_Q,
        MacOSHotkeyManager,
    )
    from hpc_operator.perception import config as config_mod

    assert engine_state.STOP_HOTKEY_DISPLAY == "Ctrl+Q"

    mgr = MacOSHotkeyManager()
    pressed = {MAC_VK_LCTRL, MAC_VK_Q}
    fake_quartz = SimpleNamespace(
        kCGEventSourceStateHIDSystemState=1,
        CGEventSourceKeyState=lambda _st, vk: vk in pressed,
    )
    assert mgr._is_combo_down(fake_quartz, "ctrl+q") is True
    pressed.remove(MAC_VK_Q)
    assert mgr._is_combo_down(fake_quartz, "ctrl+q") is False

    # Verify send_greeting_emote right-clicks friendly hero and left-clicks bottom-left greeting bubble
    events: list[tuple[str, int, int]] = []
    monkeypatch.setattr(click_mod, "_display_mapping", lambda: None)
    monkeypatch.setattr(click_mod, "_to_screen", lambda x, y, _m=None: (int(x), int(y)))
    monkeypatch.setattr(
        click_mod,
        "click_button",
        lambda x, y, btn, *_a, **_k: events.append((str(btn).lower(), int(x), int(y))) or True,
    )
    monkeypatch.setattr(click_mod, "rand_sleep", lambda _s: None)

    click_mod.send_greeting_emote()
    assert len(events) == 2
    assert "right" in events[0][0] and 880 <= events[0][1] <= 1040 and 760 <= events[0][2] <= 900
    assert "left" in events[1][0] and 750 <= events[1][1] <= 850 and 855 <= events[1][2] <= 905

    # Verify ClickExecutor._popup_unfold_delay honors discover_target_delay_seconds across Rewind/modals
    sleeps: list[float] = []
    fake_click = SimpleNamespace(
        choose_timeline=lambda _cid: True,
        click_timeline_keep=lambda: None,
        click_timeline_undo=lambda: None,
        cancel_click=lambda: None,
    )
    ex = manual_controller.ClickExecutor(click_module=fake_click, sleep_func=lambda s: sleeps.append(s))
    monkeypatch.setattr(config_mod, "_user_delays", lambda: {"discover_target_delay_seconds": 0.42})
    assert ex._popup_unfold_delay() == 0.42
    ex.choose_timeline("TIME_000tb")
    ex.timeline_click("undo")
    assert sleeps == [0.42, 0.42]

    # Regression: HearthPilot-Client process must NEVER false-match as Hearthstone game client!
    import psutil
    monkeypatch.setattr(
        psutil,
        "process_iter",
        lambda _attrs=None: [
            SimpleNamespace(info={"name": "HearthPilot-Client"}),
            SimpleNamespace(info={"name": "HearthPilot-Client Helper (Renderer)"}),
        ],
    )
    assert engine_system.is_process_running_by_names(("hearthstone", "炉石传说")) is False
    monkeypatch.setattr(
        psutil,
        "process_iter",
        lambda _attrs=None: [SimpleNamespace(info={"name": "Hearthstone"})],
    )
    assert engine_system.is_process_running_by_names(("hearthstone", "炉石传说")) is True


def test_hand_target_choice_old_god_targets_and_anti_rope_guard(monkeypatch) -> None:
    """Verify ChoiceType=TARGET hand selection (CATA_200/BE_036), Yogg/N'Zoth targets, and 32s anti-rope guard."""
    from types import SimpleNamespace
    from hpc_operator.actuator import fsm_action as FSM_action
    from hpc_operator.actuator import manual_controller
    from hpc_operator.core.adapters.legacy.recommendation import adapt_action
    from hpc_operator.core.application.recommendation_flow import RecommendationFlow
    from hpc_operator.perception import log_op, log_state
    from hpc_operator.perception.strategy import StrategyState
    from hpc_sim_pilot.planner import HearthPilotPlanner

    orig_my_name = log_state.MY_NAME
    log_state.MY_NAME = "Me#1234"
    try:
        planner = HearthPilotPlanner(strategy_key="hearthpilot:艾雅贼")
        gs = log_state.LogState()
        for ln in [
            "D 12:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     GameEntity EntityID=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=STEP value=MAIN_ACTION",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=TURN value=6",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=NUM_TURNS_IN_PLAY value=6",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=68",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=RESOURCES value=6",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=70",
            "D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=1, PlayerName=Me#1234",
            "D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=2, PlayerName=Enemy#5678",
            "D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=68 CardID=HERO_03",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
            "D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=70 CardID=HERO_08",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=DAMAGE value=20",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
            "D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=100 CardID=EDR_856",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=COST value=7",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=101 CardID=CATA_785",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=COST value=2",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=2",
            "D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=301 CardID=BE_009",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=302 CardID=BE_017",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY",
            "D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=2",
            "D 12:00:01.0000000 GameState.DebugPrintOptions() - id=9",
            "D 12:00:01.0000000 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=尤格 id=301 zone=PLAY zonePos=1 cardId=BE_009 player=1] error=NONE errorParam=",
            "D 12:00:01.0000000 GameState.DebugPrintOptions() -   option 2 type=POWER mainEntity=[entityName=恩佐斯 id=302 zone=PLAY zonePos=2 cardId=BE_017 player=1] error=NONE errorParam=",
            "D 12:00:01.1000000 GameState.DebugPrintEntityChoices() - id=5 Player=Me#1234 TaskList=12 ChoiceType=TARGET CountMin=1 CountMax=1",
            "D 12:00:01.1000000 GameState.DebugPrintEntityChoices() -   Source=[entityName=古神的眼线 id=399 zone=PLAY zonePos=3 cardId=CATA_200 player=1]",
            "D 12:00:01.1000000 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=萨维斯 id=100 zone=HAND zonePos=1 cardId=EDR_856 player=1]",
            "D 12:00:01.1000000 GameState.DebugPrintEntityChoices() -   Entities[1]=[entityName=暮光祭礼 id=101 zone=HAND zonePos=2 cardId=CATA_785 player=1]",
        ]:
            parsed = log_op.parse_line(ln)
            if parsed is not None:
                log_state.update_state(gs, parsed)
            planner._tracker.feed_line(ln)

        # 1) Old God target validation allows Yogg BE_009t2 on Enemy Hero (70) and N'Zoth BE_017t4 on Friendly Minion (301)
        assert planner._allows_advice_step(
            {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 301, "ability": "BE_009t2", "targetEntityId": 70}
        ) is True
        assert planner._allows_advice_step(
            {"type": "ACTIVATE_OLD_GOD", "sourceEntityId": 302, "ability": "BE_017t4", "targetEntityId": 301}
        ) is True

        # 2) ChoiceType=TARGET hand-card fallback when upstream choose rejects non-Character hand targets
        fake_client = SimpleNamespace(
            choose=lambda _req: {"ok": False, "error": "Could not resolve target entity 101."},
            request=lambda req: {
                "ok": True,
                "winProb": 0.88 if req["ownHand"][1]["cardId"] == "GAME_005" else 0.41,
            },
        )
        snap = StrategyState(gs)
        creq = planner._tracker.build_choice_request()
        prop, win_pct = planner._plan_choose(fake_client, creq, snap, revision=1)
        assert len(prop) == 1 and prop[0].target.kind == "hand_slot" and prop[0].target.index == 2
        assert abs((win_pct or 0) - 88.0) < 0.1

        clicked: list[tuple[int, int]] = []
        fake_click = SimpleNamespace(
            _IS_MACOS=True,
            choose_card=lambda idx, cnt: clicked.append((idx, cnt)) or True,
            cancel_click=lambda: None,
        )
        mc = manual_controller.ManualController(
            executor=manual_controller.ClickExecutor(click_module=fake_click, sleep_func=lambda _s: None)
        )
        ad = adapt_action(prop[0], snap)
        res = mc.execute(ad.manual_action, snap)
        assert res.executed is True and clicked == [(1, 2)]

        # 3) Postcondition recognizes in-place hand transform (entity_id unchanged, card_id -> GAME_005)
        before_s = SimpleNamespace(
            target_choice_id=None,
            my_minions=[],
            oppo_minions=[],
            my_hero=SimpleNamespace(health=30, damage=0, armor=0),
            oppo_hero=SimpleNamespace(health=30, damage=0, armor=0),
            my_hand_cards=[SimpleNamespace(entity_id="101", card_id="CATA_785", cost=2)],
            power_options={},
        )
        after_s = SimpleNamespace(
            target_choice_id=None,
            my_minions=[],
            oppo_minions=[],
            my_hero=SimpleNamespace(health=30, damage=0, armor=0),
            oppo_hero=SimpleNamespace(health=30, damage=0, armor=0),
            my_hand_cards=[SimpleNamespace(entity_id="101", card_id="GAME_005", cost=0)],
            power_options={},
        )
        assert RecommendationFlow._postcondition("target_selected", before_s, after_s, None, "101") is True

        # 4) Anti-rope 32s turn-clock guard bypasses human_like_pause once turn elapsed >= 32s
        monkeypatch.setattr(FSM_action, "human_like_settings", lambda: {"enabled": True, "hand_hover_enabled": True})
        FSM_action._my_turn_started_at = FSM_action.time.monotonic() - 35.0
        assert FSM_action._human_like_post_action_pause() is False
    finally:
        log_state.MY_NAME = orig_my_name


def test_old_god_second_ability_ignores_reordered_power_options():
    """Regression: after N'Zoth (BE_017) uses 1st skill BE_017t5, Power.log reorders subOptions
    (putting BE_017t3 at subOption 1 and BE_017t5 at subOption 3). The visual 4-card Old God
    panel keeps the fixed card_rules.json slot order (BE_017t3 = slot 2, target_required=False).
    """
    from hpc_operator.core.adapters.legacy.recommendation import adapt_action

    nzoth = _make_card("50", "BE_017", "MINION", name="恩佐斯，梦境之末", zone_pos=2)
    nzoth.num_turns_in_play = 1
    ally = _make_card("49", "CS2_231", "MINION", name="小精灵", zone_pos=1)
    snap = _make_state(
        turn=19,
        my_minions=[ally, nzoth],
        power_options={
            "50": {
                "choices": {
                    0: {"card_id": "BE_017t4"},  # reordered by playability!
                    1: {"card_id": "BE_017t3"},  # 恩佐斯的召唤 moved to subOption 1!
                    2: {"card_id": "BE_017t6"},
                    3: {"card_id": "BE_017t5"},  # already used -> moved to subOption 3!
                }
            }
        },
    )
    prop = ProposedAction(
        action_id="og-nzoth-2",
        frame_id="f-19",
        created_at=0.0,
        turn_number=19,
        log_revision=10,
        action=ActionKind.USE_ABILITY,
        raw_instruction="发动古神技能恩佐斯的召唤",
        normalized_instruction="发动古神技能恩佐斯的召唤",
        source=SlotRef(kind="board_slot", owner="friendly", index=2),
        entity_id="50",
        choice_card_id="BE_017t3",
        choice_name="恩佐斯的召唤",
    )
    adapted = adapt_action(prop, snap)
    assert adapted.manual_action.choice_index == 2  # Fixed visual slot 3 (0-indexed 2), NOT subOption 1!
    assert adapted.manual_action.target is None


def test_load_config_autofills_and_persists_default_log_root_and_battletag(tmp_path):
    """First-run load_config() should auto-fill default log_root & local BattleTag and persist them."""
    import json
    from engine import state as engine_state

    fake_logs = tmp_path / "Logs"
    sess_dir = fake_logs / "Hearthstone_2026_12_16_18_00_00"
    sess_dir.mkdir(parents=True)
    (sess_dir / "Power.log").write_text(
        "D 18:01:02.1000000 GameState.DebugPrintEntityChoices() - id=1 Player=TestHero#12345 TaskList=1\n"
        "D 18:01:03.0000000 GameState.SendChoices() - id=1 ChoiceType=MULLIGAN\n"
        "D 18:01:04.0000000 GameState.DebugPrintEntityChoices() - id=2 Player=Opponent#9999 TaskList=2\n"
        "D 18:01:05.2000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=Opponent#9999 tag=TURN value=2\n",
        encoding="utf-8",
    )

    cfg_path = tmp_path / "ui_config.json"
    orig_cfg_path = engine_state.CONFIG_PATH
    try:
        engine_state.CONFIG_PATH = cfg_path
        with patch.object(engine_state, "detect_default_log_root", return_value=str(fake_logs)):
            cfg = engine_state.load_config()
        assert cfg["log_root"] == str(fake_logs)
        assert cfg["name"] == "TestHero#12345"
        assert cfg["human_like"]["enabled"] is True
        assert cfg_path.is_file()
        persisted = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert persisted["log_root"] == str(fake_logs)
        assert persisted["name"] == "TestHero#12345"
        assert persisted["human_like"]["enabled"] is True
    finally:
        engine_state.CONFIG_PATH = orig_cfg_path


def test_prepare_action_displays_prepare_instead_of_trade():
    from hpc_operator.core.adapters.legacy.recommendation import adapt_action, describe_adapted

    prepare_card = SimpleNamespace(
        entity_id="901",
        card_id="TOY_000_PREPARE_TEST",
        cardtype="MINION",
        name="时光预备随从",
        cost=2,
    )
    trade_card = SimpleNamespace(
        entity_id="902",
        card_id="SW_000_TRADE_TEST",
        cardtype="SPELL",
        name="可交易法术",
        cost=1,
    )
    state = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=5,
        my_hand_cards=[prepare_card, trade_card],
    )

    prep_proposed = ProposedAction(
        action_id="prep-1",
        frame_id="frame-1",
        created_at=1.0,
        turn_number=5,
        log_revision=1,
        action=ActionKind.TRADE_CARD,
        source=SlotRef("hand_slot", index=1),
        raw_instruction="预备「时光预备随从」",
        normalized_instruction="预备「时光预备随从」",
        source_name="时光预备随从",
        entity_id="901",
    )
    trade_proposed = ProposedAction(
        action_id="trade-1",
        frame_id="frame-2",
        created_at=1.0,
        turn_number=5,
        log_revision=1,
        action=ActionKind.TRADE_CARD,
        source=SlotRef("hand_slot", index=2),
        raw_instruction="交易「可交易法术」",
        normalized_instruction="交易「可交易法术」",
        source_name="可交易法术",
        entity_id="902",
    )

    click_stub = RecordingClickStub()
    op = OperationLayer(click_module=click_stub, sleep_func=lambda _s: None)

    prep_adapted = adapt_action(prep_proposed, state)
    assert prep_adapted.postcondition == "tempt_mana_spent"
    assert describe_adapted(prep_adapted, prep_proposed, state) == "预备1号位手牌"
    prep_out = op.execute_proposed(prep_proposed, state)
    assert prep_out.executed is True
    assert "预备1号位手牌" in prep_out.adapted.description
    assert prep_out.execution.message == "已预备手牌：时光预备随从"

    trade_adapted = adapt_action(trade_proposed, state)
    assert trade_adapted.postcondition == "hand_card_left"
    assert describe_adapted(trade_adapted, trade_proposed, state) == "交易2号位手牌"
    trade_out = op.execute_proposed(trade_proposed, state)
    assert trade_out.executed is True
    assert "交易2号位手牌" in trade_out.adapted.description
    assert trade_out.execution.message == "已交易手牌：可交易法术"


def test_model_target_deck_inference_and_activation_auto_sync(tmp_path: Path, monkeypatch):
    """Switching to a deck-specific HearthPilot model auto-syncs the matching deck strategy."""
    import json
    from hpc_operator.perception import config
    from hpc_sim_pilot.planner import HearthPilotPlanner
    from hpc_sim_pilot.training_service import HearthPilotTrainingService

    svc = HearthPilotTrainingService(project_root=tmp_path)
    # 1. Inference rules: deck-specific models match; multi-deck / full-pool models return None
    assert svc._infer_model_target_deck({
        "display_name": "HSTF 主厨德（5万局魔改版）",
        "primary_deck_label": "主厨德",
        "source": "portable",
    }) == "主厨德"
    assert svc._infer_model_target_deck({
        "display_name": "打脸法-MPS-2h",
        "primary_deck_label": "打脸法",
        "source": "trained",
    }) == "打脸法"
    # Custom-named trained run (e.g. "直伤法") matches closest built-in Mage archetype via run_meta.json custom_deck_code
    custom_run_dir = tmp_path / "run_burn_mage"
    custom_run_dir.mkdir()
    (custom_run_dir / "run_meta.json").write_text(
        json.dumps({
            "primary_deck_label": "直伤法",
            "custom_deck_code": "AAECAf0EBLKHB4i+B63aB+H2Bw2zhwf5mwfopQeLsQfWsgfWvAeSxAesxgeqyQed2QeT2gf79Qe/jAgAAA==",
        }),
        encoding="utf-8",
    )
    assert svc._infer_model_target_deck({
        "display_name": "直伤法-MPS-2h",
        "primary_deck_label": "直伤法",
        "source": "trained",
        "run_dir": str(custom_run_dir),
    }) == "打脸法"
    assert svc._infer_model_target_deck({
        "display_name": "官方权重 · zhuchude",
        "primary_deck_label": "内置 52 套标准卡组",
        "source": "official",
        "source_label": "自定义引擎权重",
        "checkpoint_path": str(tmp_path / "zhuchude.pt"),
        "pilot_root": str(tmp_path / "HSTF 主厨德 训练版"),
    }) == "主厨德"
    assert svc._infer_model_target_deck({
        "display_name": "官方 HearthPilot R12a",
        "primary_deck_label": "内置 52 套标准卡组",
        "source": "official",
        "source_label": "官方模型",
        "filename": "hearthpilot-r12a-eotv3-mild-18k.pt",
    }) is None
    assert svc._infer_model_target_deck({
        "display_name": "全池自博弈 · 12-19 17:52",
        "primary_deck_label": "全池随机采样",
        "source": "trained",
    }) is None

    # 2. End-to-end activation auto-syncs ui_config strategy when currently in HearthPilot mode
    fake_ckpt = tmp_path / "zhuchude.pt"
    fake_ckpt.write_bytes(b"stub-checkpoint")
    cfg_path = tmp_path / "ui_config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(config, "_UI_CONFIG_CACHE", None)
    config.atomic_write_ui_config({"strategy": "hearthpilot:防战", "hearthpilot": {}}, cfg_path)

    fake_model = {
        "id": "import:chef-test",
        "display_name": "HSTF 主厨德（5万局魔改版）",
        "source": "portable",
        "source_label": "便携推理模型",
        "primary_deck_label": "主厨德",
        "checkpoint_path": str(fake_ckpt),
        "location_display": "zhuchude.pt",
        "is_portable": False,
    }
    monkeypatch.setattr(svc, "get_model", lambda mid: fake_model if mid == "import:chef-test" else None)
    monkeypatch.setattr(svc, "list_models", lambda: [fake_model])
    monkeypatch.setattr(HearthPilotPlanner, "start_client", staticmethod(lambda _paths: SimpleNamespace(stop=lambda: None)))

    res = svc.activate_inference_model("import:chef-test")
    assert res["ok"] is True
    assert res["synced_deck_name"] == "主厨德"
    assert res["synced_strategy"] == "hearthpilot:主厨德"
    assert config.strategy_setting() == "hearthpilot:主厨德"

    # Does NOT hijack non-HearthPilot modes (e.g. external SDK plugin)
    config.atomic_write_ui_config({"strategy": "ext:custom.bot", "hearthpilot": {}}, cfg_path)
    monkeypatch.setattr(config, "strategy_setting", lambda: "ext:custom.bot")
    res_ext = svc.activate_inference_model("import:chef-test")
    assert res_ext["synced_strategy"] is None
    assert res_ext["synced_deck_name"] is None


def test_list_models_preserves_pilot_root_and_skips_redundant_cold_verify(tmp_path: Path, monkeypatch):
    """Real `list_models()` -> `activate_inference_model()` preserves `pilot_root` for deck sync
    and skips redundant cold `start_client` when re-applying an already-active checkpoint."""
    import json
    from hpc_operator.perception import config
    from hpc_sim_pilot.planner import HearthPilotPlanner
    from hpc_sim_pilot.training_service import HearthPilotTrainingService

    fork_dir = tmp_path / "HSTF 主厨德 训练版"
    (fork_dir / "exp" / "bin" / "Release" / "net10.0").mkdir(parents=True, exist_ok=True)
    (fork_dir / "checkpoints").mkdir(parents=True, exist_ok=True)
    (fork_dir / "exp" / "autostone_advisor_bridge.py").write_text("# stub\n", encoding="utf-8")
    (fork_dir / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll").write_bytes(b"MZstub")
    (fork_dir / "exp" / "standard-decks-v3722.json").write_text(
        json.dumps({"防战": "AAEC_WAR", "主厨德": "AAEC_DRU"}, ensure_ascii=False),
        encoding="utf-8",
    )
    ckpt = fork_dir / "checkpoints" / "zhuchude1219.pt"
    ckpt.write_bytes(b"stub-pt")

    cfg_path = tmp_path / "ui_config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(config, "_UI_CONFIG_CACHE", None)
    config.atomic_write_ui_config(
        {
            "strategy": "hearthpilot:防战",
            "hearthpilot": {"pilot_root": str(fork_dir), "checkpoint": "zhuchude1219.pt"},
        },
        cfg_path,
    )

    svc = HearthPilotTrainingService(project_root=tmp_path)
    listed = svc.list_models()
    target = next(m for m in listed if m["id"] == "official:zhuchude1219.pt")
    assert target["pilot_root"] == str(fork_dir.resolve())
    assert target["primary_deck_label"] == "主厨德"
    assert target["is_active_inference"] is True

    start_calls = []
    monkeypatch.setattr(
        HearthPilotPlanner,
        "start_client",
        staticmethod(lambda paths: (start_calls.append(paths), SimpleNamespace(stop=lambda: None))[1]),
    )
    res = svc.activate_inference_model("official:zhuchude1219.pt")
    assert res["ok"] is True
    assert res["synced_deck_name"] == "主厨德"
    assert res["synced_strategy"] == "hearthpilot:主厨德"
    assert config.strategy_setting() == "hearthpilot:主厨德"
    # Already-active checkpoint skips redundant ~20s cold start_client verification
    assert start_calls == []


def test_sync_decks_log_auto_follows_cross_class_queued_deck(tmp_path: Path):
    """When UI strategy is left on Warrior but Hearthstone queues Chef Druid, live Decks.log auto-follows."""
    from hpc_sim_pilot.planner import (
        HearthPilotPlanner,
        deckstring_card_counts,
        list_strategy_deck_codes,
        normalize_deckstring_hero,
    )

    codes_map = list_strategy_deck_codes()
    chef_code = codes_map["hearthpilot:主厨德"]
    assert sum(deckstring_card_counts(chef_code).values()) == 30

    power_log = tmp_path / "Power.log"
    power_log.write_text("", encoding="utf-8")
    decks_log = tmp_path / "Decks.log"
    decks_log.write_text(
        "I 02:10:01.0000000 Deck Contents Received:\n"
        "I 02:10:01.0000000 ### 自定义德鲁伊2\n"
        f"I 02:10:01.0000000 {chef_code}\n"
        "I 02:10:05.0000000 Finding Game With Deck:\n"
        "I 02:10:05.0000000 ### 自定义德鲁伊2\n",
        encoding="utf-8",
    )

    reports: list[str] = []
    planner = HearthPilotPlanner(
        strategy_key="hearthpilot:防战",
        log_path=power_log,
        report=reports.append,
    )
    assert planner.tracker.deck_name == "防战"

    planner.sync_decks_log(decks_log)
    assert planner.tracker.deck_name == "主厨德"
    assert planner.tracker.deck_code == normalize_deckstring_hero(chef_code)
    assert any("自动跟随" in msg and "主厨德" in msg for msg in reports)















