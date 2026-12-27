"""Unit tests for HybriStick Linux v3.3.0 features & bugfixes."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
import unittest
from urllib.request import urlopen

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from hud_overlay import (
    FreeplayHudWindow,
    RadialProfileWheelWindow,
    _BTN_EAST,
    _BTN_NORTH,
    _BTN_SOUTH,
    _BTN_WEST,
)
from macros.config import ConfigManager
from macros.engine import MacroEngine
from v3_1_dialogs import HudButtonColorsDialog
from v3_1_services import send_desktop_notification
from v3_services import ObsOverlayServer


class _FakeVirtualInput:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def press(self, key: str) -> None:
        self.events.append(("press", key))

    def release(self, key: str) -> None:
        self.events.append(("release", key))

    def release_all(self) -> None:
        self.events.append(("release_all", ""))


class TestV33Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_xbox_press_ripple_maps_x_and_y_to_exact_buttons(self) -> None:
        hud = FreeplayHudWindow()
        hud.set_layout_key("xbox")
        # Xbox: BTN_NORTH (307) is X (Left: fcx - 22, fcy), BTN_WEST (308) is Y (Top: fcx, fcy - 22)
        x_pos = hud._button_ripple_pos(_BTN_NORTH)
        y_pos = hud._button_ripple_pos(_BTN_WEST)
        a_pos = hud._button_ripple_pos(_BTN_SOUTH)
        b_pos = hud._button_ripple_pos(_BTN_EAST)
        self.assertEqual(x_pos, (232.0, 101.0))
        self.assertEqual(y_pos, (254.0, 79.0))
        self.assertEqual(a_pos, (254.0, 123.0))
        self.assertEqual(b_pos, (276.0, 101.0))

        # PlayStation: BTN_NORTH (307) is Triangle (Top), BTN_WEST (308) is Square (Left)
        hud.set_layout_key("ps5")
        tri_pos = hud._button_ripple_pos(_BTN_NORTH)
        sqr_pos = hud._button_ripple_pos(_BTN_WEST)
        self.assertLess(tri_pos[1], sqr_pos[1])
        self.assertLess(sqr_pos[0], tri_pos[0])
        hud.close()

    def test_n1_n4_all_five_layouts_custom_button_colors_and_obs_html(self) -> None:
        hud = FreeplayHudWindow()
        hud.set_button_colors({"a": "#00E5FF", "x": "#FFD147", "rt": "#36E080"})
        self.assertEqual(hud.button_colors_hex().get("a"), "#00e5ff")
        hud.set_anim_ripples(True)
        for lay in ("xbox", "xbox360", "switch_pro", "ps5", "ps4"):
            hud.set_layout_key(lay)
            hud.set_controller_state(lx=0.3, ly=-0.4, rt=0.8, active_buttons=(_BTN_SOUTH, _BTN_NORTH))
            pix = hud.grab()
            self.assertFalse(pix.isNull())
        hud.close()

        dlg = HudButtonColorsDialog({"a": "#00E5FF"})
        self.assertEqual(dlg.result_colors().get("a"), "#00E5FF")
        dlg.close()

        srv = ObsOverlayServer(port=47898)
        url = srv.start()
        try:
            srv.update_state({"layout": "ps5", "style": "white", "button_colors": {"a": "#00E5FF"}})
            html = urlopen(url, timeout=2.0).read().decode("utf-8")
            self.assertIn("viewBox=\"0 0 340 262\"", html)
            self.assertIn("xbox360", html)
            self.assertIn("switch_pro", html)
            self.assertIn("button_colors", html)
        finally:
            srv.stop()

    def test_n5_idle_auto_hide_and_focus_suppression(self) -> None:
        hud = FreeplayHudWindow()
        hud.set_user_enabled(True)
        self.assertTrue(hud.isVisible())

        # Focus suppression hides HUD cleanly and restores on un-suppress
        hud.set_focus_suppressed(True)
        self.assertFalse(hud.isVisible())
        hud.set_focus_suppressed(False)
        self.assertTrue(hud.isVisible())

        # Idle auto-hide triggers when last activity is stale and wakes immediately on input
        hud.set_idle_hide_seconds(3)
        hud._last_activity_ts = time.monotonic() - 10.0
        hud._on_idle_tick()
        self.assertFalse(hud.isVisible())

        hud.set_controller_state(lx=0.45, ly=0.0)
        self.assertTrue(hud.isVisible())
        hud.set_user_enabled(False)
        hud.close()

    def test_p3_on_release_and_while_held_macro_trigger_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "macros.json"
            cfg = ConfigManager(config_path=cfg_path)
            cfg.update_settings({"listening": True, "sound_cues": False})
            m_rel = cfg.add_macro({
                "name": "Release Test",
                "enabled": True,
                "hotkey": ["gamepad_rb"],
                "type": "simple",
                "trigger_mode": "on_release",
                "profile": "global",
                "stage1": [
                    {"type": "press", "key": "space"},
                    {"type": "delay", "ms": 5},
                    {"type": "release", "key": "space"},
                ],
            })
            m_hold = cfg.add_macro({
                "name": "Hold Test",
                "enabled": True,
                "hotkey": ["gamepad_lb"],
                "type": "simple",
                "trigger_mode": "while_held",
                "profile": "global",
                "stage1": [
                    {"type": "press", "key": "e"},
                    {"type": "delay", "ms": 10},
                    {"type": "release", "key": "e"},
                    {"type": "delay", "ms": 10},
                ],
            })
            self.assertEqual(m_rel["trigger_mode"], "on_release")
            self.assertEqual(m_hold["trigger_mode"], "while_held")

            vout = _FakeVirtualInput()
            eng = MacroEngine(cfg, vout)

            # On Release: press arms without firing, release fires immediately
            eng.handle_key_event("gamepad_rb", True)
            time.sleep(0.03)
            self.assertEqual(vout.events, [])
            eng.handle_key_event("gamepad_rb", False)
            time.sleep(0.06)
            self.assertIn(("press", "space"), vout.events)
            self.assertIn(("release", "space"), vout.events)

            # While Held: repeats multiple times while held, stops on release
            vout.events.clear()
            eng.handle_key_event("gamepad_lb", True)
            time.sleep(0.08)
            eng.handle_key_event("gamepad_lb", False)
            time.sleep(0.05)
            presses = sum(1 for t, k in vout.events if t == "press" and k == "e")
            self.assertGreaterEqual(presses, 2)
            eng.stop_all_macros()

    def test_q5_radial_profile_wheel_wedge_selection(self) -> None:
        wheel = RadialProfileWheelWindow()
        names = ["Top", "Right", "Bottom", "Left"]
        wheel.open_wheel(names, "Top")
        # Center deadzone keeps no selection
        self.assertEqual(wheel.update_stick(0.05, 0.05), -1)
        self.assertIsNone(wheel.selected_profile_name())
        # Cardinal directions map to exact wedges clockwise from top
        self.assertEqual(wheel.update_stick(0.0, 0.9), 0)
        self.assertEqual(wheel.selected_profile_name(), "Top")
        self.assertEqual(wheel.update_stick(0.9, 0.0), 1)
        self.assertEqual(wheel.selected_profile_name(), "Right")
        self.assertEqual(wheel.update_stick(0.0, -0.9), 2)
        self.assertEqual(wheel.selected_profile_name(), "Bottom")
        self.assertEqual(wheel.update_stick(-0.9, 0.0), 3)
        self.assertEqual(wheel.selected_profile_name(), "Left")
        pix = wheel.grab()
        self.assertFalse(pix.isNull())
        wheel.close()

    def test_q4_desktop_notification_helper_is_safe(self) -> None:
        # Rate-limited or missing notify-send must never raise
        res = send_desktop_notification("HybriStick Test", "Hello", min_interval_s=9999.0)
        self.assertIsInstance(res, bool)


if __name__ == "__main__":
    unittest.main()
