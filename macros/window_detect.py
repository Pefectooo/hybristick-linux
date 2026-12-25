"""Active game/window detection for Linux (X11, Hyprland, Sway, KDE, Proton/Wine)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set


def match_window_pattern(win_text: str, pattern: str) -> bool:
    """Return True if any comma-separated token in `pattern` matches `win_text` (case-insensitive)."""
    if not win_text or not pattern:
        return False
    haystack = win_text.lower()
    for part in pattern.split(","):
        needle = part.strip().lower()
        if needle and needle in haystack:
            return True
    return False


class ActiveProfileDetector:
    """Polls running processes & focused window to activate matching profiles."""

    def __init__(
        self,
        get_profiles: Callable[[], List[Dict[str, Any]]],
        on_change: Callable[[List[str]], None],
    ) -> None:
        self._get_profiles = get_profiles
        self._on_change = on_change
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._active_ids: List[str] = ["global"]
        self._has_xdotool = bool(shutil.which("xdotool"))
        self._has_hyprctl = bool(shutil.which("hyprctl"))
        self._has_swaymsg = bool(shutil.which("swaymsg"))
        self._has_kdotool = bool(shutil.which("kdotool"))

    def get_active_profiles(self) -> List[str]:
        with self._lock:
            return list(self._active_ids)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="profile-detector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def get_focused_window_text(self) -> str:
        """Public helper returning lowercased focused window title/class on Linux."""
        if sys.platform != "linux":
            return ""
        return self._active_window_text()

    def _active_window_text(self) -> str:
        """Return lowercased window class/title from whichever Linux compositor tool exists."""
        parts: List[str] = []
        if self._has_hyprctl and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            try:
                out = subprocess.check_output(
                    ["hyprctl", "activewindow", "-j"],
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                )
                data = json.loads(out.decode("utf-8", errors="ignore"))
                parts.append(str(data.get("class", "")))
                parts.append(str(data.get("initialClass", "")))
                parts.append(str(data.get("title", "")))
            except Exception:
                pass
        elif self._has_swaymsg and os.environ.get("SWAYSOCK"):
            try:
                out = subprocess.check_output(
                    ["swaymsg", "-t", "get_tree"],
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                )
                tree = json.loads(out.decode("utf-8", errors="ignore"))
                focused = self._find_focused_sway(tree)
                if focused:
                    parts.append(str(focused.get("app_id", "")))
                    parts.append(str(focused.get("name", "")))
                    wp = focused.get("window_properties") or {}
                    parts.append(str(wp.get("class", "")))
                    parts.append(str(wp.get("instance", "")))
            except Exception:
                pass
        if not parts and self._has_kdotool and (
            os.environ.get("KDE_FULL_SESSION")
            or "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
            or "plasma" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        ):
            try:
                wid = subprocess.check_output(
                    ["kdotool", "getactivewindow"],
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                ).decode("utf-8", errors="ignore").strip()
                if wid:
                    name = subprocess.check_output(
                        ["kdotool", "getwindowname", wid],
                        stderr=subprocess.DEVNULL,
                        timeout=0.5,
                    ).decode("utf-8", errors="ignore")
                    cls = subprocess.check_output(
                        ["kdotool", "getwindowclassname", wid],
                        stderr=subprocess.DEVNULL,
                        timeout=0.5,
                    ).decode("utf-8", errors="ignore")
                    parts.extend([name, cls])
            except Exception:
                pass
        if not parts and self._has_xdotool and os.environ.get("DISPLAY"):
            try:
                wid = subprocess.check_output(
                    ["xdotool", "getactivewindow"],
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                ).decode("utf-8", errors="ignore").strip()
                if wid:
                    name = subprocess.check_output(
                        ["xdotool", "getwindowname", wid],
                        stderr=subprocess.DEVNULL,
                        timeout=0.5,
                    ).decode("utf-8", errors="ignore")
                    cls = subprocess.check_output(
                        ["xdotool", "getwindowclassname", wid],
                        stderr=subprocess.DEVNULL,
                        timeout=0.5,
                    ).decode("utf-8", errors="ignore")
                    parts.extend([name, cls])
            except Exception:
                pass
        return " ".join(parts).lower()

    @classmethod
    def _find_focused_sway(cls, node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if node.get("focused"):
            return node
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            found = cls._find_focused_sway(child)
            if found:
                return found
        return None

    @staticmethod
    def _running_cmdlines() -> str:
        """Scan /proc/*/cmdline and comm on Linux to catch Proton/Wine and native executables."""
        proc = Path("/proc")
        if not proc.is_dir():
            return ""
        chunks: List[str] = []
        try:
            for entry in proc.iterdir():
                if not entry.name.isdigit():
                    continue
                for fname in ("cmdline", "comm"):
                    p = entry / fname
                    try:
                        raw = p.read_bytes()
                        if raw:
                            chunks.append(raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip())
                    except OSError:
                        continue
        except OSError:
            pass
        return "\n".join(chunks).lower()

    def _detect_once(self) -> List[str]:
        profiles = self._get_profiles()
        active: List[str] = ["global"]
        if sys.platform != "linux":
            return active

        win_text = self._active_window_text()
        cmdlines: Optional[str] = None

        for p in profiles:
            pid = p.get("id")
            if pid == "global" or not p.get("enabled", True):
                continue
            exes = [str(e).strip().lower() for e in (p.get("exes") or []) if str(e).strip()]
            if not exes:
                continue
            matched = False
            for exe in exes:
                stem = exe.rsplit(".", 1)[0]
                if win_text and (exe in win_text or (len(stem) >= 4 and stem in win_text)):
                    matched = True
                    break
            if not matched:
                if cmdlines is None:
                    cmdlines = self._running_cmdlines()
                for exe in exes:
                    if exe in cmdlines:
                        matched = True
                        break
            if matched:
                active.append(str(pid))
        return active

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            new_active = self._detect_once()
            changed = False
            with self._lock:
                if new_active != self._active_ids:
                    self._active_ids = new_active
                    changed = True
            if changed:
                try:
                    self._on_change(list(new_active))
                except Exception:
                    pass
            self._stop_event.wait(1.0)
