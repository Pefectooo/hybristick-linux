"""Unit tests for profiles.py JSON persistence and built-in seeding."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from math_engine import StickConfig
from profiles import DEFAULT_PROFILE_NAME, Profile, ProfileManager


class TestProfiles(unittest.TestCase):
    def test_builtin_seeding_and_crud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = ProfileManager(config_dir=Path(tmp))
            profs = mgr.list_profiles()
            names = [p.name for p in profs]
            self.assertIn("Raw Default", names)
            self.assertIn(DEFAULT_PROFILE_NAME, names)
            self.assertIn("Freestyle Aggressive", names)
            self.assertEqual(mgr.get_default_profile_name(), DEFAULT_PROFILE_NAME)

            # Save custom profile and round-trip
            custom = Profile(
                name="My Rocket Preset",
                description="Fast aerial test",
                left_stick=StickConfig(
                    inner_shape="hybrid",
                    inner_deadzone=0.07,
                    inner_hybrid_blend=0.35,
                    outer_shape="hybrid",
                    square_blend=0.90,
                    square_edge_width=0.45,
                    x_outer_scale=0.96,
                    y_outer_scale=1.12,
                    diagonal_stability=0.40,
                    cardinal_snap_enabled=True,
                    cardinal_snap_threshold=0.80,
                    cardinal_snap_h_deg=6.5,
                    cardinal_snap_v_deg=4.0,
                    curve_mode="custom",
                    curve_points=((0.20, 0.16), (0.50, 0.52), (0.80, 0.89)),
                ),
                right_stick=StickConfig(inner_deadzone=0.09),
                right_stick_enabled=True,
                builtin=False,
            )
            mgr.save_profile(custom)
            loaded = mgr.load_profile("My Rocket Preset")
            self.assertEqual(loaded.name, custom.name)
            self.assertEqual(loaded.description, custom.description)
            self.assertTrue(loaded.right_stick_enabled)
            self.assertEqual(loaded.left_stick.to_dict(), custom.left_stick.to_dict())
            self.assertTrue(loaded.left_stick.cardinal_snap_enabled)
            self.assertEqual(loaded.left_stick.cardinal_snap_threshold, 0.80)
            self.assertEqual(loaded.left_stick.cardinal_snap_h_deg, 6.5)
            self.assertEqual(loaded.left_stick.cardinal_snap_v_deg, 4.0)
            self.assertEqual(loaded.right_stick.inner_deadzone, 0.09)

            # Set default + rename updates default automatically
            mgr.set_default_profile("My Rocket Preset")
            self.assertEqual(mgr.get_default_profile_name(), "My Rocket Preset")

            renamed = mgr.rename_profile("My Rocket Preset", "Grand Champ Tune")
            self.assertEqual(renamed.name, "Grand Champ Tune")
            self.assertEqual(mgr.get_default_profile_name(), "Grand Champ Tune")
            with self.assertRaises(FileNotFoundError):
                mgr.load_profile("My Rocket Preset")

            # Delete falls back default to another profile
            mgr.delete_profile("Grand Champ Tune")
            with self.assertRaises(FileNotFoundError):
                mgr.load_profile("Grand Champ Tune")
            self.assertNotEqual(mgr.get_default_profile_name(), "Grand Champ Tune")
            self.assertTrue(bool(mgr.get_default_profile_name()))

            # Legacy profile JSON lacking cardinal_snap_* keys loads cleanly with safe defaults
            legacy_path = mgr.profiles_dir / "legacy-preset.json"
            legacy_path.write_text(
                '{"version": 1, "name": "Legacy Preset", "left_stick": {"inner_deadzone": 0.06}}',
                encoding="utf-8",
            )
            legacy = mgr.load_profile("Legacy Preset")
            self.assertFalse(legacy.left_stick.cardinal_snap_enabled)
            self.assertEqual(legacy.left_stick.cardinal_snap_threshold, 0.85)
            self.assertEqual(legacy.left_stick.cardinal_snap_h_deg, 5.0)
            self.assertEqual(legacy.left_stick.cardinal_snap_v_deg, 3.0)
            self.assertFalse(legacy.stall_suppressor.enabled)
            self.assertEqual(legacy.stall_suppressor.duration_ms, 50.0)
            self.assertEqual(legacy.stall_suppressor.mode, "y_only")

            from math_engine import StallSuppressorConfig

            stall_prof = Profile(
                name="Heli Stall Profile",
                description="Heli reset preset",
                left_stick=StickConfig(),
                right_stick=StickConfig(),
                stall_suppressor=StallSuppressorConfig(
                    enabled=True,
                    button_code=317,
                    button_name="BTN_THUMBL",
                    mode="xy",
                    duration_ms=75.0,
                    active_while_held=True,
                    swallow_button=True,
                ),
                match_window="rocketleague, rocket league",
            )
            mgr.save_profile(stall_prof)
            loaded_stall = mgr.load_profile("Heli Stall Profile")
            self.assertEqual(loaded_stall.stall_suppressor, stall_prof.stall_suppressor)
            self.assertEqual(loaded_stall.match_window, "rocketleague, rocket league")

            from macros.window_detect import match_window_pattern

            self.assertTrue(match_window_pattern("Rocket League (64-bit, DX11)", loaded_stall.match_window))
            self.assertFalse(match_window_pattern("Firefox Browser", loaded_stall.match_window))

            # Clone profile + swap_sticks persistence + full backup/restore .zip round-trip
            cloned = mgr.clone_profile("Heli Stall Profile")
            self.assertIn("(Copy)", cloned.name)
            swapped = Profile(
                name="Southpaw Test",
                description="Swap sticks",
                left_stick=StickConfig(invert_x=True, invert_y=True),
                right_stick=StickConfig(),
                swap_sticks=True,
            )
            mgr.save_profile(swapped)
            loaded_sw = mgr.load_profile("Southpaw Test")
            self.assertTrue(loaded_sw.swap_sticks)
            self.assertTrue(loaded_sw.left_stick.invert_x)
            self.assertTrue(loaded_sw.left_stick.invert_y)

            backup_zip = Path(tmp) / "backup.zip"
            mgr.export_backup_zip(backup_zip)
            self.assertTrue(backup_zip.exists())
            mgr2 = ProfileManager(config_dir=Path(tmp) / "restored")
            restored_count = mgr2.import_backup_zip(backup_zip)
            self.assertGreaterEqual(restored_count, 2)
            self.assertTrue(mgr2.load_profile("Southpaw Test").swap_sticks)

            # Export / import round-trip with triggers and button remaps
            from math_engine import TriggerConfig

            rich_prof = Profile(
                name="Trigger Remap Test",
                description="Hair trigger + button remap",
                left_stick=StickConfig(anti_deadzone=0.06, center_offset_x=0.02),
                right_stick=StickConfig(),
                lt_trigger=TriggerConfig(hair_trigger=True, hair_threshold=0.12),
                rt_trigger=TriggerConfig(inner_deadzone=0.05, outer_deadzone=0.05),
                button_remaps=((317, 305),),
            )
            mgr.save_profile(rich_prof)
            exp_path = Path(tmp) / "exported.json"
            mgr.export_profile_to_file("Trigger Remap Test", exp_path)
            imported = mgr.import_profile_from_file(exp_path)
            self.assertNotEqual(imported.name, "Trigger Remap Test")
            self.assertTrue(imported.lt_trigger.hair_trigger)
            self.assertEqual(imported.button_remaps, ((317, 305),))
            self.assertAlmostEqual(imported.left_stick.anti_deadzone, 0.06, places=4)

            # v2.2.0 Share Code roundtrip & XDG Autostart toggle
            from profiles import (
                decode_profile_share_code,
                encode_profile_share_code,
                is_autostart_enabled,
                set_autostart_enabled,
            )

            code = encode_profile_share_code(rich_prof)
            self.assertTrue(code.startswith("HYBRI1:"))
            decoded = decode_profile_share_code(code)
            self.assertEqual(decoded.name, "Trigger Remap Test")
            self.assertEqual(decoded.button_remaps, ((317, 305),))
            self.assertTrue(decoded.lt_trigger.hair_trigger)

            auto_dir = Path(tmp) / "autostart"
            self.assertFalse(is_autostart_enabled(auto_dir))
            desktop_file = set_autostart_enabled(True, minimized=True, autostart_dir=auto_dir)
            self.assertTrue(is_autostart_enabled(auto_dir))
            self.assertIn("--minimized", desktop_file.read_text(encoding="utf-8"))
            set_autostart_enabled(False, autostart_dir=auto_dir)
            self.assertFalse(is_autostart_enabled(auto_dir))


if __name__ == "__main__":
    unittest.main()
