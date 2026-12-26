"""v3.1.0 backend services for HybriStick Linux:
- H5: USB Polling Rate Inspector & Linux usbhid.jspoll status check
- J5: Session Telemetry History & Progress Log persistence
- L4: One-Click GitHub Gist Profile Sync (export & import via gh CLI / URL)
- L1: Curated Pro Preset Library templates
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any
from urllib.request import urlopen

from math_engine import StickConfig, TriggerConfig
from profiles import Profile, decode_profile_share_code, encode_profile_share_code


# ---------------------------------------------------------------------------
# H5: USB Polling Rate Inspector & Overclock Status
# ---------------------------------------------------------------------------

def inspect_usb_polling_status(
    measured_hz: float = 0.0,
    jspoll_path: Path = Path("/sys/module/usbhid/parameters/jspoll"),
) -> dict[str, Any]:
    """Classify measured polling Hz tier and inspect Linux kernel usbhid.jspoll parameter."""
    jspoll_val: int | None = None
    if jspoll_path.is_file():
        try:
            jspoll_val = int(jspoll_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            jspoll_val = None

    if measured_hz >= 850:
        tier = "1000 Hz (Pro / 1 ms)"
    elif measured_hz >= 420:
        tier = "500 Hz (Competitive / 2 ms)"
    elif measured_hz >= 210:
        tier = "250 Hz (Standard / 4 ms)"
    elif measured_hz > 10:
        tier = "125 Hz (Legacy / 8 ms)"
    else:
        tier = "Idle (Move stick to measure)"

    tip = (
        "Already at 1000 Hz (1 ms)!"
        if measured_hz >= 850
        else "Tip: Add `usbhid.jspoll=1` to your kernel cmdline (GRUB / systemd-boot) to request 1000 Hz USB polling."
    )
    return {
        "measured_hz": round(measured_hz, 1),
        "tier": tier,
        "jspoll": jspoll_val,
        "tip": tip,
    }


# ---------------------------------------------------------------------------
# J5: Session Telemetry History & Progress Log
# ---------------------------------------------------------------------------

class SessionHistoryStore:
    """Persists per-session telemetry averages to ~/.config/hybristick-linux/session_history.json."""

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            xdg = os.environ.get("XDG_CONFIG_HOME")
            base = Path(xdg) if xdg else (Path.home() / ".config")
            path = base / "hybristick-linux" / "session_history.json"
        self.path = path

    def load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def append_session(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        rows = self.load()
        rec = dict(entry)
        rec.setdefault("timestamp", datetime.now().strftime("%Y-%m-%d %H:%M"))
        rows.insert(0, rec)
        rows = rows[:60]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        return rows


# ---------------------------------------------------------------------------
# L4: One-Click GitHub Gist Profile Sync
# ---------------------------------------------------------------------------

def export_profile_to_gist(profile: Profile) -> str:
    """Publish a Profile JSON to an unlisted GitHub Gist via `gh gist create` and return the URL."""
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("GitHub CLI (`gh`) is not installed or not in PATH.")
    payload = json.dumps(profile.to_dict(), indent=2) + "\n"
    fname = f"hybristick-{profile.name.lower().replace(' ', '-')}.json"
    res = subprocess.run(
        [gh, "gist", "create", "-", "-f", fname, "-d", f"HybriStick Linux Profile: {profile.name}"],
        input=payload.encode("utf-8"),
        capture_output=True,
        timeout=15,
    )
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="ignore").strip() or "gh gist create failed"
        raise RuntimeError(err)
    return res.stdout.decode("utf-8", errors="ignore").strip().splitlines()[-1]


def import_profile_from_gist(url_or_code: str) -> Profile:
    """Import a Profile from a GitHub Gist raw URL, Gist page URL, or HYBRI1: share code."""
    txt = str(url_or_code or "").strip()
    if txt.startswith("HYBRI1:"):
        return decode_profile_share_code(txt)
    if not txt.startswith(("http://", "https://")):
        raise ValueError("Enter a valid GitHub Gist URL (https://gist.github.com/...) or HYBRI1: code.")
    raw_url = txt
    if "gist.github.com" in txt and "/raw" not in txt:
        raw_url = txt.rstrip("/") + "/raw"
    with urlopen(raw_url, timeout=10) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Gist did not contain a valid HybriStick profile JSON.")
    data["builtin"] = False
    return Profile.from_dict(data, fallback_name="Gist Profile")


# ---------------------------------------------------------------------------
# L1: Curated Pro Preset Library Templates
# ---------------------------------------------------------------------------

def build_pro_preset_catalog() -> list[Profile]:
    """Return 6 curated pro templates for the Preset Browser (L1)."""
    return [
        Profile(
            name="RLCS Square Comp",
            description="Classic 1.00 Square outer boundary, 0.05 hybrid inner deadzone, snappy 1.00 linear curve & RT hair-trigger.",
            left_stick=StickConfig(inner_shape="hybrid", inner_deadzone=0.05, inner_hybrid_blend=0.10, outer_shape="hybrid", square_blend=1.0, square_edge_width=0.35),
            right_stick=StickConfig(inner_deadzone=0.08),
            rt_trigger=TriggerConfig(hair_trigger=True, hair_threshold=0.08),
        ),
        Profile(
            name="Linear Micro-Dribble",
            description="Ultra-clean 0.04 circle deadzone with gentle 1.25 curve and 0.12 center smoothing for ground & flick control.",
            left_stick=StickConfig(inner_shape="circle", inner_deadzone=0.04, outer_shape="hybrid", square_blend=0.65, curve_exponent=1.25, center_smoothing=0.12),
            right_stick=StickConfig(inner_deadzone=0.08),
        ),
        Profile(
            name="High-Sens Freestyle",
            description="Fast 0.82 curve exponent, 0.12 outer deadzone, and boosted 1.12× Y-axis aerial pitch for rapid resets.",
            left_stick=StickConfig(inner_shape="hybrid", inner_deadzone=0.04, outer_deadzone=0.12, outer_shape="square", square_blend=1.0, curve_exponent=0.82, y_outer_scale=1.12),
            right_stick=StickConfig(inner_deadzone=0.07),
        ),
        Profile(
            name="Separate X/Y Aerial Control",
            description="G2 Separate X/Y curves: crisp 0.95 X steering paired with smooth 1.40 Y aerial pitch.",
            left_stick=StickConfig(inner_shape="hybrid", inner_deadzone=0.05, outer_shape="hybrid", square_blend=0.85, use_separate_xy_curves=True, curve_exponent_x=0.95, curve_exponent_y=1.40),
            right_stick=StickConfig(inner_deadzone=0.08),
        ),
        Profile(
            name="Anti-Drift Worn Controller",
            description="Live Drift Guard enabled, 0.10 inner deadzone, 0.10 outer deadzone to restore full 100% reach on older sticks.",
            left_stick=StickConfig(inner_shape="circle", inner_deadzone=0.10, outer_deadzone=0.10, live_drift_guard=True, outer_shape="hybrid", square_blend=0.80),
            right_stick=StickConfig(inner_deadzone=0.12, live_drift_guard=True),
        ),
        Profile(
            name="FPS Precision Aim",
            description="Smooth 1.65 precision curve on Right Stick with 0.04 anti-deadzone and 0.15 center smoothing.",
            left_stick=StickConfig(inner_deadzone=0.06, outer_shape="circle"),
            right_stick=StickConfig(inner_deadzone=0.05, anti_deadzone=0.04, curve_exponent=1.65, center_smoothing=0.15),
            right_stick_enabled=True,
        ),
    ]
