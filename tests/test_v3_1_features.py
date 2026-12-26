"""Unit tests for HybriStick Linux v3.1.0 features (G0, G2, H5, I1, I4, I5, I6, J1, J4, J5, L1–L5)."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from gui import load_stylesheet
from hud_overlay import FreeplayHudWindow, HUD_LAYOUTS, StatusPillHudWindow
from math_engine import StickConfig, StickProcessor, build_curve_lut
from profiles import Profile, encode_profile_share_code
from v3_1_dialogs import (
    CadenceTrainerDialog,
    LaunchOptionsHelperDialog,
    PresetBrowserDialog,
    SessionHistoryDialog,
    SpeedflipAnalyzerDialog,
)
from v3_1_services import (
    SessionHistoryStore,
    build_pro_preset_catalog,
    import_profile_from_gist,
    inspect_usb_polling_status,
)


class TestV31Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def test_g2_separate_xy_curves_and_l3_surface_themes(self) -> None:
        cfg = StickConfig(
            inner_deadzone=0.0,
            use_separate_xy_curves=True,
            curve_exponent_x=0.50,
            curve_exponent_y=2.00,
        )
        proc = StickProcessor()
        ox, oy = proc.process(0.50, 0.50, cfg, build_curve_lut(cfg), 0.002)
        self.assertAlmostEqual(ox, 0.50 ** 0.50, places=4)
        self.assertAlmostEqual(oy, 0.50 ** 2.00, places=4)

        oled_css = load_stylesheet("cyan", "oled")
        self.assertIn("#000000", oled_css)
        slate_css = load_stylesheet("crimson", "slate")
        self.assertIn("#121722", slate_css)

    def test_g0_i1_i4_i5_l2_hud_layouts_ripples_and_status_pill(self) -> None:
        layout_keys = {k for k, _ in HUD_LAYOUTS}
        self.assertIn("xbox360", layout_keys)
        self.assertIn("switch_pro", layout_keys)

        hud = FreeplayHudWindow()
        hud.set_anim_ripples(True)
        for lk in ("xbox", "xbox360", "switch_pro", "ps5"):
            hud.set_layout_key(lk)
            hud.set_controller_state(lx=0.3, ly=-0.2, lt=1.0, rt=1.0, active_buttons=(304,))
            pix = hud.grab()
            self.assertGreater(pix.width(), 100)

        pill = StatusPillHudWindow()
        pill.set_status("RLCS Square Comp", True, 500.0, "#00D4FF")
        self.assertGreater(pill.grab().width(), 150)
        pill.close()

    def test_h5_j1_j4_j5_l1_l4_l5_services_and_dialogs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # H5 polling inspector
            jp = Path(tmp) / "jspoll"
            jp.write_text("1\n", encoding="utf-8")
            pinfo = inspect_usb_polling_status(990.0, jspoll_path=jp)
            self.assertEqual(pinfo["jspoll"], 1)
            self.assertIn("1000 Hz", pinfo["tier"])

            # J5 session history store
            store = SessionHistoryStore(Path(tmp) / "history.json")
            store.append_session({"profile": "Comp", "avg_hz": 500.0, "circ_err": 2.4, "heat_samples": 120})
            rows = store.load()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["profile"], "Comp")

            # L1 presets + L4 share/gist import fallback
            presets = build_pro_preset_catalog()
            self.assertGreaterEqual(len(presets), 6)
            code = encode_profile_share_code(presets[0])
            imp = import_profile_from_gist(code)
            self.assertEqual(imp.name, presets[0].name)

            # Dialogs instantiate cleanly headlessly
            d1 = SpeedflipAnalyzerDialog(lambda: (0.0, 0.0, ()))
            d1.close()
            d2 = CadenceTrainerDialog(lambda: ())
            d2.close()
            d3 = SessionHistoryDialog(rows, 500.0)
            self.assertEqual(d3.table.rowCount(), 1)
            d3.close()
            d4 = PresetBrowserDialog(lambda _p: None)
            self.assertGreaterEqual(d4.list_w.count(), 6)
            d4.close()
            d5 = LaunchOptionsHelperDialog("0x045e/0x028e", "RLCS Square Comp")
            self.assertIn("SDL_GAMECONTROLLER_IGNORE_DEVICES=0x045e/0x028e", d5.cmd_edit.toPlainText())
            self.assertIn("hybristick-ctl profile", d5.cmd_edit.toPlainText())
            d5.close()


if __name__ == "__main__":
    unittest.main()
