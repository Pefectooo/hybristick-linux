"""Integration tests verifying 100% parity with game-macro-assistant-linux + InputWorker bridge."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from input_worker import (
    ABS_HAT0X,
    ABS_X,
    ABS_Y,
    BTN_SOUTH,
    BTN_THUMBL,
    BTN_TR,
    EV_ABS,
    EV_KEY,
    EV_SYN,
    InputWorker,
    SYN_REPORT,
)
from macros.config import ConfigManager as MacroConfigManager
from macros.engine import MacroEngine
from macros.uinput_out import MockVirtualInput


@dataclass
class _FakeEvent:
    type: int
    code: int
    value: int


@dataclass
class _FakeAbsInfo:
    value: int
    min: int
    max: int


class _FakeDevice:
    def __init__(self) -> None:
        self.name = "Mock Xbox One Pad"
        self._r, self._w = os.pipe()
        os.set_blocking(self._r, False)
        os.set_blocking(self._w, False)
        self._q: list[_FakeEvent] = []
        self._lock = threading.Lock()
        self._ranges = {
            ABS_X: (-32768, 32767),
            ABS_Y: (-32768, 32767),
            ABS_HAT0X: (-1, 1),
        }

    @property
    def fd(self) -> int:
        return self._r

    def capabilities(self, absinfo: bool = False, verbose: bool = False):
        if absinfo:
            return {
                EV_KEY: [BTN_SOUTH, BTN_THUMBL, BTN_TR],
                EV_ABS: [(c, _FakeAbsInfo(0, mn, mx)) for c, (mn, mx) in self._ranges.items()],
            }
        return {EV_KEY: [BTN_SOUTH, BTN_THUMBL, BTN_TR], EV_ABS: list(self._ranges.keys())}

    def absinfo(self, code: int) -> _FakeAbsInfo:
        mn, mx = self._ranges[code]
        return _FakeAbsInfo(0, mn, mx)

    def push(self, events: list[_FakeEvent]) -> None:
        with self._lock:
            self._q.extend(events)
        os.write(self._w, b"x")

    def read(self) -> list[_FakeEvent]:
        try:
            while os.read(self._r, 64):
                pass
        except OSError:
            pass
        with self._lock:
            out = list(self._q)
            self._q.clear()
        return out

    def grab(self) -> None:
        pass

    def ungrab(self) -> None:
        pass

    def close(self) -> None:
        for fd in (self._r, self._w):
            try:
                os.close(fd)
            except OSError:
                pass


class _FakeUInput:
    def __init__(self) -> None:
        self.writes: list[tuple[int, int, int]] = []
        self.syn_count = 0
        self._lock = threading.Lock()

    def write(self, t: int, c: int, v: int) -> None:
        with self._lock:
            self.writes.append((t, c, v))

    def syn(self) -> None:
        with self._lock:
            self.syn_count += 1

    def close(self) -> None:
        pass


class TestMacrosIntegration(unittest.TestCase):
    def test_default_config_matches_exact_macros_and_timings(self) -> None:
        cfg_path = ROOT / "macros" / "default_config.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["macros"]), 24)
        self.assertEqual(len(data["delay_vars"]), 12)
        self.assertEqual(data["delay_vars"]["breezi_jump_delay_ms"], 260)
        self.assertEqual(data["delay_vars"]["mawkzy_jump_delay_ms"], 200)
        self.assertEqual(data["delay_vars"]["zap_jump_delay_ms"], 180)
        self.assertEqual(data["delay_vars"]["horse_dash_car_angle"], 20)
        self.assertEqual(data["delay_vars"]["horse_dash_dashing_speed"], 155)
        self.assertEqual(data["delay_vars"]["horse_dash_time_betwwen_stages"], 930)
        self.assertEqual(data["delay_vars"]["repeat_delay_ms"], 27)
        self.assertEqual(data["delay_vars"]["wd_jump_hold_ms"], 12)

        by_id = {m["id"]: m for m in data["macros"]}
        self.assertEqual(by_id["stall (right)"]["name"], "Stall (Right side)")
        self.assertEqual(by_id["stall (right)"]["hotkey"], ["gamepad_l3"])
        self.assertTrue(by_id["stall (right)"]["enabled"])
        self.assertEqual(by_id["speed_flip_right_simple"]["hotkey"], ["gamepad_rb"])
        self.assertEqual(by_id["wall_dash_right"]["hotkey"], ["gamepad_dpad_right"])
        self.assertEqual(by_id["wall_dash_left"]["hotkey"], ["gamepad_dpad_left"])

        rl_prof = next(p for p in data["profiles"] if p["id"] == "rocket_league")
        self.assertEqual(rl_prof["mappings"]["jump"], "comma")
        self.assertEqual(rl_prof["mappings"]["boost"], "period")

    def test_input_worker_bridges_buttons_and_xbox_hat_dpad_to_macro_engine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = MacroConfigManager(config_path=Path(tmp) / "macros.json")
            out = MockVirtualInput()
            recorded_sleeps: list[float] = []

            def _fast_sleep(ms: float, stop_ev=None) -> bool:
                recorded_sleeps.append(ms)
                return not (stop_ev is not None and stop_ev.is_set())

            engine = MacroEngine(
                config=cfg,
                virtual_input=out,
                get_active_profiles=lambda: ["global", "rocket_league"],
                sleep_fn=_fast_sleep,
            )
            dev = _FakeDevice()
            worker = InputWorker(
                device_factory=lambda _p: dev,
                uinput_factory=_FakeUInput,
                exclusive_grab=True,
                active=True,
            )
            engine.attach_input_monitor(worker)  # type: ignore[arg-type]
            worker.set_button_callback(engine.handle_key_event)
            worker.start()
            worker.set_device("/dev/input/event99")

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not worker.get_snapshot().connected:
                time.sleep(0.01)

            # 1. Trigger Stall (Right side) via gamepad_l3 (BTN_THUMBL)
            dev.push(
                [
                    _FakeEvent(EV_KEY, BTN_THUMBL, 1),
                    _FakeEvent(EV_SYN, SYN_REPORT, 0),
                    _FakeEvent(EV_KEY, BTN_THUMBL, 0),
                    _FakeEvent(EV_SYN, SYN_REPORT, 0),
                ]
            )
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(out.events) < 6:
                time.sleep(0.01)

            # Exact Rocket League mapping: air_steer_right=d, air_roll_left=q, jump=comma
            self.assertIn(("press", "d"), out.events)
            self.assertIn(("press", "q"), out.events)
            self.assertIn(("press", "comma"), out.events)
            self.assertIn(("release", "comma"), out.events)
            self.assertIn(5.0, recorded_sleeps)

            # 2. Trigger Wall Dash Left via Xbox ABS_HAT0X = -1 -> release 0
            out.clear_events()
            dev.push([_FakeEvent(EV_ABS, ABS_HAT0X, -1), _FakeEvent(EV_SYN, SYN_REPORT, 0)])
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(out.events) < 4:
                time.sleep(0.01)
            # Release hat immediately stops repeating wall dash
            dev.push([_FakeEvent(EV_ABS, ABS_HAT0X, 0), _FakeEvent(EV_SYN, SYN_REPORT, 0)])
            time.sleep(0.05)

            self.assertIn(("press", "a"), out.events)
            self.assertIn(("press", "w"), out.events)
            self.assertIn(("press", "comma"), out.events)

            # 3. Verify conditional macro reads left-stick X from InputWorker
            dev.push([_FakeEvent(EV_ABS, ABS_X, -25000), _FakeEvent(EV_SYN, SYN_REPORT, 0)])
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and worker.get_left_stick_x() > -0.5:
                time.sleep(0.01)
            self.assertLess(worker.get_left_stick_x(), -0.5)

            engine.stop_all_macros()
            worker.stop()
            worker.close_fds()

    def test_dual_stage_and_conditional_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = MacroConfigManager(config_path=Path(tmp) / "macros.json")
            cfg.update_settings({"stage2_window_ms": 500, "stick_deadzone": 0.35})
            out = MockVirtualInput()

            def _fast_sleep(ms: float, stop_ev=None) -> bool:
                return not (stop_ev is not None and stop_ev.is_set())

            class _MockStick:
                def __init__(self, x: float) -> None:
                    self.x = x

                def get_left_stick_x(self) -> float:
                    return self.x

                def is_token_pressed(self, _tok: str) -> bool:
                    return False

            engine = MacroEngine(
                config=cfg,
                virtual_input=out,
                get_active_profiles=lambda: ["global", "rocket_league"],
                sleep_fn=_fast_sleep,
            )
            stick = _MockStick(-0.8)
            engine.attach_input_monitor(stick)  # type: ignore[arg-type]

            # 1. Dual-Stage macro: 1st press runs stage1, 2nd press within window runs stage2
            cfg.add_macro(
                {
                    "id": "test_dual_stage",
                    "name": "Test Dual-Stage",
                    "enabled": True,
                    "hotkey": ["gamepad_y"],
                    "type": "staged",
                    "stage1": [{"type": "press", "key": "jump"}, {"type": "release", "key": "jump"}],
                    "stage2": [{"type": "press", "key": "boost"}, {"type": "release", "key": "boost"}],
                    "stage1_repeat_while_held": False,
                    "stage2_repeat_while_held": False,
                    "humanize": False,
                    "profile": "rocket_league",
                }
            )
            engine.handle_key_event("gamepad_y", True)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and ("release", "comma") not in out.events:
                time.sleep(0.01)
            self.assertIn(("press", "comma"), out.events)
            self.assertNotIn(("press", "period"), out.events)

            engine.handle_key_event("gamepad_y", False)
            out.clear_events()

            engine.handle_key_event("gamepad_y", True)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and ("release", "period") not in out.events:
                time.sleep(0.01)
            self.assertIn(("press", "period"), out.events)
            engine.handle_key_event("gamepad_y", False)

            # 2. Conditional macro: stick left -> left target, stick right -> right target
            cfg.update_macro("speed_flip_both", {"enabled": True, "hotkey": ["gamepad_x"]})
            cfg.update_macro("speed_flip_left_simple", {"enabled": False})
            cfg.update_macro("speed_flip_right_simple", {"enabled": False})

            out.clear_events()
            stick.x = -0.8
            engine.handle_key_event("gamepad_x", True)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and len(out.events) < 2:
                time.sleep(0.01)
            self.assertIn(("press", "a"), out.events)
            engine.stop_all_macros()

            out.clear_events()
            stick.x = 0.8
            engine.handle_key_event("gamepad_x", True)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and len(out.events) < 2:
                time.sleep(0.01)
            self.assertIn(("press", "d"), out.events)
            engine.stop_all_macros()

    def test_controller_speedflip_neutralizes_stick_and_swallows_trigger_button(self) -> None:
        """Pressing RB while tilting Left Stick forward neutralizes virtual (X, Y) to (0, 0)
        and swallows RB so Speedflip behaves identically to keyboard execution, then restores stick."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = MacroConfigManager(config_path=Path(tmp) / "macros.json")
            out = MockVirtualInput()
            release_gate = threading.Event()
            entered_macro = threading.Event()

            def _gated_sleep(ms: float, stop_ev=None) -> bool:
                entered_macro.set()
                release_gate.wait(timeout=2.0)
                return not (stop_ev is not None and stop_ev.is_set())

            engine = MacroEngine(
                config=cfg,
                virtual_input=out,
                get_active_profiles=lambda: ["global", "rocket_league"],
                sleep_fn=_gated_sleep,
            )
            dev = _FakeDevice()
            ui = _FakeUInput()
            worker = InputWorker(
                device_factory=lambda _p: dev,
                uinput_factory=lambda: ui,
                exclusive_grab=True,
                active=True,
            )
            engine.attach_input_monitor(worker)  # type: ignore[arg-type]
            engine.set_active_macro_callback(worker.set_macro_stick_suppress)
            worker.set_button_callback(engine.handle_key_event)
            worker.set_macro_hooks(
                should_swallow=engine.should_swallow_gamepad_token,
                should_pre_suppress=engine.should_pre_suppress_stick,
            )
            worker.start()
            worker.set_device("/dev/input/event99")

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not worker.get_snapshot().uinput_ready:
                time.sleep(0.01)

            # 1. User drives forward holding Left Stick tilted forward/right
            dev.push(
                [
                    _FakeEvent(EV_ABS, ABS_X, 8000),
                    _FakeEvent(EV_ABS, ABS_Y, -32768),
                    _FakeEvent(EV_SYN, SYN_REPORT, 0),
                ]
            )
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and worker.get_snapshot().out_ly > -0.5:
                time.sleep(0.01)
            self.assertLess(worker.get_snapshot().out_ly, -0.9)

            # 2. User presses RB (BTN_TR) to execute Speed Flip Right while still holding Left Stick
            ui.writes.clear()
            dev.push(
                [
                    _FakeEvent(EV_KEY, BTN_TR, 1),
                    _FakeEvent(EV_SYN, SYN_REPORT, 0),
                ]
            )
            self.assertTrue(entered_macro.wait(timeout=2.0), "Speed Flip macro did not start")

            # Virtual Left Stick must be neutralized to (0.0, 0.0) and BTN_TR swallowed
            snap_mid = worker.get_snapshot()
            self.assertTrue(snap_mid.macro_suppressed)
            self.assertEqual(snap_mid.out_lx, 0.0)
            self.assertEqual(snap_mid.out_ly, 0.0)
            self.assertFalse(any(t == EV_KEY and c == BTN_TR for t, c, _v in ui.writes))
            self.assertIn((EV_ABS, ABS_X, 0), ui.writes)
            self.assertIn((EV_ABS, ABS_Y, 0), ui.writes)

            # 3. Allow macro to finish -> Left Stick must automatically restore to held forward tilt
            release_gate.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and (
                worker.get_snapshot().macro_suppressed or worker.get_snapshot().out_ly > -0.5
            ):
                time.sleep(0.01)

            snap_after = worker.get_snapshot()
            self.assertFalse(snap_after.macro_suppressed)
            self.assertLess(snap_after.out_ly, -0.9)
            self.assertIn(("press", "comma"), out.events)
            self.assertIn(("press", "d"), out.events)
            self.assertIn(("press", "w"), out.events)
            self.assertIn(("press", "s"), out.events)
            self.assertIn(("press", "e"), out.events)

            engine.stop_all_macros()
            worker.stop()
            worker.close_fds()

    def test_auto_boost_per_macro_overrides_and_hotkey_conflicts(self) -> None:
        from macros.engine import find_hotkey_conflicts

        with tempfile.TemporaryDirectory() as tmp:
            cfg = MacroConfigManager(config_path=Path(tmp) / "macros.json")
            out = MockVirtualInput()
            engine = MacroEngine(
                config=cfg,
                virtual_input=out,
                get_active_profiles=lambda: ["global", "rocket_league"],
                sleep_fn=lambda _ms, _ev=None: True,
            )
            # Per-macro override off bypasses global swallow/suppress
            cfg.add_macro(
                {
                    "id": "boost_test_macro",
                    "name": "Boost Test",
                    "enabled": True,
                    "hotkey": ["gamepad_y"],
                    "type": "simple",
                    "auto_boost": True,
                    "auto_powerslide": True,
                    "suppress_stick": "off",
                    "swallow_button": "off",
                    "stage1": [{"type": "press", "key": "jump"}, {"type": "delay", "ms": 20}, {"type": "release", "key": "jump"}],
                    "profile": "rocket_league",
                }
            )
            self.assertFalse(engine.should_swallow_gamepad_token("gamepad_y"))
            self.assertFalse(engine.should_pre_suppress_stick("gamepad_y"))

            engine.handle_key_event("gamepad_y", True)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and ("release", "shift") not in out.events:
                time.sleep(0.01)
            self.assertIn(("press", "period"), out.events)
            self.assertIn(("release", "period"), out.events)
            self.assertIn(("press", "shift"), out.events)
            self.assertIn(("release", "shift"), out.events)
            self.assertIn(("press", "comma"), out.events)

            # Hotkey conflict detector flags two enabled macros sharing the same hotkey
            cfg.add_macro(
                {
                    "id": "conflict_macro",
                    "name": "Conflict Macro",
                    "enabled": True,
                    "hotkey": ["gamepad_y"],
                    "type": "simple",
                    "stage1": [],
                    "profile": "rocket_league",
                }
            )
            conflicts = find_hotkey_conflicts(cfg.get_macros())
            self.assertIn("boost_test_macro", conflicts)
            self.assertIn("Conflict Macro", conflicts["boost_test_macro"])

    def test_speed_scale_and_active_macro_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = MacroConfigManager(config_path=Path(tmp) / "macros.json")
            out = MockVirtualInput()
            recorded_sleeps: list[float] = []
            active_events: list[dict] = []

            def _rec_sleep(ms: float, stop_ev=None) -> bool:
                recorded_sleeps.append(ms)
                return not (stop_ev is not None and stop_ev.is_set())

            def _on_ev(ev_type: str, payload: dict) -> None:
                if ev_type == "macro_active_changed":
                    active_events.append(payload)

            engine = MacroEngine(
                config=cfg,
                virtual_input=out,
                on_event=_on_ev,
                get_active_profiles=lambda: ["global", "rocket_league"],
                sleep_fn=_rec_sleep,
            )
            cfg.add_macro(
                {
                    "id": "scaled_macro",
                    "name": "Scaled Speedflip",
                    "enabled": True,
                    "hotkey": ["gamepad_b"],
                    "type": "simple",
                    "speed_scale": 1.25,
                    "stage1": [
                        {"type": "press", "key": "jump"},
                        {"type": "delay", "ms": 100},
                        {"type": "release", "key": "jump"},
                    ],
                    "profile": "rocket_league",
                }
            )
            engine.handle_key_event("gamepad_b", True)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and len(active_events) < 2:
                time.sleep(0.01)

            self.assertEqual(len(recorded_sleeps), 1)
            self.assertAlmostEqual(recorded_sleeps[0], 80.0, places=2)
            self.assertGreaterEqual(len(active_events), 2)
            self.assertEqual(active_events[0]["active_names"], ["Scaled Speedflip"])
            self.assertEqual(active_events[-1]["active_names"], [])

            # Profile cycle hotkey fires on combo even when macros are paused
            cycled: list[bool] = []
            engine.set_listening(False, play_sound=False)
            engine.set_profile_cycle_hotkey(["gamepad_select", "gamepad_rb"], callback=lambda: cycled.append(True))
            engine.handle_key_event("gamepad_select", True)
            self.assertEqual(len(cycled), 0)
            engine.handle_key_event("gamepad_rb", True)
            self.assertEqual(len(cycled), 1)
            engine.handle_key_event("gamepad_rb", False)
            engine.handle_key_event("gamepad_select", False)

            # Dry-Run mode emits virtual_keys_changed without writing real virtual output
            vkeys_events: list[dict] = []
            out.clear_events()
            engine_dr = MacroEngine(
                config=cfg,
                virtual_input=out,
                on_event=lambda et, pl: vkeys_events.append(pl) if et == "virtual_keys_changed" else None,
                get_active_profiles=lambda: ["global", "rocket_league"],
                sleep_fn=_rec_sleep,
            )
            engine_dr.set_dry_run(True)
            engine_dr.trigger_macro_test("scaled_macro")
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and not any(e.get("keys") for e in vkeys_events):
                time.sleep(0.01)
            self.assertEqual(out.events, [])
            self.assertTrue(any("comma" in e.get("keys", []) for e in vkeys_events))

            # Cooldown / Debounce blocks rapid double-triggers within cooldown_ms
            from macros.engine import clean_recorded_steps

            cleaned = clean_recorded_steps([
                {"type": "delay", "ms": 400},
                {"type": "press", "key": "w"},
                {"type": "delay", "ms": 5000},
                {"type": "release", "key": "w"},
                {"type": "delay", "ms": 900},
            ])
            self.assertEqual(
                cleaned,
                [
                    {"type": "press", "key": "w"},
                    {"type": "delay", "ms": 1500},
                    {"type": "release", "key": "w"},
                ],
            )

            out.clear_events()
            cfg.add_macro(
                {
                    "id": "cooldown_macro",
                    "name": "Cooldown Test",
                    "enabled": True,
                    "hotkey": ["gamepad_a"],
                    "type": "simple",
                    "cooldown_ms": 200,
                    "stage1": [{"type": "press", "key": "jump"}, {"type": "release", "key": "jump"}],
                    "profile": "rocket_league",
                }
            )
            engine.set_listening(True, play_sound=False)
            engine.handle_key_event("gamepad_a", True)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and ("release", "comma") not in out.events:
                time.sleep(0.01)
            engine.handle_key_event("gamepad_a", False)
            first_count = out.events.count(("press", "comma"))
            self.assertEqual(first_count, 1)

            # Immediate bounce within 200ms cooldown is ignored
            engine.handle_key_event("gamepad_a", True)
            time.sleep(0.03)
            engine.handle_key_event("gamepad_a", False)
            self.assertEqual(out.events.count(("press", "comma")), 1)


if __name__ == "__main__":
    unittest.main()
