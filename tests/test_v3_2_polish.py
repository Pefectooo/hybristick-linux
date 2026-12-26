"""Unit tests for HybriStick Linux v3.2.0 polish, theme fixes, and stability hardening."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from gui import load_stylesheet
from hud_overlay import FreeplayHudWindow
from math_engine import StickConfig
from v3_1_dialogs import CadenceTrainerDialog, SpeedflipAnalyzerDialog
from v3_1_services import clamp_rect_to_screens, get_app_logger, read_diagnostic_log
from v3_dialogs import CalibrationWizardDialog, FlipCancelTrainerDialog, InputReplayDialog
from v3_services import ObsOverlayServer
from widgets import ResponseCurveWidget


class TestV32Polish(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def test_oled_and_slate_surface_themes_replace_real_qss_backgrounds(self) -> None:
        oled = load_stylesheet("cyan", "oled")
        self.assertIn("background-color: #000000;", oled)
        self.assertNotIn("#0B0C10", oled)
        self.assertIn("QTableWidget", oled)
        self.assertIn("QProgressBar", oled)

        slate = load_stylesheet("crimson", "slate")
        self.assertIn("background-color: #121722;", slate)
        self.assertNotIn("#0B0C10", slate)

    def test_response_curve_widget_renders_dual_xy_curves(self) -> None:
        w = ResponseCurveWidget()
        w.resize(360, 260)
        w.set_config(
            StickConfig(
                use_separate_xy_curves=True,
                curve_exponent_x=0.75,
                curve_exponent_y=1.65,
            )
        )
        pix = w.grab()
        self.assertGreater(pix.width(), 200)

    def test_live_dialogs_stop_timers_on_reject_and_close(self) -> None:
        dlgs = [
            CalibrationWizardDialog(lambda: (0.0, 0.0), lambda _r: None),
            FlipCancelTrainerDialog(lambda: (0.0, 0.0)),
            InputReplayDialog(lambda: (0.0, 0.0, 0.0, 0.0), lambda *_a: None),
            SpeedflipAnalyzerDialog(lambda: (0.0, 0.0, ())),
            CadenceTrainerDialog(lambda: ()),
        ]
        for dlg in dlgs:
            dlg.reject()
            self.assertFalse(dlg._timer.isActive(), f"{dlg.__class__.__name__} left QTimer running!")

    def test_obs_server_rapid_restart_reuses_port(self) -> None:
        srv = ObsOverlayServer(port=47921)
        srv.start()
        srv.stop()
        srv.start()
        self.assertTrue(srv.is_running())
        srv.stop()

    def test_hud_hides_anim_timer_and_clamp_rect_to_screens(self) -> None:
        hud = FreeplayHudWindow()
        hud.set_anim_ripples(True)
        hud.hide()
        self.assertFalse(hud._anim_timer.isActive())

        screens = [(0, 0, 1920, 1080)]
        # Off-screen right monitor disconnected -> clamped safely onto primary screen
        cx, cy = clamp_rect_to_screens(3200, 200, 1100, 720, screens)
        self.assertGreaterEqual(cx, 0)
        self.assertLessEqual(cx, 1920 - 1100)
        self.assertEqual(cy, 200)

    def test_rotating_diagnostic_logger_writes_and_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lp = Path(tmp) / "test.log"
            log = get_app_logger(log_path=lp)
            log.info("HybriStick v3.2.0 test entry")
            for h in log.handlers:
                h.flush()
            text = read_diagnostic_log(log_path=lp)
            self.assertIn("HybriStick v3.2.0 test entry", text)


if __name__ == "__main__":
    unittest.main()
