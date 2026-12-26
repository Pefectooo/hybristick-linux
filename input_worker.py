"""Dedicated high-priority evdev -> StickProcessor -> uinput input worker thread.

Runs completely decoupled from the PyQt6 GUI thread. Communicates outward only
through atomic replacement of an immutable TelemetrySnapshot, and inward via
atomic replacement of an immutable PipelineConfig and thread-safe control flags.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import selectors
import threading
import time
from typing import Any, Callable

from math_engine import PipelineConfig, StickConfig, StickProcessor, process_trigger_value

try:
    import evdev  # type: ignore
    from evdev import AbsInfo, ecodes  # type: ignore

    EVDEV_AVAILABLE = True
except Exception:  # pragma: no cover - fallback when evdev is absent
    evdev = None
    AbsInfo = None
    ecodes = None
    EVDEV_AVAILABLE = False

try:
    from macros.keymaps import ecode_to_token as _ECODE_TO_TOKEN
except Exception:  # pragma: no cover
    _ECODE_TO_TOKEN = None

VIRTUAL_DEVICE_NAME = "HybriStick Virtual Xbox One Pad"
VIRTUAL_VENDOR_ID = 0x045E
VIRTUAL_PRODUCT_ID = 0x02EA
VIRTUAL_VERSION = 0x0301


def _code(name: str, fallback: int) -> int:
    if ecodes is not None:
        return int(getattr(ecodes, name, fallback))
    return fallback


# Linux input event constants (resolved dynamically from evdev.ecodes when present).
EV_SYN = _code("EV_SYN", 0)
EV_KEY = _code("EV_KEY", 1)
EV_ABS = _code("EV_ABS", 3)
SYN_REPORT = _code("SYN_REPORT", 0)
BUS_USB = _code("BUS_USB", 0x03)

ABS_X = _code("ABS_X", 0x00)
ABS_Y = _code("ABS_Y", 0x01)
ABS_Z = _code("ABS_Z", 0x02)
ABS_RX = _code("ABS_RX", 0x03)
ABS_RY = _code("ABS_RY", 0x04)
ABS_RZ = _code("ABS_RZ", 0x05)
ABS_GAS = _code("ABS_GAS", 0x09)
ABS_BRAKE = _code("ABS_BRAKE", 0x0A)
ABS_HAT0X = _code("ABS_HAT0X", 0x10)
ABS_HAT0Y = _code("ABS_HAT0Y", 0x11)

BTN_GAMEPAD = _code("BTN_GAMEPAD", 0x130)
BTN_SOUTH = _code("BTN_SOUTH", 0x130)
BTN_EAST = _code("BTN_EAST", 0x131)
BTN_NORTH = _code("BTN_NORTH", 0x133)
BTN_WEST = _code("BTN_WEST", 0x134)
BTN_TL = _code("BTN_TL", 0x136)
BTN_TR = _code("BTN_TR", 0x137)
BTN_TL2 = _code("BTN_TL2", 0x138)
BTN_TR2 = _code("BTN_TR2", 0x139)
BTN_SELECT = _code("BTN_SELECT", 0x13A)
BTN_START = _code("BTN_START", 0x13B)
BTN_MODE = _code("BTN_MODE", 0x13C)
BTN_THUMBL = _code("BTN_THUMBL", 0x13D)
BTN_THUMBR = _code("BTN_THUMBR", 0x13E)
BTN_JOYSTICK = _code("BTN_JOYSTICK", 0x120)

BTN_DPAD_UP = _code("BTN_DPAD_UP", 0x220)
BTN_DPAD_DOWN = _code("BTN_DPAD_DOWN", 0x221)
BTN_DPAD_LEFT = _code("BTN_DPAD_LEFT", 0x222)
BTN_DPAD_RIGHT = _code("BTN_DPAD_RIGHT", 0x223)

VIRTUAL_BUTTON_CODES: tuple[int, ...] = (
    BTN_SOUTH,
    BTN_EAST,
    BTN_NORTH,
    BTN_WEST,
    BTN_TL,
    BTN_TR,
    BTN_SELECT,
    BTN_START,
    BTN_MODE,
    BTN_THUMBL,
    BTN_THUMBR,
)

PASSTHROUGH_BUTTON_SET: frozenset[int] = frozenset(VIRTUAL_BUTTON_CODES)
DPAD_BUTTON_CODES: frozenset[int] = frozenset(
    (BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT)
)
STICK_AXES: frozenset[int] = frozenset((ABS_X, ABS_Y, ABS_RX, ABS_RY))


@dataclass(frozen=True)
class GamepadInfo:
    """Metadata describing a detected physical gamepad device."""

    path: str
    name: str
    phys: str
    vendor: int
    product: int
    has_right_stick: bool = True


_FALLBACK_BTN_NAMES: dict[int, str] = {
    BTN_SOUTH: "BTN_SOUTH",
    BTN_EAST: "BTN_EAST",
    BTN_NORTH: "BTN_NORTH",
    BTN_WEST: "BTN_WEST",
    BTN_TL: "BTN_TL",
    BTN_TR: "BTN_TR",
    BTN_TL2: "BTN_TL2",
    BTN_TR2: "BTN_TR2",
    BTN_SELECT: "BTN_SELECT",
    BTN_START: "BTN_START",
    BTN_MODE: "BTN_MODE",
    BTN_THUMBL: "BTN_THUMBL",
    BTN_THUMBR: "BTN_THUMBR",
    BTN_DPAD_UP: "BTN_DPAD_UP",
    BTN_DPAD_DOWN: "BTN_DPAD_DOWN",
    BTN_DPAD_LEFT: "BTN_DPAD_LEFT",
    BTN_DPAD_RIGHT: "BTN_DPAD_RIGHT",
}


BTN_DISABLED = 0


def button_code_name(code: int) -> str:
    """Return a clean human-readable evdev key name for a gamepad button code."""
    if code == BTN_DISABLED:
        return "Disabled (Swallow)"
    if code < 0:
        return ""
    if ecodes is not None:
        raw = ecodes.BTN.get(code) or ecodes.KEY.get(code)
        if isinstance(raw, (list, tuple)) and raw:
            return str(raw[0])
        if isinstance(raw, str) and raw:
            return raw
    return _FALLBACK_BTN_NAMES.get(code, f"KEY_{code}")


@dataclass(frozen=True, slots=True)
class TelemetrySnapshot:
    """Immutable snapshot atomically swapped by the worker thread for the GUI."""

    raw_lx: float = 0.0
    raw_ly: float = 0.0
    out_lx: float = 0.0
    out_ly: float = 0.0
    raw_rx: float = 0.0
    raw_ry: float = 0.0
    out_rx: float = 0.0
    out_ry: float = 0.0
    polling_hz: float = 0.0
    latency_us: float = 0.0
    connected: bool = False
    grabbed: bool = False
    active: bool = True
    uinput_ready: bool = False
    device_name: str = ""
    error_message: str = ""
    timestamp_ns: int = 0
    stall_suppressed: bool = False
    macro_suppressed: bool = False
    raw_lt: int = 0
    out_lt: int = 0
    raw_rt: int = 0
    out_rt: int = 0
    peak_lr: float = 0.0
    peak_rr: float = 0.0
    active_buttons: tuple[int, ...] = ()
    hat_x: int = 0
    hat_y: int = 0


def _make_absinfo(value: int, min_val: int, max_val: int) -> Any:
    if AbsInfo is not None:
        return AbsInfo(value=value, min=min_val, max=max_val, fuzz=0, flat=0, resolution=0)
    return (value, min_val, max_val, 0, 0, 0)


def build_virtual_capabilities() -> dict[int, list[Any]]:
    """Return evdev capability map emulating a standard Xbox One S / XInput controller."""
    return {
        EV_KEY: list(VIRTUAL_BUTTON_CODES),
        EV_ABS: [
            (ABS_X, _make_absinfo(0, -32768, 32767)),
            (ABS_Y, _make_absinfo(0, -32768, 32767)),
            (ABS_RX, _make_absinfo(0, -32768, 32767)),
            (ABS_RY, _make_absinfo(0, -32768, 32767)),
            (ABS_Z, _make_absinfo(0, 0, 255)),
            (ABS_RZ, _make_absinfo(0, 0, 255)),
            (ABS_HAT0X, _make_absinfo(0, -1, 1)),
            (ABS_HAT0Y, _make_absinfo(0, -1, 1)),
        ],
    }


def normalize_axis_value(value: int, min_val: int, max_val: int) -> float:
    """Normalize a physical evdev stick axis into [-1.0, 1.0] without Y-inversion."""
    if max_val <= min_val:
        return 0.0
    if min_val < 0 < max_val:
        # Signed stick range such as [-32768, 32767]: keep 0 -> 0.0 exactly.
        if value >= 0:
            norm = value / float(max_val)
        else:
            norm = value / float(abs(min_val))
    else:
        # Unsigned stick range such as [0, 255]: center at mid-point (~128).
        center = 0.5 * (min_val + max_val)
        if min_val == 0 and max_val == 255:
            center = 128.0
        half = max(1.0, max_val - center if value >= center else center - min_val)
        norm = (value - center) / half

    if norm < -1.0:
        return -1.0
    if norm > 1.0:
        return 1.0
    return norm


def normalize_trigger_value(value: int, min_val: int, max_val: int) -> int:
    """Normalize a physical analog trigger axis into [0, 255]."""
    if max_val <= min_val:
        return 0
    ratio = (value - min_val) / float(max_val - min_val)
    if ratio <= 0.0:
        return 0
    if ratio >= 1.0:
        return 255
    return int(round(ratio * 255.0))


def denormalize_stick_axis(norm: float) -> int:
    """Convert normalized [-1.0, 1.0] stick coordinate to Xbox One S / XInput int16 range."""
    if norm <= -1.0:
        return -32768
    if norm >= 1.0:
        return 32767
    if norm >= 0.0:
        return int(round(norm * 32767.0))
    return int(round(norm * 32768.0))


def _extract_abs_range(info: Any) -> tuple[int, int]:
    if hasattr(info, "min") and hasattr(info, "max"):
        return int(info.min), int(info.max)
    if isinstance(info, (tuple, list)) and len(info) >= 3:
        return int(info[1]), int(info[2])
    return (-32768, 32767)


def _is_gamepad_device(dev: Any) -> tuple[bool, bool]:
    """Return (is_gamepad, has_right_stick) while rejecting our own virtual device and subdevices."""
    name = str(getattr(dev, "name", "") or "")
    if "hybristick" in name.lower():
        return (False, False)

    caps = dev.capabilities(verbose=False)
    key_codes = set(caps.get(EV_KEY, ()))
    abs_entries = caps.get(EV_ABS, ())
    abs_codes = {
        entry[0] if isinstance(entry, (tuple, list)) else entry
        for entry in abs_entries
    }

    has_gp_btn = any(btn in key_codes for btn in (BTN_SOUTH, BTN_GAMEPAD, BTN_JOYSTICK))
    has_left_stick = ABS_X in abs_codes and ABS_Y in abs_codes
    has_right_stick = ABS_RX in abs_codes and ABS_RY in abs_codes
    return (has_gp_btn and has_left_stick, has_right_stick)


def list_gamepads() -> list[GamepadInfo]:
    """Enumerate connected physical Linux gamepads, skipping HybriStick virtual outputs."""
    if not EVDEV_AVAILABLE or evdev is None:
        return []

    found: list[GamepadInfo] = []
    try:
        paths = list(evdev.list_devices())
    except OSError:
        return []

    for path in sorted(paths):
        dev = None
        try:
            dev = evdev.InputDevice(path)
            is_gp, has_rs = _is_gamepad_device(dev)
            if not is_gp:
                continue
            info = getattr(dev, "info", None)
            found.append(
                GamepadInfo(
                    path=str(path),
                    name=str(getattr(dev, "name", path)),
                    phys=str(getattr(dev, "phys", "")),
                    vendor=int(getattr(info, "vendor", 0)),
                    product=int(getattr(info, "product", 0)),
                    has_right_stick=has_rs,
                )
            )
        except OSError:
            continue
        finally:
            if dev is not None:
                try:
                    dev.close()
                except OSError:
                    pass
    return found


VIRTUAL_IDENTITIES: dict[str, tuple[str, int, int, int]] = {
    "xbox_one": ("HybriStick Virtual Xbox One Pad", 0x045E, 0x02EA, 0x0301),
    "xbox_360": ("HybriStick Virtual Xbox 360 Pad", 0x045E, 0x028E, 0x0114),
    "ds4": ("HybriStick Virtual DualShock 4", 0x054C, 0x09CC, 0x8111),
}


def _default_uinput_factory(identity: str = "xbox_one", name_suffix: str = "") -> Any:
    if not EVDEV_AVAILABLE or evdev is None:
        raise RuntimeError("python-evdev is not installed.")
    v_name, vid, pid, ver = VIRTUAL_IDENTITIES.get(identity, VIRTUAL_IDENTITIES["xbox_one"])
    if name_suffix:
        v_name = f"{v_name} {name_suffix}"
    return evdev.UInput(
        events=build_virtual_capabilities(),
        name=v_name,
        vendor=vid,
        product=pid,
        version=ver,
        bustype=BUS_USB,
    )


_GAMEPAD_BATTERY_PREFIXES = (
    "sony_controller_battery",
    "ps-controller-battery",
    "nintendo_switch_controller_battery",
    "xpadneo_battery",
    "xbox",
    "hid-",
    "gip",
)


def read_controller_battery(
    power_supply_root: Path = Path("/sys/class/power_supply"),
) -> tuple[int, str] | None:
    """Read wireless gamepad battery (percent, status) from Linux /sys/class/power_supply."""
    if not power_supply_root.is_dir():
        return None
    try:
        entries = sorted(power_supply_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return None

    for entry in entries:
        name_l = entry.name.lower()
        if name_l.startswith(("bat", "ac", "ucsi", "usb", "macsmc")):
            continue
        is_known = name_l.startswith(_GAMEPAD_BATTERY_PREFIXES)
        if not is_known:
            try:
                scope = (entry / "scope").read_text(encoding="utf-8", errors="ignore").strip().lower()
                if scope != "device":
                    continue
            except OSError:
                continue
        cap_file = entry / "capacity"
        if not cap_file.is_file():
            continue
        try:
            pct = int(cap_file.read_text(encoding="utf-8", errors="ignore").strip())
        except (OSError, ValueError):
            continue
        pct = max(0, min(100, pct))
        status = "Discharging"
        try:
            st_raw = (entry / "status").read_text(encoding="utf-8", errors="ignore").strip()
            if st_raw:
                status = st_raw
        except OSError:
            pass
        return (pct, status)
    return None


def _default_device_factory(path: str) -> Any:
    if not EVDEV_AVAILABLE or evdev is None:
        raise RuntimeError("python-evdev is not installed.")
    return evdev.InputDevice(path)


class InputWorker:
    """High-priority background thread translating physical evdev input into virtual Xbox One S / XInput output."""

    def __init__(
        self,
        initial_config: PipelineConfig | None = None,
        *,
        device_factory: Callable[[str], Any] | None = None,
        uinput_factory: Callable[[], Any] | None = None,
        exclusive_grab: bool = True,
        active: bool = True,
        on_button_event: Callable[[str, bool], None] | None = None,
    ) -> None:
        self._config: PipelineConfig = (
            initial_config
            if initial_config is not None
            else PipelineConfig.build(StickConfig(), StickConfig(), False)
        )
        self._device_factory = device_factory or _default_device_factory
        self._uinput_factory = uinput_factory or _default_uinput_factory
        self._on_button_event: Callable[[str, bool], None] | None = on_button_event

        self._lock = threading.Lock()
        self._uinput_write_lock = threading.Lock()
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._desired_device_path: str | None = None
        self._device_dirty = False
        self._state_dirty = True
        self._active = bool(active)
        self._exclusive_grab = bool(exclusive_grab)
        self._virtual_identity: str = "xbox_one"
        self._virtual_name_suffix: str = ""
        self._custom_uinput_factory = uinput_factory is not None
        self._chord_callback: Callable[[Any], None] | None = None
        self._gamepad_macro_stick: tuple[float, float] | None = None
        self._gamepad_macro_stop = threading.Event()

        self._device: Any = None
        self._device_path: str = ""
        self._device_name: str = ""
        self._grabbed: bool = False
        self._uinput: Any = None
        self._uinput_error: str = ""
        self._device_error: str = ""

        self._axis_ranges: dict[int, tuple[int, int]] = {}
        # Fast precomputed axis normalization tuples: (min, max, center, pos_inv, neg_inv)
        self._lx_norm: tuple[float, float, float] = (0.0, 1.0 / 32767.0, 1.0 / 32768.0)
        self._ly_norm: tuple[float, float, float] = (0.0, 1.0 / 32767.0, 1.0 / 32768.0)
        self._rx_norm: tuple[float, float, float] = (0.0, 1.0 / 32767.0, 1.0 / 32768.0)
        self._ry_norm: tuple[float, float, float] = (0.0, 1.0 / 32767.0, 1.0 / 32768.0)
        self._lt_range: tuple[int, int] = (0, 255)
        self._rt_range: tuple[int, int] = (0, 255)
        self._has_analog_lt = False
        self._has_analog_rt = False
        self._dpad_state: dict[int, int] = {
            BTN_DPAD_LEFT: 0,
            BTN_DPAD_RIGHT: 0,
            BTN_DPAD_UP: 0,
            BTN_DPAD_DOWN: 0,
        }
        self._prev_hat_x: int = 0
        self._prev_hat_y: int = 0

        self._left_proc = StickProcessor()
        self._right_proc = StickProcessor()
        self._raw_lx = 0.0
        self._raw_ly = 0.0
        self._raw_rx = 0.0
        self._raw_ry = 0.0
        self._out_lx = 0.0
        self._out_ly = 0.0
        self._out_rx = 0.0
        self._out_ry = 0.0
        self._raw_lt = 0
        self._out_lt = 0
        self._raw_rt = 0
        self._out_rt = 0
        self._peak_lr = 0.0
        self._peak_rr = 0.0
        self._last_syn_ns = 0
        self._last_latency_us = 0.0
        self._packet_times: deque[int] = deque(maxlen=256)
        self._released = False

        # Stall Bind Y-Axis Suppressor runtime state (high-precision perf_counter).
        self._stall_until_s: float = 0.0
        self._stall_btn_held: bool = False
        self._stall_active_prev: bool = False
        self._capturing_button: bool = False
        self._captured_button: tuple[int, str] | None = None

        # Macro controller-parity hooks (neutralize Left Stick & swallow macro hotkey buttons).
        self._on_should_swallow: Callable[[str], bool] | None = None
        self._on_should_pre_suppress: Callable[[str], bool] | None = None
        self._macro_stick_suppressed: bool = False
        self._macro_suppress_prev: bool = False
        self._swallowed_buttons: set[int] = set()
        self._pressed_buttons: set[int] = set()
        self._swallowed_hat_x: bool = False
        self._swallowed_hat_y: bool = False
        self._lt_macro_pressed: bool = False
        self._rt_macro_pressed: bool = False

        self._snapshot = TelemetrySnapshot(
            active=self._active,
            timestamp_ns=time.monotonic_ns(),
        )

    def set_button_callback(self, callback: Callable[[str, bool], None] | None) -> None:
        """Attach or replace the macro engine gamepad button transition callback."""
        self._on_button_event = callback

    def set_macro_hooks(
        self,
        *,
        should_swallow: Callable[[str], bool] | None = None,
        should_pre_suppress: Callable[[str], bool] | None = None,
    ) -> None:
        """Attach fast O(1) MacroEngine predicates for button swallowing and pre-SYN stick zeroing."""
        self._on_should_swallow = should_swallow
        self._on_should_pre_suppress = should_pre_suppress

    def set_macro_stick_suppress(self, suppressed: bool) -> None:
        """Enable or release macro-driven Left Stick neutralization and wake the worker immediately."""
        want = bool(suppressed)
        if want == self._macro_stick_suppressed:
            return
        self._macro_stick_suppressed = want
        self._wake()

    def get_left_stick_x(self) -> float:
        """Return latest normalized raw left-stick X coordinate (for conditional macros)."""
        return self._raw_lx

    def reset_peak_reach(self) -> None:
        """Reset recorded peak physical stick reach radii."""
        self._peak_lr = 0.0
        self._peak_rr = 0.0
        self._wake()

    def _wake(self) -> None:
        try:
            os.write(self._wake_w, b"\x01")
        except OSError:
            pass

    def _drain_wake(self) -> None:
        try:
            while os.read(self._wake_r, 64):
                pass
        except OSError:
            pass

    def get_snapshot(self) -> TelemetrySnapshot:
        """Lock-free read of the latest telemetry snapshot."""
        return self._snapshot

    def set_config(self, pipeline_config: PipelineConfig) -> None:
        """Lock-free atomic swap of the active PipelineConfig."""
        self._config = pipeline_config
        self._wake()

    def start_button_capture(self) -> None:
        """Arm one-shot listener for the next physical gamepad button press."""
        self._captured_button = None
        self._capturing_button = True
        self._wake()

    def cancel_button_capture(self) -> None:
        """Cancel active button capture listener."""
        self._capturing_button = False
        self._captured_button = None

    def poll_captured_button(self) -> tuple[int, str] | None:
        """Return and clear the captured (evdev_code, name) tuple, if ready."""
        result = self._captured_button
        if result is not None:
            self._captured_button = None
            return result
        return None

    def set_device(self, path: str | None) -> None:
        """Select the physical /dev/input/event* path to read from."""
        clean = str(path).strip() if path else None
        with self._lock:
            self._desired_device_path = clean or None
            self._device_dirty = True
            self._state_dirty = True
        self._wake()

    def pulse_rumble(self, duration_ms: int = 55, strength: int = 0x5500) -> bool:
        """Send a brief, non-blocking force-feedback haptic pulse to the physical controller."""
        dev = self._device
        if dev is None or ecodes is None:
            return False
        try:
            from evdev import ff
        except Exception:
            return False
        caps = dev.capabilities() if hasattr(dev, "capabilities") else {}
        if ecodes.EV_FF not in caps:
            return False
        dur = max(20, min(250, int(duration_ms)))
        mag = max(0x1000, min(0xFFFF, int(strength)))

        def _do_pulse() -> None:
            eff_id = -1
            try:
                rumble = ff.Rumble(strong_magnitude=mag, weak_magnitude=mag)
                effect = ff.Effect(
                    ecodes.FF_RUMBLE,
                    -1,
                    0,
                    ff.Trigger(0, 0),
                    ff.Replay(dur, 0),
                    ff.EffectType(ff_rumble_effect=rumble),
                )
                eff_id = dev.upload_effect(effect)
                dev.write(ecodes.EV_FF, eff_id, 1)
                time.sleep((dur + 30) * 0.001)
            except Exception:
                pass
            finally:
                if eff_id >= 0:
                    try:
                        dev.erase_effect(eff_id)
                    except Exception:
                        pass

        threading.Thread(target=_do_pulse, name="HybriStickRumblePulse", daemon=True).start()
        return True

    def set_chord_callback(self, callback: Callable[[Any], None] | None) -> None:
        self._chord_callback = callback

    def set_virtual_identity(self, identity: str, name_suffix: str = "") -> None:
        """Switch virtual uinput controller identity (xbox_one | xbox_360 | ds4)."""
        key = identity if identity in VIRTUAL_IDENTITIES else "xbox_one"
        with self._lock:
            changed = key != self._virtual_identity or name_suffix != self._virtual_name_suffix
            self._virtual_identity = key
            self._virtual_name_suffix = name_suffix
            if changed:
                self._close_uinput_locked()
                self._state_dirty = True
        self._wake()

    def run_native_gamepad_macro(self, steps: list[dict[str, Any]]) -> None:
        """Execute a native virtual gamepad macro (analog stick + buttons) directly on uinput (E1)."""
        self._gamepad_macro_stop.set()
        self._gamepad_macro_stop = threading.Event()
        stop_ev = self._gamepad_macro_stop

        def _runner() -> None:
            pressed_codes: set[int] = set()
            try:
                for step in steps:
                    if stop_ev.is_set():
                        break
                    stype = str(step.get("type", "")).lower()
                    if stype == "delay":
                        ms = max(0.0, float(step.get("ms", 0.0)))
                        if ms > 0.0:
                            stop_ev.wait(ms * 0.001)
                    elif stype == "stick":
                        lx = max(-1.0, min(1.0, float(step.get("x", 0.0))))
                        ly = max(-1.0, min(1.0, float(step.get("y", 0.0))))
                        self._gamepad_macro_stick = (lx, ly)
                        with self._uinput_write_lock:
                            ui = self._uinput
                            if ui is not None:
                                try:
                                    ui.write(EV_ABS, ABS_X, denormalize_stick_axis(lx))
                                    ui.write(EV_ABS, ABS_Y, denormalize_stick_axis(ly))
                                    ui.syn()
                                except OSError:
                                    pass
                    elif stype == "stick_release":
                        self._gamepad_macro_stick = None
                        self._wake()
                    elif stype == "btn_press":
                        code = int(step.get("code", 0))
                        if code > 0:
                            pressed_codes.add(code)
                            with self._uinput_write_lock:
                                ui = self._uinput
                                if ui is not None:
                                    try:
                                        ui.write(EV_KEY, code, 1)
                                        ui.syn()
                                    except OSError:
                                        pass
                    elif stype == "btn_release":
                        code = int(step.get("code", 0))
                        if code > 0:
                            pressed_codes.discard(code)
                            with self._uinput_write_lock:
                                ui = self._uinput
                                if ui is not None:
                                    try:
                                        ui.write(EV_KEY, code, 0)
                                        ui.syn()
                                    except OSError:
                                        pass
            finally:
                self._gamepad_macro_stick = None
                with self._uinput_write_lock:
                    ui = self._uinput
                    if ui is not None:
                        for code in list(pressed_codes):
                            try:
                                ui.write(EV_KEY, code, 0)
                            except Exception:
                                pass
                        try:
                            ui.syn()
                        except Exception:
                            pass
                self._wake()

        threading.Thread(target=_runner, name="HybriStickGamepadMacro", daemon=True).start()

    def set_active(self, active: bool) -> None:
        """Enable or pause virtual processing (ungrabbing physical device when paused)."""
        with self._lock:
            self._active = bool(active)
            self._state_dirty = True
        self._wake()

    def set_exclusive_grab(self, grab: bool) -> None:
        """Toggle EVIOCGRAB exclusivity on the connected physical controller."""
        with self._lock:
            self._exclusive_grab = bool(grab)
            self._state_dirty = True
        self._wake()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the dedicated background polling thread."""
        if self.is_running():
            return
        self._stop_event.clear()
        self._released = False
        self._thread = threading.Thread(
            target=self._run_loop,
            name="hybristick-input",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Signal the worker thread to exit, wait for it, and release all device handles."""
        self._stop_event.set()
        self._wake()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._thread = None
        self.release_all()

    def release_all(self) -> None:
        """Idempotent cleanup: ungrab physical device, close handles, close wake pipe."""
        with self._lock:
            self._ungrab_locked()
            self._close_device_locked()
            self._close_uinput_locked()
            if not self._released:
                self._released = True
                self._publish_snapshot(error_message="")

    def close_fds(self) -> None:
        """Close internal self-pipe descriptors on final interpreter teardown."""
        self.release_all()
        for fd in (self._wake_r, self._wake_w):
            try:
                os.close(fd)
            except OSError:
                pass

    def _ensure_uinput_locked(self) -> None:
        if self._uinput is not None:
            return
        try:
            if self._custom_uinput_factory:
                self._uinput = self._uinput_factory()
            else:
                self._uinput = _default_uinput_factory(self._virtual_identity, self._virtual_name_suffix)
            self._uinput_error = ""
        except PermissionError:
            self._uinput = None
            self._uinput_error = (
                "No write access to /dev/uinput. Run ./install.sh and re-log in to join the 'input' group."
            )
        except FileNotFoundError:
            self._uinput = None
            self._uinput_error = (
                "/dev/uinput not found. Load it with 'sudo modprobe uinput' or run ./install.sh."
            )
        except Exception as exc:
            self._uinput = None
            self._uinput_error = f"Virtual controller unavailable: {exc}"

    def _close_uinput_locked(self) -> None:
        with self._uinput_write_lock:
            ui = self._uinput
            self._uinput = None
            if ui is not None:
                try:
                    ui.close()
                except Exception:
                    pass

    def _grab_locked(self) -> None:
        if self._device is None or self._grabbed:
            return
        try:
            self._device.grab()
            self._grabbed = True
        except OSError as exc:
            self._grabbed = False
            self._uinput_error = f"Failed to grab controller (EVIOCGRAB): {exc}"

    def _ungrab_locked(self) -> None:
        if self._device is None or not self._grabbed:
            return
        try:
            self._device.ungrab()
        except OSError:
            pass
        finally:
            self._grabbed = False

    def _close_device_locked(self) -> None:
        dev = self._device
        self._device = None
        self._device_path = ""
        self._device_name = ""
        self._grabbed = False
        self._axis_ranges.clear()
        self._has_analog_lt = False
        self._has_analog_rt = False
        self._left_proc.reset()
        self._right_proc.reset()
        self._packet_times.clear()
        self._raw_lx = self._raw_ly = self._raw_rx = self._raw_ry = 0.0
        self._out_lx = self._out_ly = self._out_rx = self._out_ry = 0.0
        self._raw_lt = self._out_lt = self._raw_rt = self._out_rt = 0
        self._peak_lr = self._peak_rr = 0.0
        self._last_latency_us = 0.0
        self._stall_until_s = 0.0
        self._stall_btn_held = False
        self._stall_active_prev = False
        self._macro_stick_suppressed = False
        self._macro_suppress_prev = False
        self._swallowed_buttons.clear()
        self._pressed_buttons.clear()
        self._swallowed_hat_x = False
        self._swallowed_hat_y = False
        self._lt_macro_pressed = False
        self._rt_macro_pressed = False
        self._prev_hat_x = 0
        self._prev_hat_y = 0
        for key in self._dpad_state:
            self._dpad_state[key] = 0
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass

    def _open_device_locked(self, path: str) -> str:
        self._ungrab_locked()
        self._close_device_locked()
        try:
            dev = self._device_factory(path)
        except PermissionError:
            return f"Permission denied opening {path}. Join the 'input' group via ./install.sh."
        except OSError as exc:
            return f"Failed to open {path}: {exc}"

        self._device = dev
        self._device_path = path
        self._device_name = str(getattr(dev, "name", path))
        self._axis_ranges.clear()

        try:
            caps_abs = dev.capabilities(absinfo=True).get(EV_ABS, [])
            for entry in caps_abs:
                if isinstance(entry, (tuple, list)) and len(entry) == 2:
                    code, info = entry
                    self._axis_ranges[int(code)] = _extract_abs_range(info)
        except Exception:
            pass

        self._has_analog_lt = ABS_Z in self._axis_ranges or ABS_BRAKE in self._axis_ranges
        self._has_analog_rt = ABS_RZ in self._axis_ranges or ABS_GAS in self._axis_ranges

        # Precompute reciprocal scale factors for stick axes (zero dict lookup / division on hot path).
        def _build_norm(code: int) -> tuple[float, float, float]:
            mn, mx = self._axis_ranges.get(code, (-32768, 32767))
            if mx <= mn:
                return (0.0, 0.0, 0.0)
            if mn < 0 < mx:
                return (0.0, 1.0 / float(mx), 1.0 / float(abs(mn)))
            center = 128.0 if (mn == 0 and mx == 255) else 0.5 * (mn + mx)
            pos_half = max(1.0, mx - center)
            neg_half = max(1.0, center - mn)
            return (center, 1.0 / pos_half, 1.0 / neg_half)

        self._lx_norm = _build_norm(ABS_X)
        self._ly_norm = _build_norm(ABS_Y)
        self._rx_norm = _build_norm(ABS_RX)
        self._ry_norm = _build_norm(ABS_RY)
        self._lt_range = self._axis_ranges.get(
            ABS_Z, self._axis_ranges.get(ABS_BRAKE, (0, 255))
        )
        self._rt_range = self._axis_ranges.get(
            ABS_RZ, self._axis_ranges.get(ABS_GAS, (0, 255))
        )

        # Seed initial stick coordinates if device supports absinfo.
        for code in STICK_AXES:
            if code in self._axis_ranges:
                try:
                    cur = dev.absinfo(code)
                    mn, mx = self._axis_ranges[code]
                    norm = normalize_axis_value(int(cur.value), mn, mx)
                    if code == ABS_X:
                        self._raw_lx = norm
                    elif code == ABS_Y:
                        self._raw_ly = norm
                    elif code == ABS_RX:
                        self._raw_rx = norm
                    elif code == ABS_RY:
                        self._raw_ry = norm
                except Exception:
                    pass

        return ""

    def _sync_state(self, selector: selectors.BaseSelector) -> str:
        """Apply pending device, active, and grab transitions safely."""
        with self._lock:
            desired_path = self._desired_device_path
            dirty = self._device_dirty
            self._device_dirty = False
            self._state_dirty = False
            active = self._active
            want_grab = self._exclusive_grab and active
            err = ""

            if dirty or (desired_path and desired_path != self._device_path) or (
                not desired_path and self._device is not None
            ):
                self._device_error = ""
                if self._device is not None:
                    try:
                        selector.unregister(self._device.fd)
                    except Exception:
                        pass
                self._ungrab_locked()
                self._close_device_locked()
                if desired_path:
                    err = self._open_device_locked(desired_path)
                    if err:
                        self._device_error = err
                    elif self._device is not None:
                        try:
                            selector.register(self._device.fd, selectors.EVENT_READ, data="device")
                        except Exception as exc:
                            self._device_error = f"Failed to poll device fd: {exc}"
                            self._close_device_locked()

            if active and self._device is not None:
                self._ensure_uinput_locked()
            if want_grab and self._device is not None and self._uinput is not None:
                self._grab_locked()
            elif self._grabbed and (not want_grab or self._uinput is None):
                self._ungrab_locked()

            final_err = self._device_error or self._uinput_error
            self._publish_snapshot(error_message=final_err)
            return final_err

    def _compute_polling_hz(self, now_ns: int) -> float:
        cutoff = now_ns - 500_000_000
        while self._packet_times and self._packet_times[0] < cutoff:
            self._packet_times.popleft()
        count = len(self._packet_times)
        if count < 2:
            return 0.0
        span_s = (self._packet_times[-1] - self._packet_times[0]) / 1_000_000_000.0
        if span_s <= 1e-6:
            return 0.0
        return (count - 1) / span_s

    def _is_stall_suppressed(self, cfg: PipelineConfig) -> bool:
        stall = cfg.stall_suppressor
        if not stall.enabled or stall.button_code < 0:
            return False
        if stall.active_while_held and self._stall_btn_held:
            return True
        return time.perf_counter() < self._stall_until_s

    def _publish_snapshot(self, error_message: str = "") -> None:
        now_ns = time.monotonic_ns()
        hz = self._compute_polling_hz(now_ns) if self._device is not None else 0.0
        suppressed = self._is_stall_suppressed(self._config) if self._device is not None else False
        self._snapshot = TelemetrySnapshot(
            raw_lx=self._raw_lx,
            raw_ly=self._raw_ly,
            out_lx=self._out_lx,
            out_ly=self._out_ly,
            raw_rx=self._raw_rx,
            raw_ry=self._raw_ry,
            out_rx=self._out_rx,
            out_ry=self._out_ry,
            polling_hz=hz,
            latency_us=self._last_latency_us,
            connected=self._device is not None,
            grabbed=self._grabbed,
            active=self._active,
            uinput_ready=self._uinput is not None,
            device_name=self._device_name,
            error_message=error_message,
            timestamp_ns=now_ns,
            stall_suppressed=suppressed,
            macro_suppressed=self._macro_stick_suppressed if self._device is not None else False,
            raw_lt=self._raw_lt,
            out_lt=self._out_lt,
            raw_rt=self._raw_rt,
            out_rt=self._out_rt,
            peak_lr=self._peak_lr,
            peak_rr=self._peak_rr,
            active_buttons=tuple(sorted(self._pressed_buttons)) if self._device is not None else (),
            hat_x=self._prev_hat_x if self._device is not None else 0,
            hat_y=self._prev_hat_y if self._device is not None else 0,
        )

    def _emit_sticks(
        self,
        cfg: PipelineConfig,
        dt_s: float,
        emit_left: bool,
        emit_right: bool,
        should_write_uinput: bool,
        t_start_ns: int,
    ) -> None:
        ui = self._uinput if should_write_uinput else None

        if emit_left:
            gm_stick = self._gamepad_macro_stick
            if gm_stick is not None:
                olx, oly = gm_stick
            else:
                use_shift = (
                    cfg.mode_shift.enabled
                    and cfg.mode_shift.trigger_code >= 0
                    and cfg.mode_shift.trigger_code in self._pressed_buttons
                    and bool(cfg.shift_left_lut)
                )
                l_cfg = cfg.mode_shift.left_stick if use_shift else cfg.left
                l_lut = cfg.shift_left_lut if use_shift else cfg.left_lut
                olx, oly = self._left_proc.process(
                    self._raw_lx, self._raw_ly, l_cfg, l_lut, dt_s
                )
                stall_now = self._is_stall_suppressed(cfg)
                self._stall_active_prev = stall_now
                macro_now = self._macro_stick_suppressed
                self._macro_suppress_prev = macro_now
                if macro_now:
                    olx = 0.0
                    oly = 0.0
                elif stall_now:
                    oly = 0.0
                    if cfg.stall_suppressor.mode == "xy":
                        olx = 0.0
            self._out_lx = olx
            self._out_ly = oly
            if ui is not None:
                ui.write(EV_ABS, ABS_RX if cfg.swap_sticks else ABS_X, denormalize_stick_axis(olx))
                ui.write(EV_ABS, ABS_RY if cfg.swap_sticks else ABS_Y, denormalize_stick_axis(oly))

        if emit_right:
            if cfg.right_stick_enabled:
                orx, ory = self._right_proc.process(
                    self._raw_rx, self._raw_ry, cfg.right, cfg.right_lut, dt_s
                )
            else:
                self._right_proc.reset()
                orx, ory = self._raw_rx, self._raw_ry
            self._out_rx = orx
            self._out_ry = ory
            if ui is not None:
                ui.write(EV_ABS, ABS_X if cfg.swap_sticks else ABS_RX, denormalize_stick_axis(orx))
                ui.write(EV_ABS, ABS_Y if cfg.swap_sticks else ABS_RY, denormalize_stick_axis(ory))

        if ui is not None:
            ui.syn()

        self._last_latency_us = (time.perf_counter_ns() - t_start_ns) / 1000.0

    @staticmethod
    def _fast_norm(value: int, norm_params: tuple[float, float, float]) -> float:
        center, pos_inv, neg_inv = norm_params
        delta = value - center
        v = delta * pos_inv if delta >= 0.0 else delta * neg_inv
        if v < -1.0:
            return -1.0
        if v > 1.0:
            return 1.0
        return v

    def _flush_macro_events(self, pending: list[tuple[str, bool]]) -> None:
        if not pending:
            return
        cb = self._on_button_event
        if cb is not None:
            for tok, pressed in pending:
                try:
                    cb(tok, pressed)
                except Exception:
                    pass
        pending.clear()

    def _process_events(self, events: list[Any]) -> None:
        cfg = self._config
        stall = cfg.stall_suppressor
        active = self._active
        write_ui = active and (self._uinput is not None)
        ui = self._uinput if write_ui else None
        has_macro_cb = self._on_button_event is not None

        lx_norm = self._lx_norm
        ly_norm = self._ly_norm
        rx_norm = self._rx_norm
        ry_norm = self._ry_norm
        fast_norm = self._fast_norm

        left_dirty = False
        right_dirty = False
        other_dirty = False
        pending_macro_events: list[tuple[str, bool]] = []
        t_packet_start = time.perf_counter_ns()

        for ev in events:
            ev_type = ev.type
            ev_code = ev.code
            ev_val = ev.value

            if ev_type == EV_ABS:
                if ev_code == ABS_X:
                    self._raw_lx = fast_norm(ev_val, lx_norm)
                    r_cur = (self._raw_lx * self._raw_lx + self._raw_ly * self._raw_ly) ** 0.5
                    if r_cur > self._peak_lr:
                        self._peak_lr = r_cur
                    left_dirty = True
                elif ev_code == ABS_Y:
                    self._raw_ly = fast_norm(ev_val, ly_norm)
                    r_cur = (self._raw_lx * self._raw_lx + self._raw_ly * self._raw_ly) ** 0.5
                    if r_cur > self._peak_lr:
                        self._peak_lr = r_cur
                    left_dirty = True
                elif ev_code == ABS_RX:
                    self._raw_rx = fast_norm(ev_val, rx_norm)
                    r_cur = (self._raw_rx * self._raw_rx + self._raw_ry * self._raw_ry) ** 0.5
                    if r_cur > self._peak_rr:
                        self._peak_rr = r_cur
                    right_dirty = True
                elif ev_code == ABS_RY:
                    self._raw_ry = fast_norm(ev_val, ry_norm)
                    r_cur = (self._raw_rx * self._raw_rx + self._raw_ry * self._raw_ry) ** 0.5
                    if r_cur > self._peak_rr:
                        self._peak_rr = r_cur
                    right_dirty = True
                elif ev_code in (ABS_Z, ABS_BRAKE):
                    mn, mx = self._lt_range if ev_code == ABS_Z else self._axis_ranges.get(ev_code, (0, 255))
                    raw_t = normalize_trigger_value(ev_val, mn, mx)
                    out_t = process_trigger_value(raw_t, cfg.lt_trigger)
                    self._raw_lt = raw_t
                    self._out_lt = out_t
                    if has_macro_cb:
                        if not self._lt_macro_pressed and out_t >= 96:
                            self._lt_macro_pressed = True
                            pending_macro_events.append(("gamepad_lt", True))
                            if self._on_should_pre_suppress is not None and self._on_should_pre_suppress("gamepad_lt"):
                                self._macro_stick_suppressed = True
                                left_dirty = True
                        elif self._lt_macro_pressed and out_t <= 48:
                            self._lt_macro_pressed = False
                            pending_macro_events.append(("gamepad_lt", False))
                    if ui is not None:
                        ui.write(EV_ABS, ABS_Z, out_t)
                    other_dirty = True
                elif ev_code in (ABS_RZ, ABS_GAS):
                    mn, mx = self._rt_range if ev_code == ABS_RZ else self._axis_ranges.get(ev_code, (0, 255))
                    raw_t = normalize_trigger_value(ev_val, mn, mx)
                    out_t = process_trigger_value(raw_t, cfg.rt_trigger)
                    self._raw_rt = raw_t
                    self._out_rt = out_t
                    if has_macro_cb:
                        if not self._rt_macro_pressed and out_t >= 96:
                            self._rt_macro_pressed = True
                            pending_macro_events.append(("gamepad_rt", True))
                            if self._on_should_pre_suppress is not None and self._on_should_pre_suppress("gamepad_rt"):
                                self._macro_stick_suppressed = True
                                left_dirty = True
                        elif self._rt_macro_pressed and out_t <= 48:
                            self._rt_macro_pressed = False
                            pending_macro_events.append(("gamepad_rt", False))
                    if ui is not None:
                        ui.write(EV_ABS, ABS_RZ, out_t)
                    other_dirty = True
                elif ev_code in (ABS_HAT0X, ABS_HAT0Y):
                    hat_v = -1 if ev_val < 0 else (1 if ev_val > 0 else 0)
                    swallow_hat = False
                    if ev_code == ABS_HAT0X:
                        prev = self._prev_hat_x
                        self._prev_hat_x = hat_v
                    else:
                        prev = self._prev_hat_y
                        self._prev_hat_y = hat_v
                    if has_macro_cb:
                        sw_fn = self._on_should_swallow
                        pre_fn = self._on_should_pre_suppress
                        if ev_code == ABS_HAT0X:
                            if prev != hat_v:
                                if prev == -1:
                                    pending_macro_events.append(("gamepad_dpad_left", False))
                                elif prev == 1:
                                    pending_macro_events.append(("gamepad_dpad_right", False))
                                if hat_v == -1:
                                    tok_hat = "gamepad_dpad_left"
                                    pending_macro_events.append((tok_hat, True))
                                    if pre_fn is not None and pre_fn(tok_hat):
                                        self._macro_stick_suppressed = True
                                        left_dirty = True
                                    if sw_fn is not None and sw_fn(tok_hat):
                                        self._swallowed_hat_x = True
                                        swallow_hat = True
                                elif hat_v == 1:
                                    tok_hat = "gamepad_dpad_right"
                                    pending_macro_events.append((tok_hat, True))
                                    if pre_fn is not None and pre_fn(tok_hat):
                                        self._macro_stick_suppressed = True
                                        left_dirty = True
                                    if sw_fn is not None and sw_fn(tok_hat):
                                        self._swallowed_hat_x = True
                                        swallow_hat = True
                                elif self._swallowed_hat_x:
                                    self._swallowed_hat_x = False
                                    swallow_hat = True
                        else:
                            if prev != hat_v:
                                if prev == -1:
                                    pending_macro_events.append(("gamepad_dpad_up", False))
                                elif prev == 1:
                                    pending_macro_events.append(("gamepad_dpad_down", False))
                                if hat_v == -1:
                                    tok_hat = "gamepad_dpad_up"
                                    pending_macro_events.append((tok_hat, True))
                                    if pre_fn is not None and pre_fn(tok_hat):
                                        self._macro_stick_suppressed = True
                                        left_dirty = True
                                    if sw_fn is not None and sw_fn(tok_hat):
                                        self._swallowed_hat_y = True
                                        swallow_hat = True
                                elif hat_v == 1:
                                    tok_hat = "gamepad_dpad_down"
                                    pending_macro_events.append((tok_hat, True))
                                    if pre_fn is not None and pre_fn(tok_hat):
                                        self._macro_stick_suppressed = True
                                        left_dirty = True
                                    if sw_fn is not None and sw_fn(tok_hat):
                                        self._swallowed_hat_y = True
                                        swallow_hat = True
                                elif self._swallowed_hat_y:
                                    self._swallowed_hat_y = False
                                    swallow_hat = True
                    if not swallow_hat:
                        if ui is not None:
                            ui.write(EV_ABS, ev_code, hat_v)
                        other_dirty = True

            elif ev_type == EV_KEY:
                if ev_val == 1:
                    self._pressed_buttons.add(ev_code)
                elif ev_val == 0:
                    self._pressed_buttons.discard(ev_code)

                # One-shot capture listener for "Click to Bind Gamepad Button...".
                if self._capturing_button and ev_val == 1:
                    self._captured_button = (ev_code, button_code_name(ev_code))
                    self._capturing_button = False

                swallow = False

                # Queue physical gamepad button transitions (ignore repeat=2) for post-SYN dispatch
                # so virtual controller uinput writes are never delayed by macro engine logic.
                if has_macro_cb and (ev_val == 0 or ev_val == 1) and _ECODE_TO_TOKEN is not None:
                    tok = _ECODE_TO_TOKEN(ev_code)
                    if tok:
                        pending_macro_events.append((tok, ev_val == 1))
                        if ev_val == 1:
                            pre_fn = self._on_should_pre_suppress
                            if pre_fn is not None and pre_fn(tok):
                                self._macro_stick_suppressed = True
                                left_dirty = True
                            sw_fn = self._on_should_swallow
                            if sw_fn is not None and sw_fn(tok):
                                self._swallowed_buttons.add(ev_code)
                                swallow = True
                        elif ev_code in self._swallowed_buttons:
                            self._swallowed_buttons.discard(ev_code)
                            swallow = True

                if stall.enabled and stall.button_code >= 0 and ev_code == stall.button_code:
                    if ev_val == 1:
                        self._stall_btn_held = True
                        self._stall_until_s = time.perf_counter() + stall.duration_ms * 0.001
                        left_dirty = True
                    elif ev_val == 0:
                        self._stall_btn_held = False
                        left_dirty = True
                    swallow = swallow or stall.swallow_button

                if cfg.mode_shift.enabled and ev_code == cfg.mode_shift.trigger_code:
                    left_dirty = True

                if ev_val == 1 and cfg.button_chords:
                    for chord in cfg.button_chords:
                        if ev_code in (chord.btn_a, chord.btn_b) and (
                            chord.btn_a in self._pressed_buttons and chord.btn_b in self._pressed_buttons
                        ):
                            if chord.action_type == "button":
                                try:
                                    vbtn = int(chord.action_value)
                                except (TypeError, ValueError):
                                    vbtn = 0
                                if vbtn > 0 and ui is not None:
                                    ui.write(EV_KEY, vbtn, 1)
                                    ui.write(EV_KEY, vbtn, 0)
                                    other_dirty = True
                            elif self._chord_callback is not None:
                                try:
                                    self._chord_callback(chord)
                                except Exception:
                                    pass

                if swallow:
                    continue

                if ev_code in PASSTHROUGH_BUTTON_SET:
                    out_code = cfg._remap_dict.get(ev_code, ev_code) if cfg._remap_dict else ev_code
                    if out_code <= 0:
                        continue
                    if ui is not None:
                        ui.write(EV_KEY, out_code, 1 if ev_val else 0)
                    other_dirty = True
                elif ev_code in DPAD_BUTTON_CODES:
                    self._dpad_state[ev_code] = 1 if ev_val else 0
                    if ui is not None:
                        if ev_code in (BTN_DPAD_LEFT, BTN_DPAD_RIGHT):
                            hat_x = self._dpad_state[BTN_DPAD_RIGHT] - self._dpad_state[BTN_DPAD_LEFT]
                            ui.write(EV_ABS, ABS_HAT0X, hat_x)
                        else:
                            hat_y = self._dpad_state[BTN_DPAD_DOWN] - self._dpad_state[BTN_DPAD_UP]
                            ui.write(EV_ABS, ABS_HAT0Y, hat_y)
                    other_dirty = True
                elif ev_code == BTN_TL2 and not self._has_analog_lt:
                    if ui is not None:
                        ui.write(EV_ABS, ABS_Z, 255 if ev_val else 0)
                    other_dirty = True
                elif ev_code == BTN_TR2 and not self._has_analog_rt:
                    if ui is not None:
                        ui.write(EV_ABS, ABS_RZ, 255 if ev_val else 0)
                    other_dirty = True

            elif ev_type == EV_SYN and ev_code == SYN_REPORT:
                now_ns = time.monotonic_ns()
                if self._last_syn_ns == 0:
                    dt_s = 0.002
                else:
                    dt_s = (now_ns - self._last_syn_ns) * 1e-9
                self._last_syn_ns = now_ns
                self._packet_times.append(now_ns)

                if left_dirty or right_dirty:
                    self._emit_sticks(
                        cfg=cfg,
                        dt_s=dt_s,
                        emit_left=left_dirty,
                        emit_right=right_dirty,
                        should_write_uinput=write_ui,
                        t_start_ns=t_packet_start,
                    )
                elif other_dirty and ui is not None:
                    ui.syn()
                    self._last_latency_us = (time.perf_counter_ns() - t_packet_start) * 0.001

                if pending_macro_events:
                    self._publish_snapshot(error_message=self._uinput_error)
                    self._flush_macro_events(pending_macro_events)

                left_dirty = False
                right_dirty = False
                other_dirty = False
                t_packet_start = time.perf_counter_ns()

        # If a batch arrived without a trailing SYN_REPORT, still keep telemetry fresh.
        if left_dirty or right_dirty:
            now_ns = time.monotonic_ns()
            dt_s = 0.002 if self._last_syn_ns == 0 else (now_ns - self._last_syn_ns) * 1e-9
            self._last_syn_ns = now_ns
            self._emit_sticks(
                cfg=cfg,
                dt_s=dt_s,
                emit_left=left_dirty,
                emit_right=right_dirty,
                should_write_uinput=write_ui,
                t_start_ns=t_packet_start,
            )
        elif other_dirty and ui is not None:
            ui.syn()

        if pending_macro_events:
            self._flush_macro_events(pending_macro_events)

        self._publish_snapshot(error_message=self._uinput_error)

    def _run_loop(self) -> None:
        # Request slightly higher scheduling priority when permitted.
        try:
            os.nice(-5)
        except OSError:
            pass

        selector = selectors.DefaultSelector()
        err = ""
        try:
            selector.register(self._wake_r, selectors.EVENT_READ, data="wake")
            while not self._stop_event.is_set():
                if self._state_dirty:
                    err = self._sync_state(selector)

                cfg = self._config
                stall_now = self._is_stall_suppressed(cfg) if (self._device is not None and self._active) else False
                stall_transition = self._stall_active_prev and not stall_now
                macro_transition = (
                    self._device is not None
                    and self._active
                    and (self._macro_stick_suppressed != self._macro_suppress_prev)
                )
                smoothing_pending = (
                    self._device is not None
                    and self._active
                    and (
                        self._left_proc.needs_convergence_tick(self._raw_lx, self._raw_ly, cfg.left)
                        or (
                            cfg.right_stick_enabled
                            and self._right_proc.needs_convergence_tick(
                                self._raw_rx, self._raw_ry, cfg.right
                            )
                        )
                    )
                )
                if stall_transition or macro_transition:
                    timeout = 0.0
                elif stall_now:
                    rem = self._stall_until_s - time.perf_counter()
                    timeout = 0.002 if rem <= 0.0 else max(0.0005, min(0.002, rem))
                elif smoothing_pending:
                    timeout = 0.002
                elif self._device is not None:
                    timeout = 0.025
                else:
                    timeout = 0.100

                ready = selector.select(timeout=timeout)
                if self._stop_event.is_set():
                    break

                had_device_events = False
                for key, _mask in ready:
                    if key.data == "wake":
                        self._drain_wake()
                    elif key.data == "device" and self._device is not None:
                        had_device_events = True
                        try:
                            batch = list(self._device.read())
                        except BlockingIOError:
                            continue
                        except OSError as exc:
                            # Controller unplugged or read failed: ungrab/close gracefully.
                            try:
                                selector.unregister(self._device.fd)
                            except Exception:
                                pass
                            err = f"Controller disconnected: {exc}"
                            with self._lock:
                                self._ungrab_locked()
                                self._close_device_locked()
                                self._desired_device_path = None
                                self._device_error = err
                            self._publish_snapshot(error_message=err)
                            break
                        if batch:
                            self._process_events(batch)

                if not had_device_events and self._device is not None:
                    cfg_now = self._config
                    stall_after = self._is_stall_suppressed(cfg_now) if self._active else False
                    emit_left_expire = self._stall_active_prev and not stall_after
                    emit_left_macro = self._active and (self._macro_stick_suppressed != self._macro_suppress_prev)
                    emit_left_smooth = self._active and self._left_proc.needs_convergence_tick(
                        self._raw_lx, self._raw_ly, cfg_now.left
                    )
                    emit_right_smooth = (
                        self._active
                        and cfg_now.right_stick_enabled
                        and self._right_proc.needs_convergence_tick(
                            self._raw_rx, self._raw_ry, cfg_now.right
                        )
                    )
                    if emit_left_expire or emit_left_macro or emit_left_smooth or emit_right_smooth:
                        now_ns = time.monotonic_ns()
                        dt_s = 0.002 if self._last_syn_ns == 0 else (now_ns - self._last_syn_ns) * 1e-9
                        self._last_syn_ns = now_ns
                        self._emit_sticks(
                            cfg=cfg_now,
                            dt_s=dt_s,
                            emit_left=emit_left_expire or emit_left_macro or emit_left_smooth,
                            emit_right=emit_right_smooth,
                            should_write_uinput=self._active and (self._uinput is not None),
                            t_start_ns=time.perf_counter_ns(),
                        )
                        self._publish_snapshot(error_message=err)
                    elif (
                        self._packet_times
                        or self._snapshot.polling_hz > 0.0
                        or self._snapshot.stall_suppressed != stall_after
                        or self._snapshot.macro_suppressed != self._macro_stick_suppressed
                    ):
                        # Keep rolling polling Hz decaying smoothly to 0 when idle without spinning when already 0.
                        self._publish_snapshot(error_message=err)
        finally:
            try:
                selector.close()
            except Exception:
                pass
            self.release_all()
