"""JSON profile manager and built-in starter presets for HybriStick Linux."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
import zipfile
import zlib

from math_engine import (
    ButtonChordConfig,
    ModeShiftConfig,
    StallSuppressorConfig,
    StickConfig,
    TriggerConfig,
)

DEFAULT_PROFILE_NAME = "Comp Hybrid (Circle + Square)"


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return cleaned or "profile"


@dataclass(frozen=True)
class Profile:
    """Serializable tuning profile covering sticks, triggers, stall suppressor, and button remaps."""

    name: str
    description: str
    left_stick: StickConfig
    right_stick: StickConfig
    right_stick_enabled: bool = False
    builtin: bool = False
    stall_suppressor: StallSuppressorConfig = StallSuppressorConfig()
    lt_trigger: TriggerConfig = TriggerConfig()
    rt_trigger: TriggerConfig = TriggerConfig()
    button_remaps: tuple[tuple[int, int], ...] = ()
    match_window: str = ""
    swap_sticks: bool = False
    mode_shift: ModeShiftConfig = ModeShiftConfig()
    button_chords: tuple[ButtonChordConfig, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "name": self.name,
            "description": self.description,
            "builtin": self.builtin,
            "right_stick_enabled": self.right_stick_enabled,
            "left_stick": self.left_stick.to_dict(),
            "right_stick": self.right_stick.to_dict(),
            "stall_suppressor": self.stall_suppressor.to_dict(),
            "lt_trigger": self.lt_trigger.to_dict(),
            "rt_trigger": self.rt_trigger.to_dict(),
            "button_remaps": {str(k): int(v) for k, v in self.button_remaps},
            "match_window": self.match_window,
            "swap_sticks": self.swap_sticks,
            "mode_shift": self.mode_shift.to_dict(),
            "button_chords": [c.to_dict() for c in self.button_chords],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], fallback_name: str = "Untitled") -> Profile:
        name = str(data.get("name", fallback_name)).strip() or fallback_name
        description = str(data.get("description", "")).strip()
        builtin = bool(data.get("builtin", False))
        right_enabled = bool(data.get("right_stick_enabled", False))
        left_raw = data.get("left_stick")
        right_raw = data.get("right_stick")
        stall_raw = data.get("stall_suppressor")
        lt_raw = data.get("lt_trigger")
        rt_raw = data.get("rt_trigger")
        remaps_raw = data.get("button_remaps")
        parsed_remaps: list[tuple[int, int]] = []
        if isinstance(remaps_raw, dict):
            for k, v in remaps_raw.items():
                try:
                    parsed_remaps.append((int(k), int(v)))
                except (TypeError, ValueError):
                    continue
        chords_raw = data.get("button_chords")
        parsed_chords: list[ButtonChordConfig] = []
        if isinstance(chords_raw, list):
            for item in chords_raw:
                if isinstance(item, dict):
                    parsed_chords.append(ButtonChordConfig.from_dict(item))
        return cls(
            name=name,
            description=description,
            left_stick=StickConfig.from_dict(left_raw if isinstance(left_raw, dict) else None),
            right_stick=StickConfig.from_dict(right_raw if isinstance(right_raw, dict) else None),
            right_stick_enabled=right_enabled,
            builtin=builtin,
            stall_suppressor=StallSuppressorConfig.from_dict(
                stall_raw if isinstance(stall_raw, dict) else None
            ),
            lt_trigger=TriggerConfig.from_dict(lt_raw if isinstance(lt_raw, dict) else None),
            rt_trigger=TriggerConfig.from_dict(rt_raw if isinstance(rt_raw, dict) else None),
            button_remaps=tuple(sorted(parsed_remaps)),
            match_window=str(data.get("match_window", "") or "").strip(),
            swap_sticks=bool(data.get("swap_sticks", False)),
            mode_shift=ModeShiftConfig.from_dict(
                data.get("mode_shift") if isinstance(data.get("mode_shift"), dict) else None
            ),
            button_chords=tuple(parsed_chords),
        )


def build_builtin_profiles() -> list[Profile]:
    """Construct the 3 built-in starter profiles."""
    raw_default = Profile(
        name="Raw Default",
        description="Unmodified 1:1 circular response with clean 0.05 inner deadzone and zero lag.",
        left_stick=StickConfig(
            inner_shape="circle",
            inner_deadzone=0.05,
            inner_hybrid_blend=0.0,
            outer_shape="circle",
            square_blend=0.0,
            square_edge_width=0.35,
            x_outer_scale=1.00,
            y_outer_scale=1.00,
            diagonal_stability=0.0,
            center_smoothing=0.0,
            outer_smoothing=0.0,
            curve_mode="power",
            curve_exponent=1.00,
        ),
        right_stick=StickConfig(
            inner_shape="circle",
            inner_deadzone=0.08,
            outer_shape="circle",
            curve_mode="power",
            curve_exponent=1.00,
        ),
        right_stick_enabled=False,
        builtin=True,
    )

    comp_hybrid = Profile(
        name=DEFAULT_PROFILE_NAME,
        description="Balanced competitive Rocket League preset: circle-biased center precision with smooth square diagonal boost and subtle pitch gain.",
        left_stick=StickConfig(
            inner_shape="hybrid",
            inner_deadzone=0.05,
            inner_hybrid_blend=0.20,
            outer_shape="hybrid",
            square_blend=0.85,
            square_edge_width=0.40,
            x_outer_scale=1.00,
            y_outer_scale=1.06,
            diagonal_stability=0.25,
            center_smoothing=0.0,
            outer_smoothing=0.0,
            curve_mode="power",
            curve_exponent=1.05,
        ),
        right_stick=StickConfig(
            inner_shape="circle",
            inner_deadzone=0.08,
            outer_shape="circle",
            curve_mode="power",
            curve_exponent=1.00,
        ),
        right_stick_enabled=False,
        builtin=True,
    )

    freestyle = Profile(
        name="Freestyle Aggressive",
        description="Snappy custom Bezier ramp with full hybrid square corners, wider boost zone, and boosted X/Y outer gain for fast aerial mechanics.",
        left_stick=StickConfig(
            inner_shape="circle",
            inner_deadzone=0.04,
            inner_hybrid_blend=0.0,
            outer_shape="hybrid",
            square_blend=1.00,
            square_edge_width=0.65,
            x_outer_scale=1.08,
            y_outer_scale=1.15,
            diagonal_stability=0.15,
            center_smoothing=0.0,
            outer_smoothing=0.0,
            curve_mode="custom",
            curve_exponent=1.00,
            curve_points=((0.25, 0.30), (0.50, 0.58), (0.75, 0.84)),
        ),
        right_stick=StickConfig(
            inner_shape="circle",
            inner_deadzone=0.07,
            outer_shape="circle",
            curve_mode="power",
            curve_exponent=1.00,
        ),
        right_stick_enabled=False,
        builtin=True,
    )

    return [raw_default, comp_hybrid, freestyle]


class ProfileManager:
    """Manages JSON tuning profiles and persistent app settings on disk."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = Path(config_dir) if config_dir is not None else (
            Path.home() / ".config" / "hybristick-linux"
        )
        self.profiles_dir = self.config_dir / "profiles"
        self.settings_path = self.config_dir / "settings.json"
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        """Seed built-in profiles if the profiles directory is empty."""
        existing = list(self.profiles_dir.glob("*.json"))
        if not existing:
            self.restore_builtins()
        if not self.settings_path.exists():
            self.save_settings(
                {
                    "default_profile": DEFAULT_PROFILE_NAME,
                    "minimize_to_tray": True,
                    "exclusive_grab": True,
                    "last_device_path": "",
                    "last_device_vid_pid": "",
                    "last_device_name": "",
                    "window_width": 0,
                    "window_height": 0,
                    "window_x": None,
                    "window_y": None,
                    "last_tab": "deadzone",
                    "auto_switch_profiles": False,
                    "profile_cycle_hotkey": [],
                    "accent_theme": "crimson",
                    "remember_profile_per_device": True,
                    "device_profiles": {},
                    "hud_x": None,
                    "hud_y": None,
                    "hud_click_through": False,
                    "hud_layout": "ps5",
                    "hud_style": "obsidian",
                    "hud_scale": 1.0,
                    "hud_opacity": 1.0,
                    "hud_custom_accent": "",
                    "haptic_profile_pulse": True,
                    "start_minimized": False,
                    "virtual_identity": "xbox_one",
                    "hud_show_trails": False,
                    "hud_show_ips": False,
                    "hud_custom_skins": {},
                    "led_lightbar_sync": True,
                    "obs_server_enabled": False,
                    "obs_server_port": 47890,
                    "hud_center_logo": "",
                    "hud_anim_ripples": False,
                    "surface_theme": "obsidian",
                }
            )

    def _find_path_for_name(self, name: str) -> Path | None:
        target = name.strip()
        for path in sorted(self.profiles_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict) and str(data.get("name", "")).strip() == target:
                return path
        return None

    def _path_for_new_name(self, name: str) -> Path:
        base = _slugify(name)
        candidate = self.profiles_dir / f"{base}.json"
        if not candidate.exists():
            return candidate
        existing_match = self._find_path_for_name(name)
        if existing_match is not None:
            return existing_match
        idx = 2
        while True:
            alt = self.profiles_dir / f"{base}-{idx}.json"
            if not alt.exists():
                return alt
            idx += 1

    def restore_builtins(self) -> None:
        """Write all 3 built-in starter profiles if missing (preserving user edits if named differently)."""
        for profile in build_builtin_profiles():
            if self._find_path_for_name(profile.name) is None:
                self.save_profile(profile)

    def list_profiles(self) -> list[Profile]:
        """Return all valid profiles sorted with built-ins first, then alphabetically."""
        profiles: list[Profile] = []
        for path in sorted(self.profiles_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                profiles.append(Profile.from_dict(data, fallback_name=path.stem))
            except (OSError, json.JSONDecodeError):
                continue
        profiles.sort(key=lambda p: (0 if p.builtin else 1, p.name.lower()))
        return profiles

    def load_profile(self, name: str) -> Profile:
        """Load a profile by exact name; raises FileNotFoundError if absent."""
        path = self._find_path_for_name(name)
        if path is None:
            raise FileNotFoundError(f"Profile not found: {name}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return Profile.from_dict(data, fallback_name=path.stem)

    def save_profile(self, profile: Profile) -> Path:
        """Save or overwrite a profile JSON atomically."""
        clean_name = profile.name.strip()
        if not clean_name:
            raise ValueError("Profile name cannot be empty.")
        normalized = Profile(
            name=clean_name,
            description=profile.description.strip(),
            left_stick=profile.left_stick,
            right_stick=profile.right_stick,
            right_stick_enabled=profile.right_stick_enabled,
            builtin=profile.builtin,
            stall_suppressor=profile.stall_suppressor,
            lt_trigger=profile.lt_trigger,
            rt_trigger=profile.rt_trigger,
            button_remaps=profile.button_remaps,
            match_window=profile.match_window.strip(),
            swap_sticks=bool(profile.swap_sticks),
            mode_shift=profile.mode_shift,
            button_chords=profile.button_chords,
        )
        existing = self._find_path_for_name(clean_name)
        target = existing if existing is not None else self._path_for_new_name(clean_name)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(normalized.to_dict(), indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)
        return target

    def rename_profile(self, old_name: str, new_name: str) -> Profile:
        """Rename an existing profile and keep default-profile setting synchronized."""
        old_clean = old_name.strip()
        new_clean = new_name.strip()
        if not new_clean:
            raise ValueError("New profile name cannot be empty.")
        if old_clean == new_clean:
            return self.load_profile(old_clean)
        if self._find_path_for_name(new_clean) is not None:
            raise ValueError(f"A profile named '{new_clean}' already exists.")

        old_path = self._find_path_for_name(old_clean)
        if old_path is None:
            raise FileNotFoundError(f"Profile not found: {old_clean}")

        old_profile = Profile.from_dict(json.loads(old_path.read_text(encoding="utf-8")), old_clean)
        renamed = Profile(
            name=new_clean,
            description=old_profile.description,
            left_stick=old_profile.left_stick,
            right_stick=old_profile.right_stick,
            right_stick_enabled=old_profile.right_stick_enabled,
            builtin=False,
            stall_suppressor=old_profile.stall_suppressor,
            lt_trigger=old_profile.lt_trigger,
            rt_trigger=old_profile.rt_trigger,
            button_remaps=old_profile.button_remaps,
        )
        new_path = self._path_for_new_name(new_clean)
        tmp = new_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(renamed.to_dict(), indent=2) + "\n", encoding="utf-8")
        tmp.replace(new_path)
        if new_path != old_path:
            old_path.unlink(missing_ok=True)

        if str(self.load_settings().get("default_profile", "")).strip() == old_clean:
            self.set_default_profile(new_clean)

        return renamed

    def delete_profile(self, name: str) -> None:
        """Delete a profile JSON file; falls back default setting if deleted."""
        target = self._find_path_for_name(name)
        if target is None:
            raise FileNotFoundError(f"Profile not found: {name}")
        target.unlink()
        if str(self.load_settings().get("default_profile", "")).strip() == name.strip():
            remaining = self.list_profiles()
            fallback = remaining[0].name if remaining else ""
            self.set_default_profile(fallback)

    def load_settings(self) -> dict[str, Any]:
        """Read persistent settings dictionary with safe defaults."""
        defaults: dict[str, Any] = {
            "default_profile": DEFAULT_PROFILE_NAME,
            "minimize_to_tray": True,
            "exclusive_grab": True,
            "last_device_path": "",
        }
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                defaults.update(data)
        except (OSError, json.JSONDecodeError):
            pass
        return defaults

    def save_settings(self, settings: dict[str, Any]) -> None:
        """Write persistent settings dictionary atomically."""
        current = self.load_settings() if self.settings_path.exists() else {}
        merged = dict(current)
        merged.update(settings)
        tmp = self.settings_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.settings_path)

    def get_default_profile_name(self) -> str:
        """Return configured default profile name, falling back to first available."""
        settings = self.load_settings()
        candidate = str(settings.get("default_profile", "")).strip()
        if candidate and self._find_path_for_name(candidate) is not None:
            return candidate
        profiles = self.list_profiles()
        return profiles[0].name if profiles else ""

    def set_default_profile(self, name: str) -> None:
        """Persist the default startup profile name."""
        self.save_settings({"default_profile": name.strip()})

    def export_profile_to_file(self, name: str, dest_path: Path) -> Path:
        """Export a saved profile to an external shareable JSON file."""
        prof = self.load_profile(name)
        out = Path(dest_path)
        out.write_text(json.dumps(prof.to_dict(), indent=2) + "\n", encoding="utf-8")
        return out

    def import_profile_from_file(self, src_path: Path) -> Profile:
        """Import a profile JSON file, avoiding name collisions if needed."""
        src = Path(src_path)
        raw = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Profile JSON must be an object.")
        prof = Profile.from_dict(raw, fallback_name=src.stem)
        name = prof.name
        if self._find_path_for_name(name) is not None:
            idx = 2
            while self._find_path_for_name(f"{name} ({idx})") is not None:
                idx += 1
            name = f"{name} ({idx})"
        imported = Profile(
            name=name,
            description=prof.description,
            left_stick=prof.left_stick,
            right_stick=prof.right_stick,
            right_stick_enabled=prof.right_stick_enabled,
            builtin=False,
            stall_suppressor=prof.stall_suppressor,
            lt_trigger=prof.lt_trigger,
            rt_trigger=prof.rt_trigger,
            button_remaps=prof.button_remaps,
            match_window=prof.match_window,
            swap_sticks=prof.swap_sticks,
        )
        self.save_profile(imported)
        return imported

    def clone_profile(self, name: str) -> Profile:
        """Duplicate an existing saved profile under a unique '<Name> (Copy)' name."""
        src = self.load_profile(name)
        base = f"{src.name} (Copy)"
        new_name = base
        idx = 2
        while self._find_path_for_name(new_name) is not None:
            new_name = f"{src.name} (Copy {idx})"
            idx += 1
        cloned = Profile(
            name=new_name,
            description=src.description,
            left_stick=src.left_stick,
            right_stick=src.right_stick,
            right_stick_enabled=src.right_stick_enabled,
            builtin=False,
            stall_suppressor=src.stall_suppressor,
            lt_trigger=src.lt_trigger,
            rt_trigger=src.rt_trigger,
            button_remaps=src.button_remaps,
            match_window=src.match_window,
            swap_sticks=src.swap_sticks,
        )
        self.save_profile(cloned)
        return cloned

    def export_backup_zip(self, dest_path: Path) -> Path:
        """Package all profiles, settings.json, macros.json, and session_history.json into a portable .zip backup."""
        out = Path(dest_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            included: list[str] = []
            for fname in ("settings.json", "macros.json", "session_history.json"):
                fp = self.config_dir / fname
                if fp.is_file():
                    zf.write(fp, arcname=fname)
                    included.append(fname)
            if self.profiles_dir.is_dir():
                for p in sorted(self.profiles_dir.glob("*.json")):
                    arc = f"profiles/{p.name}"
                    zf.write(p, arcname=arc)
                    included.append(arc)
            manifest = {"format": "hybristick-full-backup-v2", "files": included}
            zf.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
        return out

    def import_backup_zip(self, src_path: Path, *, auto_safety_backup: bool = True) -> int:
        """Safely restore profiles, settings.json, macros.json, and session_history.json from a backup .zip.

        Optionally creates an automatic pre-restore safety snapshot under `backups/`.
        """
        src = Path(src_path)
        base_resolved = self.config_dir.resolve()
        if auto_safety_backup and self.config_dir.is_dir():
            try:
                from datetime import datetime
                bdir = self.config_dir / "backups"
                bdir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                self.export_backup_zip(bdir / f"pre_restore_{stamp}.zip")
                # Keep last 5 automatic snapshots
                snaps = sorted(bdir.glob("pre_restore_*.zip"))
                for old in snaps[:-5]:
                    old.unlink(missing_ok=True)
            except OSError:
                pass

        restored = 0
        with zipfile.ZipFile(src, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel = member.filename.replace("\\", "/").lstrip("/")
                allowed = rel in ("settings.json", "macros.json", "session_history.json") or (
                    rel.startswith("profiles/") and rel.endswith(".json") and rel.count("/") == 1
                )
                if not allowed:
                    continue
                target = (base_resolved / rel).resolve()
                if not str(target).startswith(str(base_resolved) + os.sep):
                    raise ValueError(f"Unsafe backup path: {member.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                data = zf.read(member)
                # Validate JSON before writing
                json.loads(data.decode("utf-8"))
                tmp = target.with_suffix(".json.tmp")
                tmp.write_bytes(data)
                tmp.replace(target)
                restored += 1
        return restored


SHARE_CODE_PREFIX = "HYBRI1:"


def encode_profile_share_code(profile: Profile) -> str:
    """Encode a Profile into a compact, single-line clipboard share string (`HYBRI1:...`)."""
    payload = profile.to_dict()
    payload["builtin"] = False
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    compressed = zlib.compress(raw, level=9)
    b64 = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    return f"{SHARE_CODE_PREFIX}{b64}"


def decode_profile_share_code(code: str) -> Profile:
    """Decode a `HYBRI1:...` share code back into a validated Profile."""
    txt = str(code or "").strip()
    if not txt.startswith(SHARE_CODE_PREFIX):
        raise ValueError("Invalid share code (must start with 'HYBRI1:').")
    b64 = txt[len(SHARE_CODE_PREFIX):].strip()
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        compressed = base64.urlsafe_b64decode(b64 + pad)
        raw = zlib.decompress(compressed)
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Corrupted share code: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Share code did not contain a valid profile object.")
    data["builtin"] = False
    return Profile.from_dict(data, fallback_name="Shared Profile")


def _default_autostart_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "autostart"


def is_autostart_enabled(autostart_dir: Path | None = None) -> bool:
    """Return True if the HybriStick XDG autostart .desktop entry exists."""
    target = (autostart_dir or _default_autostart_dir()) / "hybristick-linux.desktop"
    return target.is_file()


def set_autostart_enabled(
    enabled: bool,
    *,
    minimized: bool = False,
    autostart_dir: Path | None = None,
) -> Path:
    """Create or remove `~/.config/autostart/hybristick-linux.desktop`."""
    ad = autostart_dir or _default_autostart_dir()
    target = ad / "hybristick-linux.desktop"
    if not enabled:
        if target.exists():
            target.unlink()
        return target
    ad.mkdir(parents=True, exist_ok=True)
    launcher = shutil.which("hybristick-linux") or str(Path.home() / ".local" / "bin" / "hybristick-linux")
    exec_cmd = f"{launcher} --minimized" if minimized else launcher
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=HybriStick Linux\n"
        "Comment=Gamepad Deadzone Shaper, Macros & Overlay HUD\n"
        f"Exec={exec_cmd}\n"
        "Icon=hybristick-linux\n"
        "Terminal=false\n"
        "Categories=Utility;Game;\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    tmp = target.with_suffix(".desktop.tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)
    return target
