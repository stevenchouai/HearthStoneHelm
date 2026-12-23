from types import SimpleNamespace
from unittest.mock import Mock

from engine import automation, resident, settings, state, system
from hpc_operator.actuator import click_driver as click
from hpc_operator.actuator import fsm_action as fsm
from hpc_operator.actuator.fsm_runtime import ocr_probes
from hpc_operator.perception import config, log_state
from hpc_operator.viewport import display_mapping, hs_window, screen_regions
from hpc_strategies.hsbox.box_api import health, launcher
from hpc_strategies.hsbox.box_api.devtools import is_box_page
from hpc_strategies.hsbox.box_api.dom_capture import DomOnlyCapture
from hpc_strategies.hsbox.box_api.reader import BoxApiRecommendationReader


def test_status_hearthstone_client_size_ignores_unavailable_geometry(monkeypatch):
    monkeypatch.setattr(system.sys, "platform", "win32")
    for size in (None, (0, 0)):
        monkeypatch.setattr(hs_window, "current_client_size", lambda: size)
        assert system.hearthstone_client_size() is None

    monkeypatch.setattr(hs_window, "current_client_size", lambda: (1600, 900))
    assert system.hearthstone_client_size() == {"width": 1600, "height": 900}


def test_align_hearthstone_window_does_not_report_success_for_a_different_size(monkeypatch):
    monkeypatch.setattr(settings.sys, "platform", "win32")
    monkeypatch.setattr(hs_window, "hearthstone_hwnd", lambda: 100)
    monkeypatch.setattr(hs_window, "current_client_size", lambda hwnd: (1600, 900))
    monkeypatch.setattr(hs_window, "has_thickframe", lambda hwnd: True)
    resize = Mock(return_value=(1919, 1080))
    monkeypatch.setattr(hs_window, "set_client_size", resize)

    result = settings.api_align_hs_window()
    assert not result["ok"]
    assert (result["width"], result["height"]) == (1919, 1080)
    resize.assert_called_once_with(1920, 1080, hwnd=100)

    monkeypatch.setattr(hs_window, "current_client_size", lambda hwnd: (1920, 1080))
    assert settings.api_align_hs_window()["ok"]
    assert resize.call_count == 1


def test_box_strategy_is_windows_only(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(config.sys, "platform", "win32")
    config.save_strategy_setting("hsbox")
    assert config.strategy_setting() == "hsbox"
    assert config.uses_box_ai()
    monkeypatch.setattr(config.sys, "platform", "darwin")
    assert "hsbox" not in config.strategy_choices()
    assert not config.uses_box_ai()
    assert any(key.startswith("hearthpilot:") for key in config.strategy_choices())


def test_windows_defaults_to_box_dom(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "fresh_ui_config.json")
    monkeypatch.setattr(config.sys, "platform", "win32")
    monkeypatch.delenv("HS_BOX_DOM", raising=False)
    assert config.strategy_setting() == "hsbox"
    assert config.uses_box_ai() is True
    assert config.box_dom_settings()["enabled"] is True

    # Explicitly disabling DOM switches cleanly to Box OCR
    saved = config.save_box_dom_setting(enabled=False)
    assert saved["enabled"] is False
    assert config.box_dom_settings()["enabled"] is False


def test_selecting_box_wires_distinct_rois_without_a_pilot_engine(monkeypatch):
    for attr in ("recommendation_config", "recommendation_capture", "mulligan_capture",
                 "recommendation_flow", "auto_mulligan_flow", "recommendation_parser",
                 "recommendation_reader", "mulligan_reader", "recommendation_validator",
                 "_box_dom_dom_only", "_box_dom_dom_reader", "_box_dom_mulligan_reader",
                 "_box_dom_ocr_fallback", "_box_dom_mulligan_dumped", "_box_fallback"):
        monkeypatch.setattr(fsm, attr, getattr(fsm, attr))
    monkeypatch.setattr(fsm, "strategy_setting", lambda: "hsbox")
    monkeypatch.setattr(fsm, "uses_box_ai", lambda key: key == "hsbox")
    monkeypatch.setattr(fsm, "box_dom_settings", lambda: {**config.DEFAULT_BOX_DOM, "enabled": True})
    engine = Mock(side_effect=AssertionError("Box starts without HearthPilot"))
    monkeypatch.setattr(fsm, "get_decision_engine", engine)
    fsm.initialize_recommendation_automation()
    assert fsm.recommendation_flow.box_ai
    assert fsm.recommendation_capture.roi == fsm.recommendation_config.recommendation_roi
    assert fsm.mulligan_capture.roi == fsm.recommendation_config.mulligan_recommendation_roi
    engine.assert_not_called()


def test_dom_success_and_ocr_fallback_use_the_same_window_guard():
    cfg = SimpleNamespace(recommendation_roi=(0, 0, 10, 10), desktop_size=(1920, 1080))
    screenshot = Mock()
    capture = DomOnlyCapture(cfg, window_reader=lambda: (42, True, (1920, 1080)),
                             process_checker=lambda: True, ocr_capture=screenshot)
    box = SimpleNamespace(read_text=Mock(return_value="结束回合"), last_error="")
    ocr = SimpleNamespace(read=lambda frames, roi: roi(frames()))
    reader = BoxApiRecommendationReader(cfg, fallback=ocr, source=box, stable_interval_seconds=0)
    assert reader.read(capture.capture, capture.crop_recommendation).backend == "box_dom"
    screenshot.capture.assert_not_called()
    box.read_text.return_value = ""
    assert reader.read(capture.capture, capture.crop_recommendation) is screenshot.crop_recommendation.return_value
    screenshot.capture.assert_called_once_with(ocr_panel_ok=True)


def test_box_cdp_only_accepts_local_approved_targets():
    page = {"url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/analysis",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/123"}
    assert is_box_page(page, 9222)
    assert not is_box_page({**page, "url": "https://lushi.163.com.example.org"}, 9222)
    assert not is_box_page({**page, "webSocketDebuggerUrl": page["webSocketDebuggerUrl"].replace("127.0.0.1", "example.org")}, 9222)
    assert not is_box_page(page, 9223)


def test_box_preflight_blocks_hung_box(monkeypatch):
    monkeypatch.setattr(config, "uses_box_ai", lambda: True)
    monkeypatch.setattr(state.CTRL, "advisor", None)
    monkeypatch.setattr(health, "box_health", lambda **_: "hung")
    ok, reason = automation.start_automation()
    assert not ok
    assert "盒子无响应" in reason


def test_env_install_manager_skips_probe_while_running_and_caches(monkeypatch, tmp_path):
    import env_bootstrap

    calls = 0

    def fake_probe(_root):
        nonlocal calls
        calls += 1
        return {
            "ok": True,
            "ready": False,
            "pilot_ready": False,
            "components": [],
            "summary": f"probe-{calls}",
        }

    monkeypatch.setattr(env_bootstrap, "probe_environment", fake_probe)
    mgr = env_bootstrap.EnvInstallManager(tmp_path)

    first = mgr.snapshot()
    assert calls == 1
    assert first["summary"] == "probe-1"

    # Immediate repeat within TTL hits cache instead of re-spawning subprocesses
    second = mgr.snapshot()
    assert calls == 1
    assert second["summary"] == "probe-1"

    # While an install is actively running, snapshot must never probe .venv even past TTL
    mgr._running = True
    mgr._last_probe_at = 0.0
    during = mgr.snapshot()
    assert calls == 1
    assert during["installer"]["running"] is True


def test_box_launcher_supports_ocr_and_dom_modes():
    spawned = []
    # OCR mode launches HSAng.exe without --remote-debugging-port when not running
    res_ocr = launcher.launch_box_for_mode(
        "ocr",
        find_exe=lambda _e: r"C:\炉石传说盒子\HSAng.exe",
        running_processes=lambda: [],
        spawn=lambda exe, port: spawned.append((exe, port)),
    )
    assert res_ocr["ok"] is True
    assert res_ocr["action"] == "launched"
    assert spawned == [(r"C:\炉石传说盒子\HSAng.exe", None)]

    # DOM mode launches HSAng.exe with --remote-debugging-port=9222 and waits for port alive
    spawned.clear()
    alive_state = {"ready": False}

    def fake_spawn(exe, port):
        spawned.append((exe, port))
        alive_state["ready"] = True

    res_dom = launcher.launch_box_for_mode(
        "dom",
        port=9222,
        find_exe=lambda _e: r"C:\炉石传说盒子\HSAng.exe",
        running_processes=lambda: [],
        port_alive=lambda _p: alive_state["ready"],
        spawn=fake_spawn,
        sleep=lambda _s: None,
    )
    assert res_dom["ok"] is True
    assert res_dom["action"] == "launched"
    assert spawned == [(r"C:\炉石传说盒子\HSAng.exe", 9222)]


def test_api_launch_box_routes_to_launcher_on_windows(monkeypatch):
    monkeypatch.setattr(settings.sys, "platform", "win32")
    monkeypatch.setattr(
        launcher,
        "launch_box_for_mode",
        lambda **kw: {"ok": True, "action": "launched", "message": f"mode={kw['mode']} port={kw['port']}"},
    )
    monkeypatch.setattr(
        launcher,
        "box_runtime_status",
        lambda **kw: {"running": True, "cdp_ready": True, "port": kw["port"], "exe_path": r"C:\炉石传说盒子\HSAng.exe"},
    )
    res = settings.api_launch_box({"mode": "dom"})
    assert res["ok"] is True
    assert "mode=dom" in res["message"]
    assert res["box_status"]["cdp_ready"] is True


def test_hero_card_in_hand_reads_zone_position_tag():
    ls = log_state.LogState()
    hero_card = log_state.CardEntity("CATA_190h")
    hero_card.set_tag("CARDTYPE", "HERO")
    hero_card.set_tag("ZONE", "HAND")
    hero_card.set_tag("ZONE_POSITION", "3")
    hero_card.set_tag("CONTROLLER", "1")
    hero_card.set_tag("COST", "10")
    hero_card.set_tag("HEALTH", "30")
    hero_card.set_tag("ARMOR", "12")
    ls.my_player_id = "1"
    entity = hero_card.generate_strategy_entity(ls, entity_id="18")
    assert entity is not None
    assert entity.zone_pos == 3

    hp_card = log_state.CardEntity("HERO_02bp")
    hp_card.set_tag("CARDTYPE", "HERO_POWER")
    hp_card.set_tag("ZONE", "PLAY")
    hp_card.set_tag("ZONE_POSITION", "2")
    hp_card.set_tag("CONTROLLER", "1")
    hp_entity = hp_card.generate_strategy_entity(ls, entity_id="76")
    assert hp_entity is not None
    assert hp_entity.zone_pos == 2


def test_hearthpilot_tasklist_turn_ready_requires_visual_step_ready():
    synced = []

    class _Tracker:
        has_task_list_stream = True
        has_visual_step_stream = True
        rem = None

        def is_our_main_turn(self):
            return True

        def client_animations_idle(self):
            return True

        def turn_start_wait_remaining(self, now, settle_delay=0.0):
            assert settle_delay == 0.0
            return self.rem

    tracker = _Tracker()
    engine = SimpleNamespace(
        tracker=tracker,
        sync_power_log=lambda: synced.append(1),
        _clock=lambda: 100.0,
    )
    fsm = SimpleNamespace(
        recommendation_flow=SimpleNamespace(box_ai=False),
        get_decision_engine=lambda: engine,
    )
    assert ocr_probes._hearthpilot_tasklist_turn_ready(fsm) is False
    assert len(synced) == 1
    tracker.rem = 0.0
    assert ocr_probes._hearthpilot_tasklist_turn_ready(fsm) is True
    assert len(synced) == 2


def test_side_point_maps_client_coords_to_screen_before_hit_test(monkeypatch):
    mapping = display_mapping.DisplayMapping(
        hwnd=42, client=(0, 0, 1920, 1080), screen_left=960, screen_top=557
    )
    seen = []

    def _fake_hit(sx, sy, hwnd):
        seen.append((sx, sy, hwnd))
        return (sx, sy) == (2660, 1057)

    monkeypatch.setattr(click, "point_targets_hearthstone", _fake_hit)
    pt = click.side_point(42, preferred=(1700, 500), mapping=mapping)
    assert pt == (1700, 500)
    assert seen == [(2660, 1057, 42)]


def test_resident_ensure_box_ready_auto_restarts_missing_box_in_dom_mode(monkeypatch):
    monkeypatch.setattr(resident.sys, "platform", "win32")
    monkeypatch.setattr(config, "uses_box_ai", lambda *a, **kw: True)
    monkeypatch.setattr(
        config,
        "box_dom_settings",
        lambda: {"enabled": True, "port": 9222, "exe_path": r"C:\炉石传说盒子\HSAng.exe"},
    )
    monkeypatch.setattr(resident, "stop_reason", lambda: None)

    state_seq = iter(["missing", "running"])
    cdp_seq = iter([False, True])
    launched = []

    monkeypatch.setattr(health, "box_health", lambda force=False: next(state_seq, "running"))
    monkeypatch.setattr(
        launcher,
        "box_runtime_status",
        lambda *, port=9222, exe="": {"running": True, "cdp_ready": next(cdp_seq, True), "port": port, "exe_path": exe},
    )
    monkeypatch.setattr(
        launcher,
        "launch_box_for_mode",
        lambda *, mode="dom", port=9222, exe="", restart_if_running=True, force_restart=False: (
            launched.append({"mode": mode, "port": port, "exe": exe, "restart_if_running": restart_if_running, "force_restart": force_restart}),
            {"ok": True, "action": "launched"},
        )[1],
    )

    ok, err = resident.ensure_box_ready()
    assert ok is True
    assert err == ""
    assert len(launched) == 1
    assert launched[0]["mode"] == "dom"
    assert launched[0]["port"] == 9222
    assert launched[0]["exe"] == r"C:\炉石传说盒子\HSAng.exe"


def test_panel_detector_detects_dark_red_box_header_and_rejects_flat():
    import numpy as np
    from PIL import Image

    # Synthetic dark-red header (RGB 78, 42, 44) with white text strokes for pixel std >= 8
    arr = np.zeros((160, 195, 3), dtype=np.uint8)
    arr[:40, :, :] = (78, 42, 44)
    arr[10:24, 14:90, :] = (235, 235, 235)
    arr[45:, :, :] = (28, 22, 24)
    arr[60:80, 16:120, :] = (210, 210, 210)
    assert screen_regions.panel_visible(Image.fromarray(arr)) is True

    # Flat dark background (no header)
    flat = np.full((160, 195, 3), (30, 34, 42), dtype=np.uint8)
    assert screen_regions.panel_visible(Image.fromarray(flat)) is False


def test_launch_box_for_mode_ocr_force_restarts_existing_process():
    terminated = []
    spawned = []
    procs_state = [SimpleNamespace(pid=1234)]

    def _running():
        return list(procs_state)

    def _terminate(proc):
        terminated.append(proc.pid)
        procs_state.clear()

    def _spawn(exe_path, port):
        spawned.append((exe_path, port))

    res = launcher.launch_box_for_mode(
        mode="ocr",
        force_restart=True,
        find_exe=lambda _exe: r"C:\炉石传说盒子\HSAng.exe",
        running_processes=_running,
        terminate=_terminate,
        spawn=_spawn,
        sleep=lambda _s: None,
    )
    assert res["ok"] is True
    assert res["action"] == "restarted"
    assert terminated == [1234]
    assert spawned == [(r"C:\炉石传说盒子\HSAng.exe", None)]


def test_cold_paddle_ocr_not_triggered_during_windows_hearthpilot_turn_wait(monkeypatch):
    """Windows HearthPilot mode with active PowerTaskList must not trigger a ~35s cold PaddleOCR load."""
    monkeypatch.setattr(ocr_probes.sys, "platform", "win32")
    cold_backend = SimpleNamespace(_use_apple_vision=False, engine=None, engine_factory=None)
    warm_backend = SimpleNamespace(_use_apple_vision=False, engine=object(), engine_factory=None)

    ocr_calls = []
    now = [100.0]
    tasklist_ready = [False]

    class _FakeTracker:
        has_task_list_stream = True
        has_visual_step_stream = False

        def is_our_main_turn(self):
            return tasklist_ready[0]

        def client_animations_idle(self):
            return tasklist_ready[0]

    fake_engine = SimpleNamespace(tracker=_FakeTracker(), sync_power_log=lambda: None)
    fake_fsm = SimpleNamespace(
        log_state=SimpleNamespace(game_generation=1),
        player_turn_ready_key=None,
        _turn_ready_probe_key=None,
        _turn_ready_next_probe_at=0.0,
        _turn_end_last_text="",
        _turn_end_last_lines=[],
        time=SimpleNamespace(monotonic=lambda: now[0]),
        recommendation_config=SimpleNamespace(turn_start_probe_interval_seconds=2.0),
        recommendation_flow=SimpleNamespace(box_ai=False),
        mulligan_reader=SimpleNamespace(backend=cold_backend),
        recommendation_reader=SimpleNamespace(backend=cold_backend),
        get_decision_engine=lambda: fake_engine,
        end_turn_button_present=lambda: (ocr_calls.append(now[0]), False)[1],
        _report_automation_diagnostic=lambda _code, _msg: None,
        _on_player_turn_became_ready=lambda _s, _k: None,
        manual_controller=SimpleNamespace(output=lambda _m: None),
        _box_dom_dom_only=False,
        _box_dom_dom_reader=None,
    )
    snap = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=2, log_revision=1)

    assert ocr_probes.ocr_backend_is_cold_paddle(fake_fsm) is True
    # Within the 10s PowerTaskList grace window, PaddleOCR is NOT cold-loaded
    for dt in (0.0, 1.5, 4.0, 8.0):
        now[0] = 100.0 + dt
        assert ocr_probes.player_turn_ready(fake_fsm, snap) is False
    assert ocr_calls == []

    # Once PowerTaskList turns idle, turn becomes ready immediately with zero OCR calls
    tasklist_ready[0] = True
    now[0] = 109.0
    assert ocr_probes.player_turn_ready(fake_fsm, snap) is True
    assert ocr_calls == []

    # Warm backend reports not cold
    fake_fsm.mulligan_reader = SimpleNamespace(backend=warm_backend)
    assert ocr_probes.ocr_backend_is_cold_paddle(fake_fsm) is False


def test_hearthpilot_planner_warmup_async_runs_once_and_recovers(tmp_path, monkeypatch):
    import threading
    from hpc_sim_pilot.planner import HearthPilotPlanner

    done = threading.Event()
    calls = []

    planner = HearthPilotPlanner.__new__(HearthPilotPlanner)
    planner._lock = threading.RLock()
    planner._client = None
    planner._injected_client = None
    planner._fixed_log_path = None
    planner._warmup_started = False
    ckpt = tmp_path / "m.pt"
    dll = tmp_path / "Experiment.dll"
    ckpt.write_bytes(b"pt")
    dll.write_bytes(b"dll")
    planner._paths = {"checkpoint": ckpt, "worker_dll": dll}

    def fake_ensure():
        calls.append(1)
        planner._client = SimpleNamespace(stop=lambda: None)
        done.set()
        return planner._client

    monkeypatch.setattr(planner, "_ensure_client", fake_ensure)
    assert planner.warmup_async() is True
    assert planner.warmup_async() is False  # idempotent while warming/warmed
    assert done.wait(timeout=3.0)
    assert len(calls) == 1


def test_choosing_card_windows_hearthpilot_skips_cold_paddle_ocr_and_warms_async(monkeypatch):
    """ChoosingCardAction on Windows HearthPilot mode must warm up asynchronously and
    never trigger a ~35s cold PaddleOCR load to probe the confirm button."""
    monkeypatch.setattr(ocr_probes.sys, "platform", "win32")
    monkeypatch.setattr(fsm, "quitting_flag", False)
    monkeypatch.setattr(fsm, "mulligan_delay_generation", -1)
    monkeypatch.setattr(fsm, "log_state", SimpleNamespace(game_generation=1))
    monkeypatch.setattr(fsm, "print_out", lambda: None)
    monkeypatch.setattr(fsm, "uses_box_ai", lambda: False)
    monkeypatch.setattr(
        fsm,
        "recommendation_config",
        SimpleNamespace(mulligan_ready_delay_seconds=0.05),
    )
    cold_backend = SimpleNamespace(_use_apple_vision=False, engine=None, engine_factory=None)
    monkeypatch.setattr(fsm, "mulligan_reader", SimpleNamespace(backend=cold_backend))
    monkeypatch.setattr(fsm, "recommendation_reader", SimpleNamespace(backend=cold_backend))

    warmup_calls = []
    monkeypatch.setattr(
        fsm,
        "_decision_engine",
        SimpleNamespace(warmup_async=lambda: (warmup_calls.append(1), True)[1]),
    )
    ocr_probe_calls = []
    monkeypatch.setattr(
        fsm,
        "_ocr_confirm_button_present",
        lambda: (ocr_probe_calls.append(1), True)[1],
    )
    snaps = iter([
        SimpleNamespace(is_end=False, game_num_turns_in_play=0),
        SimpleNamespace(is_end=False, game_num_turns_in_play=0),
        SimpleNamespace(is_end=False, game_num_turns_in_play=1),
    ])
    monkeypatch.setattr(
        fsm,
        "refresh_snapshot",
        lambda: next(snaps, SimpleNamespace(is_end=False, game_num_turns_in_play=1)),
    )
    monkeypatch.setattr(fsm, "manual_controller", SimpleNamespace(output=lambda _m: None))

    out = fsm.ChoosingCardAction()
    assert out == fsm.FSM_BATTLING
    assert warmup_calls == [1]
    assert ocr_probe_calls == []







