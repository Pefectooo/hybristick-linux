"""Unit tests for HybriStick Linux v3.3.2 enhancements:
1. Anti-Snapback Filter (Spring-Rebound Guard) in StickProcessor & StickConfig
2. Full 1-Click Config Backup & Restore (manifest + safety snapshot + session history)
3. CollapsibleSection widget in Profiles -> Application Settings
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel

from math_engine import StickConfig, StickProcessor, build_curve_lut
from profiles import ProfileManager
from widgets import CollapsibleSection


class TestV332Enhancements(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_anti_snapback_suppresses_rebound_but_allows_intentional_opposite_flick(self) -> None:
        cfg = StickConfig(
            inner_deadzone=0.05,
            anti_snapback_enabled=True,
            anti_snapback_ms=30.0,
            anti_snapback_threshold=0.38,
        )
        lut = build_curve_lut(cfg)
        proc = StickProcessor()

        # 1. Full push right (+1.0, 0.0) arms snapback guard
        ox, oy = proc.process(1.0, 0.0, cfg, lut, dt=0.002)
        self.assertGreater(ox, 0.95)

        # 2. Sudden release back to center opens blanking window
        ox, oy = proc.process(0.0, 0.0, cfg, lut, dt=0.004)
        self.assertEqual((ox, oy), (0.0, 0.0))

        # 3. Mechanical spring rebound (-0.28, 0.0) 8ms later is suppressed to (0.0, 0.0)
        ox, oy = proc.process(-0.28, 0.0, cfg, lut, dt=0.008)
        self.assertEqual((ox, oy), (0.0, 0.0))

        # 4. After window expires (+30ms), normal small left tilt passes through
        ox, oy = proc.process(-0.28, 0.0, cfg, lut, dt=0.030)
        self.assertLess(ox, -0.15)

        # 5. Intentional full opposite flick (-0.85) immediately cancels blanking with zero lag
        proc.reset()
        proc.process(1.0, 0.0, cfg, lut, dt=0.002)
        proc.process(0.0, 0.0, cfg, lut, dt=0.002)
        ox, oy = proc.process(-0.85, 0.0, cfg, lut, dt=0.004)
        self.assertLess(ox, -0.75)

        # 6. Serialization round-trip
        rt = StickConfig.from_dict(cfg.to_dict())
        self.assertTrue(rt.anti_snapback_enabled)
        self.assertAlmostEqual(rt.anti_snapback_ms, 30.0)
        self.assertAlmostEqual(rt.anti_snapback_threshold, 0.38)

    def test_full_config_backup_and_restore_with_manifest_and_safety_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "cfg"
            pm = ProfileManager(cfg_dir)
            pm.save_settings({"surface_theme": "oled", "hud_button_colors": {"a": "#36E080"}})
            (cfg_dir / "macros.json").write_text(json.dumps({"macros": [{"id": "m1"}]}), encoding="utf-8")
            (cfg_dir / "session_history.json").write_text(json.dumps([{"avg_hz": 500}]), encoding="utf-8")

            zip_path = Path(tmp) / "full_backup.zip"
            pm.export_backup_zip(zip_path)
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                self.assertIn("settings.json", names)
                self.assertIn("macros.json", names)
                self.assertIn("session_history.json", names)
                self.assertTrue(any(n.startswith("profiles/") for n in names))

            # Modify live settings, then restore and verify safety snapshot created + settings restored
            pm.save_settings({"surface_theme": "obsidian"})
            restored = pm.import_backup_zip(zip_path)
            self.assertGreaterEqual(restored, 4)
            self.assertEqual(pm.load_settings().get("surface_theme"), "oled")
            backups = list((cfg_dir / "backups").glob("pre_restore_*.zip"))
            self.assertEqual(len(backups), 1)

    def test_collapsible_section_toggles_visibility_and_arrow(self) -> None:
        sec = CollapsibleSection("GAMEPAD HUD & STREAMING", expanded=False)
        lbl = QLabel("Inner content", sec)
        sec.content_layout.addWidget(lbl)
        self.assertFalse(sec.is_expanded())
        self.assertTrue(sec._header_btn.text().startswith("▸"))
        sec.toggle()
        self.assertTrue(sec.is_expanded())
        self.assertTrue(sec._header_btn.text().startswith("▾"))
        sec.close()


if __name__ == "__main__":
    unittest.main()
