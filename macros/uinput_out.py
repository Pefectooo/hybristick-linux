"""Virtual keyboard & mouse injection via Linux uinput (with safe mock fallback)."""

from __future__ import annotations

import logging
import sys
import threading
from typing import List, Optional, Set, Tuple

from .keymaps import VIRTUAL_DEVICE_NAME, VIRTUAL_KEY_CODES, normalize_token, token_to_ecode

logger = logging.getLogger(__name__)


class BaseVirtualInput:
    """Common interface for virtual key output."""

    is_mock: bool = True
    warning: Optional[str] = None

    def press(self, token: str) -> None:
        raise NotImplementedError

    def release(self, token: str) -> None:
        raise NotImplementedError

    def release_all(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class VirtualInput(BaseVirtualInput):
    """Kernel-level virtual keyboard/mouse backed by /dev/uinput."""

    is_mock = False

    def __init__(self) -> None:
        from evdev import UInput, ecodes  # type: ignore

        self._ecodes = ecodes
        self._lock = threading.Lock()
        self._held: Set[int] = set()
        capabilities = {
            ecodes.EV_KEY: VIRTUAL_KEY_CODES,
            ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y, ecodes.REL_WHEEL],
        }
        self._ui = UInput(
            events=capabilities,
            name=VIRTUAL_DEVICE_NAME,
            vendor=0x1209,
            product=0x6AA1,
            version=0x0001,
        )
        logger.info("Opened uinput virtual device: %s", VIRTUAL_DEVICE_NAME)

    def press(self, token: str) -> None:
        code = token_to_ecode(token)
        if code is None:
            logger.debug("Unmapped key token for press: %r", token)
            return
        with self._lock:
            self._ui.write(self._ecodes.EV_KEY, code, 1)
            self._ui.syn()
            self._held.add(code)

    def release(self, token: str) -> None:
        code = token_to_ecode(token)
        if code is None:
            logger.debug("Unmapped key token for release: %r", token)
            return
        with self._lock:
            self._ui.write(self._ecodes.EV_KEY, code, 0)
            self._ui.syn()
            self._held.discard(code)

    def release_all(self) -> None:
        with self._lock:
            if not self._held:
                return
            for code in list(self._held):
                try:
                    self._ui.write(self._ecodes.EV_KEY, code, 0)
                except OSError:
                    pass
            try:
                self._ui.syn()
            except OSError:
                pass
            self._held.clear()

    def close(self) -> None:
        self.release_all()
        try:
            self._ui.close()
        except Exception:
            pass


class MockVirtualInput(BaseVirtualInput):
    """In-memory mock output used on non-Linux hosts, tests, or without /dev/uinput."""

    is_mock = True

    def __init__(self, warning: Optional[str] = None) -> None:
        self.warning = warning
        self._lock = threading.Lock()
        self.held: Set[str] = set()
        self.events: List[Tuple[str, str]] = []

    def press(self, token: str) -> None:
        norm = normalize_token(token)
        with self._lock:
            self.held.add(norm)
            self.events.append(("press", norm))

    def release(self, token: str) -> None:
        norm = normalize_token(token)
        with self._lock:
            self.held.discard(norm)
            self.events.append(("release", norm))

    def release_all(self) -> None:
        with self._lock:
            for tok in sorted(self.held):
                self.events.append(("release", tok))
            self.held.clear()

    def clear_events(self) -> None:
        with self._lock:
            self.events.clear()


def create_virtual_input() -> BaseVirtualInput:
    """Create a real uinput device on Linux, falling back cleanly to a mock device."""
    if sys.platform != "linux":
        return MockVirtualInput(
            warning=(
                "Running in preview/mock mode (non-Linux OS). "
                "Global input capture and uinput injection activate automatically on Linux."
            )
        )
    try:
        return VirtualInput()
    except ImportError:
        return MockVirtualInput(
            warning=(
                "Python package 'evdev' is not installed. Run ./install.sh to install "
                "dependencies and enable uinput macro injection."
            )
        )
    except PermissionError:
        return MockVirtualInput(
            warning=(
                "Permission denied opening /dev/uinput. Add your user to the 'input' group "
                "and install the udev rule (run ./install.sh), then log out and back in."
            )
        )
    except OSError as exc:
        return MockVirtualInput(
            warning=f"Could not open /dev/uinput ({exc}). Ensure the uinput kernel module is loaded (sudo modprobe uinput)."
        )
    except Exception as exc:
        msg = str(exc)
        if "cannot be opened" in msg.lower() or "permission" in msg.lower() or "uinput" in msg.lower():
            return MockVirtualInput(
                warning=(
                    f"Could not open /dev/uinput ({msg}). Run ./install.sh to install the udev rule "
                    "and add your user to the 'input' group (then log out and back in), or run `sudo modprobe uinput`."
                )
            )
        return MockVirtualInput(
            warning=f"Virtual uinput output unavailable ({msg})."
        )
