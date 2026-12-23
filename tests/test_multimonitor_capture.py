"""Tests for multi-monitor (including negative-X secondary monitor) capture & overlays."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

from PIL import Image

from hpc_operator.viewport import display_mapping
from hpc_operator.viewport.display_mapping import (
    DisplayMapping,
    clamp_to_desktop,
    monitor_bounds_for_window,
)
from hpc_operator.viewport.screen_regions import (
    draw_region_boxes,
    draw_state_probe_points,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
DUAL_VIRTUAL_BOUNDS = (-3840, 0, 3840, 2160)
SECONDARY_MON_BOUNDS = (-3840, 0, 0, 2160)


class MultiMonitorCaptureTests(unittest.TestCase):
    def test_no_all_screens_false_in_runtime_code(self) -> None:
        offenders: list[str] = []
        for base in (REPO_ROOT / "packages", REPO_ROOT / "desktop" / "engine"):
            if not base.exists():
                continue
            for py_file in base.rglob("*.py"):
                text = py_file.read_text(encoding="utf-8", errors="ignore")
                if "all_screens=False" in text:
                    offenders.append(str(py_file.relative_to(REPO_ROOT)))
        self.assertEqual(offenders, [], f"Found single-monitor ImageGrab calls: {offenders}")

    def test_negative_x_secondary_monitor_mapping_and_clamp(self) -> None:
        mapping = DisplayMapping(
            hwnd=12345,
            client=(0, 0, 1920, 1080),
            screen_left=-2129,
            screen_top=567,
        )
        # End-turn button ROI on a left secondary monitor must keep negative X coords.
        screen_box = mapping.box_to_screen((1500, 440, 1750, 560), clamp=False)
        self.assertEqual(screen_box, (-629, 1007, -379, 1127))
        clamped = clamp_to_desktop(screen_box, size=(-3840, 0, 3840, 2160))
        self.assertEqual(clamped, (-629, 1007, -379, 1127))

    def test_draw_region_boxes_and_probes_on_secondary_monitor_canvas(self) -> None:
        mapping = DisplayMapping(
            hwnd=12345,
            client=(0, 0, 1920, 1080),
            screen_left=-2129,
            screen_top=567,
        )
        mon_bounds = SECONDARY_MON_BOUNDS
        canvas = Image.new("RGBA", (3840, 2160), (0, 0, 0, 0))
        with (
            mock.patch.object(display_mapping, "desktop_bounds", return_value=DUAL_VIRTUAL_BOUNDS),
            mock.patch.object(display_mapping, "monitor_bounds_for_window", return_value=mon_bounds),
        ):
            regions = draw_region_boxes(
                canvas,
                config=None,
                mapping=mapping,
                bounds=mon_bounds,
                origin=(-3840, 0),
            )
            self.assertTrue(regions)
            self.assertTrue(
                all(r.get("in_bounds") for r in regions),
                f"Some regions marked out of bounds on secondary monitor: {regions}",
            )
            probes = draw_state_probe_points(
                canvas,
                mapping=mapping,
                bounds=mon_bounds,
                origin=(-3840, 0),
            )
            self.assertTrue(all(p.get("in_bounds") for p in probes))
        # Verify pixels were actually drawn on canvas inside local coordinates
        # (left=-2129 + 3840 = 1711).
        bbox = canvas.getbbox()
        self.assertIsNotNone(bbox)
        self.assertGreaterEqual(bbox[0], 1600)
        self.assertLessEqual(bbox[2], 3840)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only Win32 layered overlay")
    def test_paint_layer_on_secondary_monitor_draws_boxes(self) -> None:
        from hpc_operator.viewport.region_overlay import paint_layer

        mapping = DisplayMapping(
            hwnd=12345,
            client=(0, 0, 1920, 1080),
            screen_left=-2129,
            screen_top=567,
        )
        with (
            mock.patch.object(display_mapping, "desktop_bounds", return_value=DUAL_VIRTUAL_BOUNDS),
            mock.patch.object(display_mapping, "monitor_bounds_for_window", return_value=SECONDARY_MON_BOUNDS),
        ):
            layer = paint_layer(
                3840,
                2160,
                panel_state=True,
                config=None,
                mapping=mapping,
                origin=(-3840, 0),
            )
        self.assertEqual(layer.size, (3840, 2160))
        # Check region around Hearthstone client on Monitor 2 (local x=1711..3631, y=567..1647)
        # has non-transparent overlay pixels drawn (green recommendation box, etc.).
        sub = layer.crop((1700, 560, 2200, 1300))
        self.assertIsNotNone(sub.getbbox())

    @unittest.skipUnless(sys.platform == "win32", "Windows-only Win32 ROI calibration")
    def test_calibration_session_negative_x_hit_test_and_drag(self) -> None:
        from hpc_operator.viewport.calibrate_roi import CalibrationSession

        mapping = DisplayMapping(
            hwnd=12345,
            client=(0, 0, 1920, 1080),
            screen_left=-2129,
            screen_top=567,
        )
        with (
            mock.patch.object(display_mapping, "desktop_bounds", return_value=DUAL_VIRTUAL_BOUNDS),
            mock.patch.object(display_mapping, "monitor_bounds_for_window", return_value=SECONDARY_MON_BOUNDS),
        ):
            session = CalibrationSession(
                selftest=True,
                ocr_enabled=False,
                mapping_provider=lambda: mapping,
            )
            session.origin_x = -3840
            session.origin_y = 0
            session.width = 3840
            session.height = 2160
            session._sync_boxes(mapping)

            box = list(session.active["box"])
            # Active box must be in real negative-X screen coords
            self.assertLess(box[0], 0)
            self.assertLess(box[2], 0)

            # Clamping keeps box on Monitor 2 [-3840, 0]
            clamped = session._clamp(box)
            self.assertEqual(clamped, box)

            # Move centered target card aside so it doesn't cover the active box center.
            session.card_offset = [1000, 0]

            # Hit-test uses monitor-local coords (screen_x - origin_x)
            cross = session._move_cross_rect()
            local_cx = ((cross[0] + cross[2]) // 2) - session.origin_x
            local_cy = ((cross[1] + cross[3]) // 2) - session.origin_y
            hit = session._hit_test(local_cx, local_cy, session.width, session.height)
            self.assertEqual(hit, ("cross", None))

            # Drag +40px right, +20px down in local coords shifts screen box by (+40, +20)
            session._on_mouse_down(local_cx, local_cy, session.width, session.height)
            session._on_mouse_move(local_cx + 40, local_cy + 20, session.width, session.height)
            session._on_mouse_up(local_cx + 40, local_cy + 20, session.width, session.height)
            self.assertEqual(
                session.active["box"],
                [box[0] + 40, box[1] + 20, box[2] + 40, box[3] + 20],
            )

    def test_monitor_bounds_for_window_returns_valid_rect(self) -> None:
        l, t, r, b = monitor_bounds_for_window(0)
        self.assertGreater(r, l)
        self.assertGreater(b, t)


if __name__ == "__main__":
    unittest.main()
