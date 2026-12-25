"""Global Linux evdev keyboard & mouse listener for HybriStick macro hotkeys.

Runs cleanly in the background (Wayland & X11) and skips HybriStick's own
virtual uinput devices as well as gamepads (handled directly by InputWorker).
"""

from __future__ import annotations

import os
import selectors
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional

from .keymaps import VIRTUAL_DEVICE_NAME, ecode_to_token

try:
    import evdev  # type: ignore
    from evdev import ecodes  # type: ignore

    EVDEV_AVAILABLE = True
except Exception:  # pragma: no cover
    evdev = None
    ecodes = None
    EVDEV_AVAILABLE = False

_SKIP_NAME_TOKENS = (
    VIRTUAL_DEVICE_NAME.lower(),
    "hybristick",
)


def _is_kbm_device(dev: Any) -> bool:
    """Return True for physical keyboards/mice (excluding gamepads and our virtual devices)."""
    name = str(getattr(dev, "name", "") or "").lower()
    if any(tok in name for tok in _SKIP_NAME_TOKENS):
        return False
    try:
        caps = dev.capabilities(verbose=False)
    except OSError:
        return False
    ev_key = int(getattr(ecodes, "EV_KEY", 1))
    keys = set(caps.get(ev_key, ()))
    if not keys:
        return False
    # Exclude gamepads (InputWorker handles them directly)
    btn_south = int(getattr(ecodes, "BTN_SOUTH", 0x130))
    btn_gamepad = int(getattr(ecodes, "BTN_GAMEPAD", 0x130))
    if btn_south in keys or btn_gamepad in keys:
        return False
    key_a = int(getattr(ecodes, "KEY_A", 30))
    key_f8 = int(getattr(ecodes, "KEY_F8", 66))
    btn_left = int(getattr(ecodes, "BTN_LEFT", 0x110))
    return (key_a in keys) or (key_f8 in keys) or (btn_left in keys)


class GlobalKbmListener:
    """Lightweight hot-plugging evdev listener forwarding global KBM events to MacroEngine."""

    def __init__(self, on_key_event: Callable[[str, bool], None]) -> None:
        self._on_key_event = on_key_event
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._devices: Dict[str, Any] = {}
        self._known_entries: frozenset[str] = frozenset()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if sys.platform != "linux" or not EVDEV_AVAILABLE or self.is_running():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="hybristick-kbm-listener",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 1.5) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=timeout)
        self._thread = None
        self._close_all()

    def _close_all(self) -> None:
        for dev in list(self._devices.values()):
            try:
                dev.close()
            except Exception:
                pass
        self._devices.clear()

    def _scan_devices(self, selector: selectors.BaseSelector) -> None:
        if evdev is None:
            return
        try:
            paths = set(evdev.list_devices())
        except OSError:
            return

        # Close vanished devices
        for p in list(self._devices.keys()):
            if p not in paths:
                dev = self._devices.pop(p)
                try:
                    selector.unregister(dev.fd)
                except Exception:
                    pass
                try:
                    dev.close()
                except Exception:
                    pass

        # Open newly appeared KBM devices
        for p in sorted(paths):
            if p in self._devices:
                continue
            dev = None
            try:
                dev = evdev.InputDevice(p)
                if not _is_kbm_device(dev):
                    dev.close()
                    continue
                os.set_blocking(dev.fd, False)
                selector.register(dev.fd, selectors.EVENT_READ, data=p)
                self._devices[p] = dev
            except OSError:
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass

    @staticmethod
    def _dev_input_entries() -> frozenset[str]:
        try:
            return frozenset(n for n in os.listdir("/dev/input") if n.startswith("event"))
        except OSError:
            return frozenset()

    def _loop(self) -> None:
        ev_key = int(getattr(ecodes, "EV_KEY", 1))
        selector = selectors.DefaultSelector()
        last_scan = 0.0
        try:
            self._known_entries = self._dev_input_entries()
            self._scan_devices(selector)
            last_scan = time.monotonic()

            while not self._stop_event.is_set():
                now = time.monotonic()
                if now - last_scan >= 2.0:
                    last_scan = now
                    cur = self._dev_input_entries()
                    if cur != self._known_entries:
                        self._known_entries = cur
                        self._scan_devices(selector)

                if not self._devices:
                    self._stop_event.wait(0.25)
                    continue

                ready = selector.select(timeout=0.10)
                if self._stop_event.is_set():
                    break

                for key, _mask in ready:
                    path = str(key.data)
                    dev = self._devices.get(path)
                    if dev is None:
                        continue
                    try:
                        events = list(dev.read())
                    except BlockingIOError:
                        continue
                    except OSError:
                        self._devices.pop(path, None)
                        try:
                            selector.unregister(dev.fd)
                        except Exception:
                            pass
                        try:
                            dev.close()
                        except Exception:
                            pass
                        continue

                    for ev in events:
                        if ev.type != ev_key or ev.value not in (0, 1):
                            continue
                        tok = ecode_to_token(ev.code)
                        if tok:
                            try:
                                self._on_key_event(tok, ev.value == 1)
                            except Exception:
                                pass
        finally:
            try:
                selector.close()
            except Exception:
                pass
            self._close_all()
