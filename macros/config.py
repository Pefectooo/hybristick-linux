"""Thread-safe configuration manager with atomic persistence."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "default_config.json"


def get_user_config_path() -> Path:
    """Return the XDG config path for HybriStick macro settings."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "hybristick-linux" / "macros.json"


def get_autostart_desktop_path() -> Path:
    """Return the XDG autostart desktop entry path."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "autostart" / "hybristick-linux.desktop"


def sync_autostart_entry(enabled: bool) -> None:
    """Create or remove the Linux XDG autostart .desktop file."""
    desktop_path = get_autostart_desktop_path()
    if not enabled:
        try:
            if desktop_path.exists():
                desktop_path.unlink()
        except OSError:
            pass
        return

    app_root = ROOT_DIR.parent
    run_sh = app_root / "run.sh"
    icon_path = app_root / "assets" / "hybristick-linux.svg"
    exec_cmd = f'"{run_sh}" --minimized' if run_sh.exists() else f'python3 "{app_root / "main.py"}" --minimized'
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=HybriStick Linux\n"
        "Comment=Low-latency stick tuner & Rocket League macro suite for Linux\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon_path}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    try:
        desktop_path.parent.mkdir(parents=True, exist_ok=True)
        desktop_path.write_text(content, encoding="utf-8")
    except OSError:
        pass


class ConfigManager:
    """Manages loading, validating, mutating, and atomically saving config JSON."""

    def __init__(
        self,
        config_path: Optional[Path | str] = None,
        default_path: Optional[Path | str] = None,
    ) -> None:
        self.config_path = Path(config_path) if config_path else get_user_config_path()
        self.default_path = Path(default_path) if default_path else DEFAULT_CONFIG_PATH
        self._lock = threading.RLock()
        self._listeners: List[Callable[[], None]] = []
        self._data: Dict[str, Any] = {}
        self._fast_snapshot: Dict[str, Any] = {}
        self.load()

    def get_fast_snapshot(self) -> Dict[str, Any]:
        """Lock-free read-only snapshot swapped atomically on mutation (zero deepcopy on hot path)."""
        return self._fast_snapshot

    def _refresh_fast_snapshot_locked(self) -> None:
        self._fast_snapshot = copy.deepcopy(self._data)

    def add_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def _notify(self) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb()
            except Exception:
                pass

    def _read_default(self) -> Dict[str, Any]:
        with self.default_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return self._normalize(data)

    def _normalize(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        data = copy.deepcopy(raw) if isinstance(raw, dict) else {}
        data.setdefault("version", 1)
        data.setdefault("delay_vars", {})
        settings = data.setdefault("settings", {})
        settings.setdefault("listening", True)
        settings.setdefault("stage2_window_ms", 100)
        settings.setdefault("humanize_variance_percent", 8)
        settings.setdefault("stick_deadzone", 0.35)
        settings.setdefault("master_toggle_key", "f8")
        settings.setdefault("close_to_tray", True)
        settings.setdefault("sound_cues", True)
        rk = settings.get("record_hotkey")
        if rk is None:
            settings["record_hotkey"] = ["ctrl", "shift", "r"]
        elif isinstance(rk, str):
            settings["record_hotkey"] = [tok.strip() for tok in rk.split(",") if tok.strip()]
        elif isinstance(rk, list):
            settings["record_hotkey"] = [str(tok).strip() for tok in rk if str(tok).strip()]
        else:
            settings["record_hotkey"] = []
        settings.setdefault("tray_hint_shown", True)
        settings.setdefault("autostart", False)
        settings.setdefault("only_when_rl_focused", False)
        settings.setdefault("suppress_stick_during_macro", True)
        settings.setdefault("swallow_macro_buttons", True)
        data.setdefault("macros", [])
        profiles = data.setdefault("profiles", [])
        if not any(p.get("id") == "global" for p in profiles):
            profiles.insert(
                0,
                {
                    "id": "global",
                    "name": "Global",
                    "exes": [],
                    "enabled": True,
                    "mappings": {},
                },
            )
        return data

    def load(self) -> Dict[str, Any]:
        with self._lock:
            if self.config_path.exists():
                try:
                    with self.config_path.open("r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    self._data = self._normalize(loaded)
                    self._refresh_fast_snapshot_locked()
                    return copy.deepcopy(self._data)
                except (json.JSONDecodeError, OSError):
                    pass
            self._data = self._read_default()
            self._refresh_fast_snapshot_locked()
            self._save_locked()
            return copy.deepcopy(self._data)

    def _save_locked(self) -> None:
        self._refresh_fast_snapshot_locked()
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.config_path.parent),
            prefix=".config_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, self.config_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def save(self) -> None:
        with self._lock:
            self._save_locked()

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    # ── Settings ─────────────────────────────────────────────────────────────

    def get_settings(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data["settings"])

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for k, v in patch.items():
                if k == "record_hotkey":
                    if isinstance(v, str):
                        v = [tok.strip() for tok in v.split(",") if tok.strip()]
                    elif isinstance(v, (list, tuple)):
                        v = [str(tok).strip() for tok in v if str(tok).strip()]
                    else:
                        v = []
                self._data["settings"][k] = v
            self._save_locked()
            result = copy.deepcopy(self._data["settings"])
        self._notify()
        return result

    # ── Delay Variables ──────────────────────────────────────────────────────

    def get_delay_vars(self) -> Dict[str, float]:
        with self._lock:
            return copy.deepcopy(self._data["delay_vars"])

    def update_delay_vars(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for k, v in patch.items():
                key = str(k).strip()
                if not key:
                    continue
                val = max(0, int(round(float(v))))
                self._data["delay_vars"][key] = val
            self._save_locked()
            result = copy.deepcopy(self._data["delay_vars"])
        self._notify()
        return result

    def set_delay_var(self, name: str, value: Any) -> Dict[str, Any]:
        key = str(name).strip()
        if not key:
            raise ValueError("Timing variable name cannot be empty")
        val = max(0, int(round(float(value))))
        with self._lock:
            self._data["delay_vars"][key] = val
            self._save_locked()
            result = copy.deepcopy(self._data["delay_vars"])
        self._notify()
        return result

    def delete_delay_var(self, name: str) -> bool:
        with self._lock:
            if name not in self._data["delay_vars"]:
                return False
            del self._data["delay_vars"][name]
            self._save_locked()
        self._notify()
        return True

    # ── Macros ───────────────────────────────────────────────────────────────

    def get_macros(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._data["macros"])

    def get_macro(self, macro_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            for m in self._data["macros"]:
                if m.get("id") == macro_id:
                    return copy.deepcopy(m)
        return None

    def add_macro(self, macro: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(macro, dict):
            raise ValueError("Macro must be an object")
        m = copy.deepcopy(macro)
        mid = str(m.get("id") or "").strip()
        if not mid:
            base = str(m.get("name") or "macro").lower().strip().replace(" ", "_")
            base = "".join(ch for ch in base if ch.isalnum() or ch in "_-") or "macro"
            mid = base
        with self._lock:
            existing_ids = {x.get("id") for x in self._data["macros"]}
            if mid in existing_ids:
                i = 2
                while f"{mid}_{i}" in existing_ids:
                    i += 1
                mid = f"{mid}_{i}"
            m["id"] = mid
            m.setdefault("name", mid)
            m.setdefault("enabled", False)
            m.setdefault("hotkey", [])
            m.setdefault("type", "simple")
            m.setdefault("humanize", False)
            m.setdefault("profile", "global")
            m.setdefault("trigger_mode", "on_press")
            if m["type"] == "conditional":
                m.setdefault("left", "")
                m.setdefault("right", "")
            else:
                m.setdefault("stage1", [])
                m.setdefault("stage1_repeat_while_held", False)
                if m["type"] == "staged":
                    m.setdefault("stage2", [])
                    m.setdefault("stage2_repeat_while_held", False)
            self._data["macros"].append(m)
            self._save_locked()
            result = copy.deepcopy(m)
        self._notify()
        return result

    def update_macro(self, macro_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            for idx, m in enumerate(self._data["macros"]):
                if m.get("id") == macro_id:
                    updated = copy.deepcopy(m)
                    for k, v in patch.items():
                        if k == "id":
                            continue
                        updated[k] = copy.deepcopy(v)
                    self._data["macros"][idx] = updated
                    self._save_locked()
                    result = copy.deepcopy(updated)
                    break
            else:
                return None
        self._notify()
        return result

    def toggle_macro(self, macro_id: str, enabled: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            for m in self._data["macros"]:
                if m.get("id") == macro_id:
                    m["enabled"] = (not m.get("enabled", False)) if enabled is None else bool(enabled)
                    self._save_locked()
                    result = copy.deepcopy(m)
                    break
            else:
                return None
        self._notify()
        return result

    def delete_macro(self, macro_id: str) -> bool:
        with self._lock:
            before = len(self._data["macros"])
            self._data["macros"] = [m for m in self._data["macros"] if m.get("id") != macro_id]
            if len(self._data["macros"]) == before:
                return False
            self._save_locked()
        self._notify()
        return True

    # ── Profiles ─────────────────────────────────────────────────────────────

    def get_profiles(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._data["profiles"])

    def add_profile(self, profile: Dict[str, Any]) -> Dict[str, Any]:
        p = copy.deepcopy(profile)
        pid = str(p.get("id") or "").strip()
        if not pid:
            base = str(p.get("name") or "profile").lower().strip().replace(" ", "_")
            pid = "".join(ch for ch in base if ch.isalnum() or ch in "_-") or "profile"
        with self._lock:
            existing_ids = {x.get("id") for x in self._data["profiles"]}
            if pid in existing_ids:
                i = 2
                while f"{pid}_{i}" in existing_ids:
                    i += 1
                pid = f"{pid}_{i}"
            p["id"] = pid
            p.setdefault("name", pid)
            p.setdefault("exes", [])
            p.setdefault("enabled", True)
            p.setdefault("mappings", {})
            self._data["profiles"].append(p)
            self._save_locked()
            result = copy.deepcopy(p)
        self._notify()
        return result

    def update_profile(self, profile_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            for idx, p in enumerate(self._data["profiles"]):
                if p.get("id") == profile_id:
                    updated = copy.deepcopy(p)
                    for k, v in patch.items():
                        if k == "id":
                            continue
                        updated[k] = copy.deepcopy(v)
                    self._data["profiles"][idx] = updated
                    self._save_locked()
                    result = copy.deepcopy(updated)
                    break
            else:
                return None
        self._notify()
        return result

    def delete_profile(self, profile_id: str) -> bool:
        if profile_id == "global":
            return False
        with self._lock:
            before = len(self._data["profiles"])
            self._data["profiles"] = [p for p in self._data["profiles"] if p.get("id") != profile_id]
            if len(self._data["profiles"]) == before:
                return False
            self._save_locked()
        self._notify()
        return True

    # ── Import / Export / Reset ──────────────────────────────────────────────

    def import_config(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError("Config JSON must be an object")
        with self._lock:
            self._data = self._normalize(raw)
            self._save_locked()
            result = copy.deepcopy(self._data)
        self._notify()
        return result

    def reset_to_defaults(self) -> Dict[str, Any]:
        with self._lock:
            self._data = self._read_default()
            self._save_locked()
            result = copy.deepcopy(self._data)
        self._notify()
        return result
