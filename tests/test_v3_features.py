"""Comprehensive unit tests for HybriStick Linux v3.0.0 milestone features (Pillars A–F)."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.request import urlopen

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from hud_overlay import FreeplayHudWindow
from input_worker import VIRTUAL_IDENTITIES
from math_engine import (
    ButtonChordConfig,
    ModeShiftConfig,
    PipelineConfig,
    StickConfig,
    StickProcessor,
    build_curve_lut,
)
from profiles import Profile, ProfileManager
from v3_dialogs import (
    CalibrationWizardDialog,
    CustomHudSkinDialog,
    FlipCancelTrainerDialog,
    HealthReportDialog,
    InputReplayDialog,
    ProfileDiffDialog,
)
from v3_services import (
    NATIVE_GAMEPAD_MACROS,
    ObsOverlayServer,
    RemoteControlServer,
    send_ctl_command,
    sync_controller_lightbar,
)


class TestV3Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def test_pillar_a_rotation_asymmetric_drift_guard_and_mode_shift(self) -> None:
        # A3: Angular rotation offset (+15 deg rotates (0, 1) -> (-sin15, cos15))
        rcfg = StickConfig(inner_deadzone=0.0, rotation_deg=15.0)
        proc = StickProcessor()
        ox, oy = proc.process(0.0, 1.0, rcfg, build_curve_lut(rcfg), 0.002)
        self.assertAlmostEqual(ox, -math.sin(math.radians(15.0)), places=4)
        self.assertAlmostEqual(oy, math.cos(math.radians(15.0)), places=4)

        # A4: Per-direction reach & asymmetric sensitivity
        acfg = StickConfig(inner_deadzone=0.0, outer_reach_x=1.0, reach_neg_x=0.80, sens_pos_y=1.20, sens_neg_y=0.80)
        aproc = StickProcessor()
        alut = build_curve_lut(acfg)
        self.assertAlmostEqual(aproc.process(-0.80, 0.0, acfg, alut, 0.002)[0], -1.0, places=4)
        self.assertAlmostEqual(aproc.process(0.0, 0.50, acfg, alut, 0.002)[1], 0.60, places=4)
        self.assertAlmostEqual(aproc.process(0.0, -0.50, acfg, alut, 0.002)[1], -0.40, places=4)

        # A5: Live Drift Guard converges on resting drift after >1.5s
        dcfg = StickConfig(inner_deadzone=0.0, live_drift_guard=True)
        dproc = StickProcessor()
        dlut = build_curve_lut(dcfg)
        for _ in range(120):
            ox, oy = dproc.process(0.05, -0.04, dcfg, dlut, 0.025)
        self.assertLess(abs(ox), 0.01)
        self.assertLess(abs(oy), 0.01)

        # A1 + B1: ModeShift & ButtonChord serialization in PipelineConfig
        ms = ModeShiftConfig(enabled=True, trigger_code=310, left_stick=StickConfig(curve_exponent=1.5))
        ch = ButtonChordConfig(btn_a=310, btn_b=314, action_type="hud", action_value="")
        pipe = PipelineConfig.build(StickConfig(), mode_shift=ms, button_chords=(ch,))
        self.assertTrue(pipe.mode_shift.enabled)
        self.assertGreater(len(pipe.shift_left_lut), 100)
        self.assertEqual(len(pipe.button_chords), 1)
        self.assertIn("ds4", VIRTUAL_IDENTITIES)

    def test_pillar_c_hud_v3_led_sync_and_obs_server(self) -> None:
        # C2, C3, C4: HUD trails, IPS counter, and custom skin
        hud = FreeplayHudWindow()
        hud.set_show_trails(True)
        hud.set_show_ips(True)
        hud.set_custom_skins({"custom:Neon": {"body_top": "#FF00AA", "body_mid": "#5500FF", "body_bot": "#00EEFF"}})
        hud.set_style_key("custom:Neon")
        hud.set_controller_state(lx=0.4, ly=0.5, active_buttons=(304,))
        pix = hud.grab()
        self.assertGreater(pix.width(), 100)
        self.assertEqual(hud._total_presses, 1)

        # C5: LED lightbar sync on mock /sys/class/leds
        with tempfile.TemporaryDirectory() as tmp:
            leds = Path(tmp)
            mc = leds / "playstation::rgb:indicator"
            mc.mkdir()
            (mc / "multi_intensity").write_text("0 0 0\n", encoding="utf-8")
            (mc / "brightness").write_text("0\n", encoding="utf-8")
            updated = sync_controller_lightbar("#00D4FF", leds_root=leds)
            self.assertEqual(updated, 1)
            self.assertEqual((mc / "multi_intensity").read_text(encoding="utf-8").strip(), "0 212 255")

        # C6: OBS Overlay local HTTP server
        srv = ObsOverlayServer(port=0)
        # Bind an ephemeral port by checking start/stop with an available high port
        srv = ObsOverlayServer(port=47913)
        try:
            url = srv.start()
            srv.update_state({"lx": 0.5, "ly": -0.25, "buttons": [304]})
            with urlopen(url + "state.json", timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertAlmostEqual(data["lx"], 0.5, places=3)
            self.assertEqual(data["buttons"], [304])
        finally:
            srv.stop()

    def test_pillar_d_e_f_dialogs_native_macros_and_ctl_socket(self) -> None:
        # E1: Native virtual gamepad macro steps
        self.assertIn("native_speedflip_right", NATIVE_GAMEPAD_MACROS)
        steps = NATIVE_GAMEPAD_MACROS["native_speedflip_right"][1]()
        self.assertTrue(any(s.get("type") == "stick" for s in steps))
        self.assertTrue(any(s.get("type") == "btn_press" for s in steps))

        # F2: RemoteControlServer + send_ctl_command over temp Unix socket
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "ctl.sock"
            rc = RemoteControlServer(lambda req: {"ok": True, "echo": req.get("cmd")}, socket_path=sock_path)
            rc.start()
            try:
                resp = send_ctl_command({"cmd": "status"}, socket_path=sock_path)
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["echo"], "status")
            finally:
                rc.stop()

            # A6, C4, D2, D4, D5, F4 dialogs instantiate cleanly
            mgr = ProfileManager(config_dir=Path(tmp) / "cfg")
            profs = mgr.list_profiles()
            d_cal = CalibrationWizardDialog(lambda: (0.01, -0.02), lambda _r: None)
            d_cal.close()
            d_skin = CustomHudSkinDialog()
            d_skin.close()
            d_fc = FlipCancelTrainerDialog(lambda: (0.0, 0.0))
            d_fc.close()
            d_rep = InputReplayDialog(lambda: (0.0, 0.0, 0.0, 0.0), lambda *_a: None)
            d_rep.close()
            d_hr = HealthReportDialog({"device": "Test Pad", "profile": "Main"})
            self.assertIn("Test Pad", d_hr.build_markdown())
            d_hr.close()
            d_diff = ProfileDiffDialog(profs)
            self.assertGreaterEqual(d_diff.table.rowCount(), 10)
            d_diff.close()


if __name__ == "__main__":
    unittest.main()
