"""Headless PyQt6 GUI verification and screenshot generator for visual inspection."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from gui import MainWindow, format_proton_launch_env, load_stylesheet
from input_worker import GamepadInfo, InputWorker
from profiles import ProfileManager


class TestGuiHeadless(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        css = load_stylesheet()
        if css:
            cls.app.setStyleSheet(css)

    def _pump(self, count: int = 8) -> None:
        for _ in range(count):
            self.app.processEvents()

    def test_tabs_controls_and_screenshots(self) -> None:
        self.assertEqual(
            format_proton_launch_env(0x045E, 0x028E),
            "SDL_GAMECONTROLLER_IGNORE_DEVICES=0x045e/0x028e SDL_JOYSTICK_HIDAPI=0",
        )
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as shot_tmp:
            screenshot_dir = Path(shot_tmp)
            from macros.config import ConfigManager as MacroConfigManager
            from macros.engine import MacroEngine
            from macros.uinput_out import MockVirtualInput

            mgr = ProfileManager(config_dir=Path(tmp))
            macro_cfg = MacroConfigManager(config_path=Path(tmp) / "macros.json")
            macro_engine = MacroEngine(config=macro_cfg, virtual_input=MockVirtualInput())
            worker = InputWorker(active=True, exclusive_grab=True)
            with patch("gui.list_gamepads", return_value=[]):
                win = MainWindow(
                    worker=worker,
                    profile_manager=mgr,
                    macro_config=macro_cfg,
                    macro_engine=macro_engine,
                    enable_tray=False,
                )
            win.show()
            self._pump(12)

            # Simulate a 45° diagonal stick push so both dots, trail, and boost zone shine clearly.
            win._on_simulated_raw(0.45, 0.45, True)
            win._on_ui_tick()
            win._on_simulated_raw(0.60, 0.60, True)
            win._on_ui_tick()
            win._on_simulated_raw(0.707, 0.707, True)
            win._on_ui_tick()
            self._pump(6)

            # Tab 1: Deadzone & Shape (no controller detected)
            win.tab_bar.set_current_key("deadzone", emit=True)
            self._pump(6)
            self.assertEqual(win.tab_stack.currentIndex(), 0)
            self.assertFalse(win.copy_proton_btn.isEnabled())
            win.grab().save(str(screenshot_dir / "tab_deadzone.png"))

            # Inject mock Xbox 360 physical pad, click Copy Proton Launch Env, and screenshot
            mock_pad = GamepadInfo(
                path="/dev/input/event5",
                name="Xbox 360 Controller",
                phys="usb-0",
                vendor=0x045E,
                product=0x028E,
            )
            win._set_detected_devices([mock_pad])
            self._pump(4)
            self.assertEqual(win.vid_pid_pill.text(), "0x045e/0x028e")
            self.assertTrue(win.copy_proton_btn.isEnabled())
            win.copy_proton_btn.click()
            self._pump(6)
            self.assertEqual(
                QApplication.clipboard().text(),
                "SDL_GAMECONTROLLER_IGNORE_DEVICES=0x045e/0x028e SDL_JOYSTICK_HIDAPI=0",
            )
            self.assertTrue(win.proton_copy_feedback.isVisible())
            self.assertEqual(
                win.proton_copy_feedback.text(),
                "Copied! Paste into Heroic / Steam Launch Options",
            )
            win.grab().save(str(screenshot_dir / "tab_deadzone_proton_fix.png"))

            # Tab 2: Response Curve (load Freestyle to showcase custom Bezier spline)
            win.load_profile_by_name("Freestyle Aggressive")
            win.tab_bar.set_current_key("curve", emit=True)
            win._on_ui_tick()
            self._pump(6)
            self.assertEqual(win.tab_stack.currentIndex(), 1)
            win.grab().save(str(screenshot_dir / "tab_curve.png"))

            # Tab 3: Smoothing & Axes (default Cardinal Axis Snap OFF)
            win.tab_bar.set_current_key("smoothing", emit=True)
            self._pump(6)
            self.assertEqual(win.tab_stack.currentIndex(), 2)
            self.assertFalse(win.cardinal_snap_toggle.isChecked())
            self.assertFalse(win.cardinal_thresh_slider.isEnabled())
            self.assertEqual(win.cardinal_snap_pill.text(), "OFF")
            win.grab().save(str(screenshot_dir / "tab_smoothing.png"))

            # Enable Cardinal Axis Snap, adjust sliders, test horizontal rim stall snap
            win.cardinal_snap_toggle.setChecked(True)
            win.cardinal_thresh_slider.set_value(0.82, emit=True)
            win.cardinal_h_slider.set_value(7.5, emit=True)
            win.cardinal_v_slider.set_value(4.5, emit=True)
            self.assertTrue(win.cardinal_thresh_slider.isEnabled())
            self.assertEqual(win.cardinal_snap_pill.text(), "ACTIVE")
            win._on_simulated_raw(0.95, 0.05, True)
            win._on_ui_tick()
            self._pump(6)
            self.assertIn(", +0.00", win.badge_out._value.text())
            win.grab().save(str(screenshot_dir / "tab_smoothing_cardinal.png"))

            # Tab 4: Macros (all 24 Rocket League macros loaded)
            win.tab_bar.set_current_key("macros", emit=True)
            self._pump(6)
            self.assertEqual(win.tab_stack.currentIndex(), 3)
            self.assertIsNotNone(win.macro_tab)
            self.assertEqual(len(win.macro_tab._bind_buttons), 24)
            # Instant search & filter toggles card visibility without recreating widgets
            win.macro_tab.search_edit.setText("musty")
            self._pump(2)
            visible_cards = [e for e in win.macro_tab._macro_cards if e["card"].isVisible()]
            self.assertEqual(len(visible_cards), 1)
            win.macro_tab.search_edit.setText("")
            self._pump(2)
            # Record hotkey saves cleanly as a list of tokens
            win.macro_tab.record_key_edit.setText("ctrl, shift, f9")
            win.macro_tab._on_record_hotkey_edited()
            self.assertEqual(macro_cfg.get_settings()["record_hotkey"], ["ctrl", "shift", "f9"])
            win.grab().save(str(screenshot_dir / "tab_macros.png"))

            # Right stick banner stays hidden on Macros tab even when Right Stick is selected
            win.stick_selector.set_current_key("right", emit=True)
            self._pump(4)
            self.assertFalse(win.right_stick_banner.isVisible())
            win.stick_selector.set_current_key("left", emit=True)
            self._pump(4)

            # Tab 5: Profiles
            win.tab_bar.set_current_key("profiles", emit=True)
            self._pump(6)
            self.assertEqual(win.tab_stack.currentIndex(), 4)
            win.grab().save(str(screenshot_dir / "tab_profiles.png"))

            # Exercise Right Stick toggle & verify cards disable/enable cleanly
            win.tab_bar.set_current_key("deadzone", emit=True)
            win.stick_selector.set_current_key("right", emit=True)
            self._pump(4)
            self.assertFalse(win._inner_card.isEnabled())
            self.assertTrue(win.right_stick_banner.isVisible())
            win.right_enable_toggle.setChecked(True)
            self._pump(4)
            self.assertTrue(win._inner_card.isEnabled())

            # Exercise curve drag signal
            win._on_curve_points_dragged(((0.25, 0.18), (0.50, 0.50), (0.75, 0.86)))
            self.assertEqual(win._right_cfg.curve_mode, "custom")

            # Exercise Ghost overlay, Mini Mode toggle, and Toast banner
            win.ghost_btn.setChecked(True)
            self.assertTrue(win.reset_peak_btn.isVisible())
            win.mini_btn.setChecked(True)
            self._pump(4)
            self.assertFalse(win._right_panel.isVisible())
            win.mini_btn.setChecked(False)
            self._pump(4)
            self.assertTrue(win._right_panel.isVisible())
            win.show_toast("Test toast", "ok")
            self.assertTrue(win.toast_banner.isVisible())

            # Exercise v1.2.0 Live Trigger/Button Monitor, Active Macro pill, Undo/Redo, Revert
            win.input_monitor.set_state(128, 255, 64, 255, (304, 311), hat_x=1, hat_y=0, rt_hair=(True, 0.05))
            win.trig_bar.set_state("RT", 64, 255, 0.02, 0.0, True, 0.05)
            win._on_active_macros_changed(["Speed Flip Right"])
            self.assertEqual(win.visualizer._active_macro_name, "Speed Flip Right")
            win._on_active_macros_changed([])
            self.assertEqual(win.visualizer._active_macro_name, "")

            win.stick_selector.set_current_key("left", emit=True)
            win.load_profile_by_name("Raw Default")
            orig_dz = win._left_cfg.inner_deadzone
            win.inner_dz_slider.set_value(0.18, emit=True)
            win._commit_undo_snapshot()
            self.assertAlmostEqual(win._left_cfg.inner_deadzone, 0.18, places=2)
            self.assertTrue(win.btn_prof_revert.isEnabled())
            self.assertTrue(win.undo())
            self.assertAlmostEqual(win._left_cfg.inner_deadzone, orig_dz, places=2)
            self.assertTrue(win.redo())
            self.assertAlmostEqual(win._left_cfg.inner_deadzone, 0.18, places=2)
            win._revert_current_profile()
            self.assertAlmostEqual(win._left_cfg.inner_deadzone, orig_dz, places=2)
            self.assertFalse(win.btn_prof_revert.isEnabled())

            # Exercise v1.3.0 Circularity Diagnostics, Profile Cycle, Speedflip Check, and Per-Version Changelog
            win.diag_btn.setChecked(True)
            self.assertTrue(win.diag_bar.isVisible())
            win.visualizer.set_state(1.0, 0.0, 1.0, 0.0)
            win.visualizer.set_state(0.0, 0.90, 0.0, 0.90)
            err_pct, cov = win.visualizer.get_circularity_stats()
            self.assertEqual(cov, 2)
            self.assertAlmostEqual(err_pct, 5.0, places=1)
            win._on_reset_diag()
            self.assertEqual(win.visualizer.get_circularity_stats(), (0.0, 0))
            win.diag_btn.setChecked(False)

            prev_prof = win._current_profile_name
            nxt_prof = win.cycle_next_profile()
            self.assertNotEqual(nxt_prof, prev_prof)

            from dialogs import ReleaseUpdatesDialog, SpeedflipReadinessDialog

            sf_dlg = SpeedflipReadinessDialog(
                get_checks=win._get_speedflip_checks,
                on_fix_all=win._apply_speedflip_fix_all,
                parent=win,
            )
            sf_dlg._handle_fix_all()
            checks_after = sf_dlg.refresh_checks()
            self.assertTrue(all(ok for _, _, ok in checks_after))
            sf_dlg.close()

            mock_releases = [
                {"tag_name": "v1.3.0", "name": "v1.3.0", "body": "Only v1.3.0 changes", "published_at": "2026-12-25T12:00:00Z"},
                {"tag_name": "v1.2.0", "name": "v1.2.0", "body": "Only v1.2.0 changes", "published_at": "2026-12-25T11:00:00Z"},
            ]
            upd_dlg = ReleaseUpdatesDialog("1.3.0", initial_releases=mock_releases, parent=win)
            self.assertIn("Only v1.3.0 changes", upd_dlg.notes_view.toPlainText())
            self.assertNotIn("Only v1.2.0 changes", upd_dlg.notes_view.toPlainText())
            upd_dlg.version_combo.setCurrentIndex(1)
            self.assertIn("Only v1.2.0 changes", upd_dlg.notes_view.toPlainText())
            self.assertNotIn("Only v1.3.0 changes", upd_dlg.notes_view.toPlainText())
            upd_dlg.close()

            # Exercise v1.4.0 HealthDoctorDialog, ShortcutsDialog, Invert/Swap/Copy L->R, Bulk Library, & Angle readout
            from dialogs import HealthDoctorDialog, ShortcutsDialog

            hd = HealthDoctorDialog(
                get_checks=win._get_speedflip_checks,
                on_fix_all=win._apply_speedflip_fix_all,
                get_system_checks=win._get_system_health_checks,
                parent=win,
            )
            self.assertEqual(len(win._get_system_health_checks()), 4)
            hd.close()

            sc_dlg = ShortcutsDialog(win)
            sc_dlg.close()

            win.diag_btn.setChecked(True)
            win._on_simulated_raw(0.7, 0.7, True)
            win._on_ui_tick()
            self.assertIn("45.0°", win.diag_ang_lbl.text())
            win.diag_btn.setChecked(False)

            win.invert_x_toggle.setChecked(True)
            win.swap_sticks_toggle.setChecked(True)
            self.assertTrue(win._left_cfg.invert_x)
            self.assertTrue(win._swap_sticks)
            win._on_copy_left_to_right()
            self.assertTrue(win._right_cfg.invert_x)
            self.assertTrue(win._right_enabled)

            win.macro_tab.bulk_disable_all()
            self.assertFalse(any(m.get("enabled") for m in macro_cfg.get_macros()))
            # Regression test: disabled macro cards must stay interactive so users can toggle them ON
            hf_toggle = win.macro_tab._enable_toggles["half_flip"]
            self.assertTrue(hf_toggle.isEnabled())
            hf_toggle.click()
            self._pump(4)
            self.assertTrue(macro_cfg.get_macro("half_flip")["enabled"])
            win.macro_tab.bulk_enable_bound()
            self.assertTrue(any(m.get("enabled") for m in macro_cfg.get_macros()))

            # Exercise v1.5.0 Battery pill & VID:PID device matching across changed event path
            win._update_battery_pill((84, "Discharging"))
            self.assertTrue(win.battery_pill.isVisible())
            self.assertEqual(win.battery_pill.text(), "BAT 84%")
            win._update_battery_pill((12, "Discharging"))
            self.assertEqual(win.battery_pill.text(), "BAT 12%")
            win._update_battery_pill((100, "Charging"))
            self.assertEqual(win.battery_pill.text(), "CHG 100%")

            win._settings["last_device_path"] = "/dev/input/event5"
            win._settings["last_device_vid_pid"] = "045e:028e"
            other_pad = GamepadInfo(path="/dev/input/event2", name="Other Pad", phys="usb-1", vendor=0x1234, product=0x5678)
            replugged_pad = GamepadInfo(path="/dev/input/event9", name="Xbox 360 Controller", phys="usb-0", vendor=0x045E, product=0x028E)
            win._set_detected_devices([other_pad, replugged_pad], select_saved=True, _from_scan=True)
            self.assertEqual(win.device_combo.currentData(), "/dev/input/event9")

            # Exercise v2.0.0: Responsive header zero-overflow at 1020x680 with battery_pill visible
            win.resize(1020, 680)
            self._pump(6)
            hdr_widget = win.centralWidget().layout().itemAt(0).widget()
            self.assertLessEqual(hdr_widget.minimumSizeHint().width(), hdr_widget.width())

            # Accent themes cycle cleanly
            for theme_key in ("cyan", "emerald", "violet", "amber", "crimson"):
                win.apply_accent_theme(theme_key, persist=False)
            self.assertEqual(win._accent_theme, "crimson")

            # A/B Profile Quick-Compare preserves Slot A unsaved edits
            win.load_profile_by_name("Comp Hybrid (Circle + Square)")
            win.inner_dz_slider.set_value(0.14, emit=True)
            win.outer_dz_slider.set_value(0.12, emit=True)
            self.assertAlmostEqual(win._left_cfg.outer_deadzone, 0.12, places=2)
            win.ab_target_combo.setCurrentIndex(win.ab_target_combo.findData("Raw Default"))
            win.ab_toggle_btn.setChecked(True)
            self.assertAlmostEqual(win._left_cfg.inner_deadzone, 0.05, places=2)
            self.assertAlmostEqual(win._left_cfg.outer_deadzone, 0.00, places=2)
            win.ab_toggle_btn.setChecked(False)
            self.assertAlmostEqual(win._left_cfg.inner_deadzone, 0.14, places=2)
            self.assertAlmostEqual(win._left_cfg.outer_deadzone, 0.12, places=2)
            win._revert_current_profile()

            # Per-Controller Auto-Profile Memory (VID:PID -> Profile)
            win.load_profile_by_name("Freestyle Aggressive")
            self.assertEqual(win._device_profiles.get("045e:028e"), "Freestyle Aggressive")
            win.device_combo.setCurrentIndex(0)  # switch to other_pad
            win.load_profile_by_name("Raw Default")
            self.assertEqual(win._device_profiles.get("1234:5678"), "Raw Default")
            win.device_combo.setCurrentIndex(1)  # switch back to Xbox -> auto-restores Freestyle Aggressive
            self.assertEqual(win._current_profile_name, "Freestyle Aggressive")

            # Sparkline, Freeplay HUD, Command Palette, Macro Pinning & Unclosed-Key Validator
            win.sparkline.push_sample(500.0, 4.2)
            win.sparkline.push_sample(502.0, 3.8)
            win.hud_btn.setChecked(True)
            self.assertIsNotNone(win._hud)
            self.assertTrue(win._hud.isVisible())
            win._hud.set_state(0.5, 0.5, 0.7, 0.7, "Freestyle", "Speed Flip Right")
            win.toggle_hud_click_through()
            self.assertTrue(win._hud.is_click_through())
            self.assertTrue(win.hud_lock_toggle.isChecked())
            if hasattr(win, "_tray_hud_lock_action"):
                self.assertEqual(win._tray_hud_lock_action.text(), "Unlock HUD Click-Through")
            win.hud_lock_toggle.setChecked(False)
            self.assertFalse(win._hud.is_click_through())
            if hasattr(win, "_tray_hud_lock_action"):
                self.assertEqual(win._tray_hud_lock_action.text(), "Lock HUD Click-Through")
            win.hud_opacity_slider.set_value(0.65, emit=True)
            self.assertAlmostEqual(win._hud.opacity(), 0.65, places=2)
            win.heatmap_btn.setChecked(True)
            win.visualizer.set_state(0.5, 0.5, 0.5, 0.5)
            self.assertGreaterEqual(win.visualizer.get_heatmap_samples(), 1)
            win._on_reset_diag()
            self.assertEqual(win.visualizer.get_heatmap_samples(), 0)
            win.heatmap_btn.setChecked(False)
            win.hud_btn.setChecked(False)

            from hud_overlay import ensure_kde_hud_always_on_top_rule, HUD_WINDOW_TITLE
            kwin_rc = Path(tmp) / "kwinrulesrc"
            kwin_rc.write_text("[General]\ncount=1\nrules=existing-rule\n\n[existing-rule]\nDescription=KeepMe\n", encoding="utf-8")
            ensure_kde_hud_always_on_top_rule(config_path=kwin_rc)
            rc_text = kwin_rc.read_text(encoding="utf-8")
            self.assertIn("existing-rule", rc_text)
            self.assertIn("count=2", rc_text)
            self.assertIn(f"title={HUD_WINDOW_TITLE}", rc_text)
            self.assertIn("above=true", rc_text)
            self.assertIn("aboverule=2", rc_text)

            from dialogs import CommandPaletteDialog
            from macro_tab import validate_step_balance

            cp = CommandPaletteDialog(win.build_command_palette_items(), parent=win)
            cp.search_edit.setText("health doctor")
            self.assertGreaterEqual(cp.list_widget.count(), 1)
            cp.close()

            self.assertTrue(len(validate_step_balance([{"type": "press", "key": "jump"}])) == 1)
            self.assertEqual(validate_step_balance([{"type": "press", "key": "jump"}, {"type": "release", "key": "jump"}]), [])

            win.macro_tab._on_toggle_pin("speed_flip_right_simple", True)
            self.assertEqual(win.macro_tab._macro_cards[0]["id"], "speed_flip_right_simple")
            win.macro_tab._append_activity_item({"timestamp": "12:00:00", "kind": "macro", "message": "Ran Speed Flip Right", "detail": "simple"})
            self.assertIn("Session: 1 runs", win.macro_tab.session_stats_lbl.text())

            macro_engine.stop_all_macros()
            win.quit_application()
            worker.close_fds()

            # Verify window geometry and last tab persisted to settings.json
            saved_settings = win._profiles.load_settings()
            self.assertGreater(saved_settings.get("window_width", 0), 0)
            self.assertIn(saved_settings.get("last_tab"), ("deadzone", "curve", "smoothing", "macros", "profiles"))

            for fname in (
                "tab_deadzone.png",
                "tab_deadzone_proton_fix.png",
                "tab_curve.png",
                "tab_smoothing.png",
                "tab_smoothing_cardinal.png",
                "tab_macros.png",
                "tab_profiles.png",
            ):
                p = screenshot_dir / fname
                self.assertTrue(p.exists(), f"Missing screenshot {p}")
                self.assertGreater(p.stat().st_size, 15_000, f"Screenshot unexpectedly small: {p}")


if __name__ == "__main__":
    unittest.main()
