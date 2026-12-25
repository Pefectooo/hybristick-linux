"""Unit tests for InputWorker using mocked evdev InputDevice and UInput objects."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from input_worker import (
    ABS_HAT0X,
    ABS_HAT0Y,
    ABS_RX,
    ABS_RY,
    ABS_X,
    ABS_Y,
    ABS_Z,
    ABS_RZ,
    BTN_DPAD_RIGHT,
    BTN_SOUTH,
    EV_ABS,
    EV_KEY,
    EV_SYN,
    InputWorker,
    SYN_REPORT,
    VIRTUAL_DEVICE_NAME,
    VIRTUAL_PRODUCT_ID,
    VIRTUAL_VENDOR_ID,
    VIRTUAL_VERSION,
    _is_gamepad_device,
    denormalize_stick_axis,
    normalize_axis_value,
    normalize_trigger_value,
)
from math_engine import PipelineConfig, StickConfig


@dataclass
class FakeEvent:
    type: int
    code: int
    value: int


@dataclass
class FakeAbsInfo:
    value: int
    min: int
    max: int


class FakeDevice:
    def __init__(self, name: str, abs_ranges: dict[int, tuple[int, int]], key_codes: list[int]) -> None:
        self.name = name
        self._r, self._w = os.pipe()
        os.set_blocking(self._r, False)
        os.set_blocking(self._w, False)
        self._abs_ranges = abs_ranges
        self._key_codes = key_codes
        self._queue: list[FakeEvent] = []
        self._q_lock = threading.Lock()
        self.grabbed = False
        self.grab_count = 0
        self.ungrab_count = 0
        self.closed = False
        self.fail_next_read = False

    @property
    def fd(self) -> int:
        return self._r

    def capabilities(self, absinfo: bool = False, verbose: bool = False):
        if absinfo:
            return {
                EV_KEY: list(self._key_codes),
                EV_ABS: [(c, FakeAbsInfo(0, mn, mx)) for c, (mn, mx) in self._abs_ranges.items()],
            }
        return {
            EV_KEY: list(self._key_codes),
            EV_ABS: list(self._abs_ranges.keys()),
        }

    def absinfo(self, code: int) -> FakeAbsInfo:
        mn, mx = self._abs_ranges[code]
        return FakeAbsInfo(0 if mn < 0 else 128, mn, mx)

    def push(self, events: list[FakeEvent]) -> None:
        with self._q_lock:
            self._queue.extend(events)
        os.write(self._w, b"x")

    def trigger_disconnect(self) -> None:
        self.fail_next_read = True
        os.write(self._w, b"!")

    def read(self) -> list[FakeEvent]:
        try:
            while os.read(self._r, 64):
                pass
        except OSError:
            pass
        if self.fail_next_read:
            raise OSError(19, "No such device")
        with self._q_lock:
            out = list(self._queue)
            self._queue.clear()
        return out

    def grab(self) -> None:
        self.grabbed = True
        self.grab_count += 1

    def ungrab(self) -> None:
        self.grabbed = False
        self.ungrab_count += 1

    def close(self) -> None:
        self.closed = True
        for fd in (self._r, self._w):
            try:
                os.close(fd)
            except OSError:
                pass


class FakeUInput:
    def __init__(self) -> None:
        self.writes: list[tuple[int, int, int]] = []
        self.syn_count = 0
        self.closed = False
        self._lock = threading.Lock()

    def write(self, ev_type: int, code: int, value: int) -> None:
        with self._lock:
            self.writes.append((ev_type, code, value))

    def syn(self) -> None:
        with self._lock:
            self.syn_count += 1

    def close(self) -> None:
        self.closed = True


class TestInputWorker(unittest.TestCase):
    def test_axis_and_trigger_normalization(self) -> None:
        # Signed Xbox 360 range
        self.assertEqual(normalize_axis_value(0, -32768, 32767), 0.0)
        self.assertAlmostEqual(normalize_axis_value(-32768, -32768, 32767), -1.0, places=5)
        self.assertAlmostEqual(normalize_axis_value(32767, -32768, 32767), 1.0, places=5)

        # Unsigned DualSense range (0..255 centered at 128)
        self.assertEqual(normalize_axis_value(128, 0, 255), 0.0)
        self.assertAlmostEqual(normalize_axis_value(0, 0, 255), -1.0, places=5)
        self.assertAlmostEqual(normalize_axis_value(255, 0, 255), 1.0, places=5)

        # Triggers
        self.assertEqual(normalize_trigger_value(0, 0, 1023), 0)
        self.assertEqual(normalize_trigger_value(1023, 0, 1023), 255)
        self.assertEqual(normalize_trigger_value(512, 0, 1023), 128)

        # Denormalization
        self.assertEqual(denormalize_stick_axis(-1.0), -32768)
        self.assertEqual(denormalize_stick_axis(0.0), 0)
        self.assertEqual(denormalize_stick_axis(1.0), 32767)

    def test_self_device_filter(self) -> None:
        self.assertEqual(VIRTUAL_DEVICE_NAME, "HybriStick Virtual Xbox One Pad")
        self.assertEqual(VIRTUAL_VENDOR_ID, 0x045E)
        self.assertEqual(VIRTUAL_PRODUCT_ID, 0x02EA)
        self.assertEqual(VIRTUAL_VERSION, 0x0301)

        self_dev = FakeDevice(VIRTUAL_DEVICE_NAME, {ABS_X: (-32768, 32767), ABS_Y: (-32768, 32767)}, [BTN_SOUTH])
        real_dev = FakeDevice("Sony DualSense Controller", {ABS_X: (0, 255), ABS_Y: (0, 255), ABS_RX: (0, 255), ABS_RY: (0, 255)}, [BTN_SOUTH])
        sensor_dev = FakeDevice("Sony DualSense Motion Sensors", {ABS_X: (-1000, 1000), ABS_Y: (-1000, 1000)}, [])
        try:
            self.assertEqual(_is_gamepad_device(self_dev), (False, False))
            self.assertEqual(_is_gamepad_device(real_dev), (True, True))
            self.assertEqual(_is_gamepad_device(sensor_dev), (False, False))
        finally:
            self_dev.close()
            real_dev.close()
            sensor_dev.close()

    def test_packet_batching_grab_passthrough_and_cleanup(self) -> None:
        dev = FakeDevice(
            "Mock Xbox Pad",
            {
                ABS_X: (-32768, 32767),
                ABS_Y: (-32768, 32767),
                ABS_RX: (-32768, 32767),
                ABS_RY: (-32768, 32767),
                ABS_Z: (0, 1023),
                ABS_RZ: (0, 1023),
                ABS_HAT0X: (-1, 1),
                ABS_HAT0Y: (-1, 1),
            },
            [BTN_SOUTH, BTN_DPAD_RIGHT],
        )
        ui = FakeUInput()
        cfg = PipelineConfig.build(
            left=StickConfig(inner_deadzone=0.0, outer_shape="square"),
            right=StickConfig(inner_deadzone=0.0, outer_shape="circle"),
            right_stick_enabled=False,
        )
        worker = InputWorker(
            initial_config=cfg,
            device_factory=lambda _p: dev,
            uinput_factory=lambda: ui,
            exclusive_grab=True,
            active=True,
        )
        worker.start()
        worker.set_device("/dev/input/event99")

        # Wait for open + grab + uinput ready
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            snap = worker.get_snapshot()
            if snap.connected and snap.grabbed and snap.uinput_ready:
                break
            time.sleep(0.01)

        self.assertTrue(dev.grabbed)
        self.assertEqual(dev.grab_count, 1)

        # Diagonal unit-circle input should square to (+/-1.0, +/-1.0)
        d_raw_x = int(round(32767 / (2 ** 0.5)))
        d_raw_y = int(round(-32768 / (2 ** 0.5)))
        dev.push(
            [
                FakeEvent(EV_ABS, ABS_X, d_raw_x),
                FakeEvent(EV_ABS, ABS_Y, d_raw_y),
                FakeEvent(EV_ABS, ABS_RX, 10000),
                FakeEvent(EV_ABS, ABS_RY, -10000),
                FakeEvent(EV_ABS, ABS_Z, 1023),
                FakeEvent(EV_ABS, ABS_RZ, 512),
                FakeEvent(EV_KEY, BTN_SOUTH, 1),
                FakeEvent(EV_KEY, BTN_DPAD_RIGHT, 1),
                FakeEvent(EV_SYN, SYN_REPORT, 0),
            ]
        )

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and ui.syn_count < 1:
            time.sleep(0.01)

        self.assertEqual(ui.syn_count, 1)
        written = {(t, c): v for t, c, v in ui.writes}
        self.assertAlmostEqual(written[(EV_ABS, ABS_X)], 32767, delta=2)
        self.assertAlmostEqual(written[(EV_ABS, ABS_Y)], -32768, delta=2)
        # Right stick disabled -> pure unmodified passthrough
        self.assertEqual(written[(EV_ABS, ABS_RX)], 10000)
        self.assertEqual(written[(EV_ABS, ABS_RY)], -10000)
        # Triggers & buttons & dpad hat passthrough
        self.assertEqual(written[(EV_ABS, ABS_Z)], 255)
        self.assertEqual(written[(EV_ABS, ABS_RZ)], 128)
        self.assertEqual(written[(EV_KEY, BTN_SOUTH)], 1)
        self.assertEqual(written[(EV_ABS, ABS_HAT0X)], 1)

        snap = worker.get_snapshot()
        self.assertAlmostEqual(snap.out_lx, 1.0, places=3)
        self.assertAlmostEqual(snap.out_ly, -1.0, places=3)
        self.assertGreater(snap.latency_us, 0.0)
        self.assertIn(BTN_SOUTH, snap.active_buttons)
        self.assertIn(BTN_DPAD_RIGHT, snap.active_buttons)

        # Toggle grab off -> ungrabs cleanly
        worker.set_exclusive_grab(False)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and dev.grabbed:
            time.sleep(0.01)
        self.assertFalse(dev.grabbed)
        self.assertGreaterEqual(dev.ungrab_count, 1)

        worker.stop()
        worker.close_fds()
        self.assertTrue(dev.closed)
        self.assertTrue(ui.closed)

    def test_disconnect_ungrabs_gracefully(self) -> None:
        dev = FakeDevice("Flaky Pad", {ABS_X: (-32768, 32767), ABS_Y: (-32768, 32767)}, [BTN_SOUTH])
        ui = FakeUInput()
        worker = InputWorker(
            device_factory=lambda _p: dev,
            uinput_factory=lambda: ui,
            exclusive_grab=True,
            active=True,
        )
        worker.start()
        worker.set_device("/dev/input/event98")

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not dev.grabbed:
            time.sleep(0.01)
        self.assertTrue(dev.grabbed)

        dev.trigger_disconnect()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and worker.get_snapshot().connected:
            time.sleep(0.01)

        self.assertFalse(worker.get_snapshot().connected)
        self.assertFalse(dev.grabbed)
        self.assertTrue(dev.closed)
        self.assertIn("disconnected", worker.get_snapshot().error_message.lower())

        worker.stop()
        worker.close_fds()

    def test_stall_y_suppressor_modes_and_capture(self) -> None:
        from math_engine import StallSuppressorConfig

        dev = FakeDevice(
            "Stall Test Pad",
            {ABS_X: (-32768, 32767), ABS_Y: (-32768, 32767)},
            [BTN_SOUTH, BTN_DPAD_RIGHT],
        )
        ui = FakeUInput()
        cfg = PipelineConfig.build(
            left=StickConfig(inner_deadzone=0.0, outer_shape="circle"),
            stall_suppressor=StallSuppressorConfig(
                enabled=True,
                button_code=BTN_SOUTH,
                button_name="BTN_SOUTH",
                mode="y_only",
                duration_ms=40.0,
                active_while_held=False,
                swallow_button=False,
            ),
        )
        worker = InputWorker(
            initial_config=cfg,
            device_factory=lambda _p: dev,
            uinput_factory=lambda: ui,
            exclusive_grab=True,
            active=True,
        )
        worker.start()
        worker.set_device("/dev/input/event97")

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not worker.get_snapshot().uinput_ready:
            time.sleep(0.01)

        # Tilt stick mid-range (50% X, 20% Y) + press BTN_SOUTH (not swallowed)
        worker.start_button_capture()
        dev.push(
            [
                FakeEvent(EV_ABS, ABS_X, 16384),
                FakeEvent(EV_ABS, ABS_Y, 6554),
                FakeEvent(EV_KEY, BTN_SOUTH, 1),
                FakeEvent(EV_SYN, SYN_REPORT, 0),
            ]
        )

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and ui.syn_count < 1:
            time.sleep(0.01)

        # Capture listener caught BTN_SOUTH
        captured = worker.poll_captured_button()
        self.assertIsNotNone(captured)
        self.assertEqual(captured[0], BTN_SOUTH)

        # Heli mode: OUT Y forced to 0, OUT X preserved, button passed through
        snap = worker.get_snapshot()
        self.assertEqual(snap.out_ly, 0.0)
        self.assertGreater(snap.out_lx, 0.45)
        self.assertTrue(any(t == EV_KEY and c == BTN_SOUTH and v == 1 for t, c, v in ui.writes))

        # Wait for 40ms pulse to expire -> Y returns automatically
        time.sleep(0.08)
        snap_after = worker.get_snapshot()
        self.assertGreater(snap_after.out_ly, 0.15)
        self.assertFalse(snap_after.stall_suppressed)

        # Switch to Pure KBM Stall (xy) + swallow_button=True
        ui.writes.clear()
        ui.syn_count = 0
        worker.set_config(
            PipelineConfig.build(
                left=StickConfig(inner_deadzone=0.0, outer_shape="circle"),
                stall_suppressor=StallSuppressorConfig(
                    enabled=True,
                    button_code=BTN_SOUTH,
                    button_name="BTN_SOUTH",
                    mode="xy",
                    duration_ms=40.0,
                    active_while_held=True,
                    swallow_button=True,
                ),
            )
        )
        dev.push([FakeEvent(EV_KEY, BTN_SOUTH, 1), FakeEvent(EV_SYN, SYN_REPORT, 0)])
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and ui.syn_count < 1:
            time.sleep(0.01)

        snap_xy = worker.get_snapshot()
        self.assertEqual(snap_xy.out_lx, 0.0)
        self.assertEqual(snap_xy.out_ly, 0.0)
        self.assertFalse(any(t == EV_KEY and c == BTN_SOUTH for t, c, _v in ui.writes))

        worker.stop()
        worker.close_fds()


    def test_stick_swap_and_trigger_macro_edges(self) -> None:
        dev = FakeDevice(
            "Southpaw Pad",
            {ABS_X: (-32768, 32767), ABS_Y: (-32768, 32767), ABS_Z: (0, 255), ABS_RZ: (0, 255)},
            [BTN_SOUTH],
        )
        ui = FakeUInput()
        macro_evs: list[tuple[str, bool]] = []
        cfg = PipelineConfig.build(
            left=StickConfig(inner_deadzone=0.0, outer_shape="circle"),
            swap_sticks=True,
        )
        worker = InputWorker(
            initial_config=cfg,
            device_factory=lambda _p: dev,
            uinput_factory=lambda: ui,
            on_button_event=lambda tok, pr: macro_evs.append((tok, pr)),
        )
        worker.start()
        worker.set_device("/dev/input/event96")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not dev.grabbed:
            time.sleep(0.01)

        dev.push([
            FakeEvent(EV_ABS, ABS_X, 32767),
            FakeEvent(EV_ABS, ABS_Z, 200),
            FakeEvent(EV_ABS, ABS_RZ, 220),
            FakeEvent(EV_SYN, SYN_REPORT, 0),
        ])
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(macro_evs) < 2:
            time.sleep(0.01)

        self.assertTrue(any(t == EV_ABS and c == ABS_RX and v > 30000 for t, c, v in ui.writes))
        self.assertIn(("gamepad_lt", True), macro_evs)
        self.assertIn(("gamepad_rt", True), macro_evs)

        dev.push([
            FakeEvent(EV_ABS, ABS_Z, 10),
            FakeEvent(EV_ABS, ABS_RZ, 10),
            FakeEvent(EV_SYN, SYN_REPORT, 0),
        ])
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(macro_evs) < 4:
            time.sleep(0.01)
        self.assertIn(("gamepad_lt", False), macro_evs)
        self.assertIn(("gamepad_rt", False), macro_evs)

        worker.stop()
        worker.close_fds()

    def test_read_controller_battery_ignores_laptop_and_reads_wireless_pad(self) -> None:
        import tempfile
        from input_worker import read_controller_battery

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bat0 = root / "BAT0"
            bat0.mkdir()
            (bat0 / "capacity").write_text("95\n", encoding="utf-8")
            (bat0 / "status").write_text("Discharging\n", encoding="utf-8")
            self.assertIsNone(read_controller_battery(root))

            ds = root / "sony_controller_battery_aa_bb"
            ds.mkdir()
            (ds / "capacity").write_text("72\n", encoding="utf-8")
            (ds / "status").write_text("Charging\n", encoding="utf-8")
            self.assertEqual(read_controller_battery(root), (72, "Charging"))

if __name__ == "__main__":
    unittest.main()
