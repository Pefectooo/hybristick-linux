"""Studio-grade Vector Gamepad Overlay HUD for HybriStick Linux.

Supports PS5 DualSense, PS4 DualShock 4, and Xbox One / Series X layouts across
3 visual styles (Obsidian Matte, Esports White, Minimal Outline), with:
- Seamlessly connected shoulder bumpers & low-profile progressive triggers
- Native Wayland/X11 window dragging (`startSystemMove`)
- Automatic KDE Plasma 6 Wayland KWin Always-On-Top rule (`kwinrulesrc` + `qdbus6`)
- Flat, parent-anchored right-click context menu that never clips off-screen
"""

from __future__ import annotations

from collections import deque
import configparser
import ctypes
import math
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

from PyQt6 import sip
from PyQt6.QtCore import QMargins, QPoint, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import QMenu, QWidget

HUD_WINDOW_TITLE = "HybriStick Gamepad HUD"

HUD_LAYOUTS: tuple[tuple[str, str], ...] = (
    ("ps5", "PS5 DualSense"),
    ("ps4", "PS4 DualShock 4"),
    ("xbox", "Xbox One / Series"),
    ("xbox360", "Xbox 360"),
    ("switch_pro", "Switch Pro"),
)

HUD_STYLES: tuple[tuple[str, str], ...] = (
    ("obsidian", "Obsidian Matte"),
    ("white", "Esports White"),
    ("outline", "Minimal Outline"),
    ("pastel", "Neon Pastel"),
    ("midnight", "Midnight Cobalt"),
    ("crimson", "Crimson Carbon"),
    ("sunset", "Solar Sunset"),
    ("stealth", "Smoked Glass"),
)

# Linux evdev button codes
_BTN_SOUTH = 304   # A / Cross
_BTN_EAST = 305    # B / Circle
_BTN_NORTH = 307   # X (Xbox) / Triangle (PS)
_BTN_WEST = 308    # Y (Xbox) / Square (PS)
_BTN_TL = 310      # LB / L1
_BTN_TR = 311      # RB / R1
_BTN_SELECT = 314  # View / Share
_BTN_START = 315   # Menu / Options
_BTN_MODE = 316    # Guide / PS
_BTN_THUMBL = 317  # L3
_BTN_THUMBR = 318  # R3
_BTN_DPAD_UP = 544
_BTN_DPAD_DOWN = 545
_BTN_DPAD_LEFT = 546
_BTN_DPAD_RIGHT = 547


def ensure_kde_hud_always_on_top_rule(config_path: Path | None = None) -> bool:
    """Install a targeted KWin rule so the HUD stays above borderless games on KDE Wayland.

    Wayland's xdg-shell ignores Qt's WindowStaysOnTopHint; KWin enforces Keep Above
    via `~/.config/kwinrulesrc` + `qdbus6 org.kde.KWin /KWin reconfigure`.
    Returns True if a rule is present/installed cleanly, False on non-KDE sessions.
    """
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if config_path is None and "kde" not in desktop and "plasma" not in desktop and not os.environ.get("KDE_FULL_SESSION"):
        return False

    rc_path = config_path or (Path.home() / ".config" / "kwinrulesrc")
    rc_path.parent.mkdir(parents=True, exist_ok=True)

    cfg = configparser.ConfigParser(interpolation=None)
    cfg.optionxform = str  # preserve exact KWin key casing
    if rc_path.is_file():
        try:
            cfg.read(rc_path, encoding="utf-8")
        except Exception:
            pass

    rule_desc = "HybriStick Gamepad HUD Always-On-Top"
    existing_sec = None
    for sec in cfg.sections():
        if sec == "General":
            continue
        if cfg.get(sec, "Description", fallback="") == rule_desc:
            existing_sec = sec
            break

    changed = False
    if existing_sec is None:
        sec_id = str(uuid.uuid4())
        cfg[sec_id] = {
            "Description": rule_desc,
            "title": HUD_WINDOW_TITLE,
            "titlematch": "1",
            "above": "true",
            "aboverule": "2",
            "skiptaskbar": "true",
            "skiptaskbarrule": "2",
            "skippager": "true",
            "skippagerrule": "2",
            "noborder": "true",
            "noborderrule": "2",
        }
        if "General" not in cfg:
            cfg["General"] = {}
        raw_rules = [r.strip() for r in cfg["General"].get("rules", "").split(",") if r.strip()]
        if sec_id not in raw_rules:
            raw_rules.append(sec_id)
        cfg["General"]["rules"] = ",".join(raw_rules)
        cfg["General"]["count"] = str(len(raw_rules))
        changed = True

    if changed:
        tmp = rc_path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            cfg.write(fh, space_around_delimiters=False)
        tmp.replace(rc_path)

    if config_path is None:
        qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
        if qdbus:
            try:
                subprocess.run(
                    [qdbus, "org.kde.KWin", "/KWin", "reconfigure"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                )
            except Exception:
                pass
    return True


class _LayerShellHelper:
    """Safe ctypes binding to KDE/Qt6 `libLayerShellQtInterface.so.6` (`wlr-layer-shell`).

    On Wayland compositors that implement `zwlr_layer_shell_v1` (KDE Plasma 6,
    Hyprland, Sway, etc.), placing the HUD on `LayerOverlay (3)` guarantees it
    renders above borderless and fullscreen games AND preserves exact `(x, y)`
    positioning via `AnchorTop | AnchorLeft` margins across lock/unlock toggles.
    Falls back cleanly (no-op) on X11, offscreen tests, or systems without the lib.
    """

    LAYER_OVERLAY = 3
    ANCHOR_TOP_LEFT = 1 | 4  # AnchorTop | AnchorLeft
    KB_NONE = 0

    _lib = None
    _checked = False

    @classmethod
    def _load(cls):
        if cls._checked:
            return cls._lib
        cls._checked = True
        app = QGuiApplication.instance()
        if app is None or not app.platformName().startswith("wayland"):
            return None
        try:
            lib = ctypes.CDLL("libLayerShellQtInterface.so.6")
            lib._ZN12LayerShellQt6Window3getEP7QWindow.argtypes = [ctypes.c_void_p]
            lib._ZN12LayerShellQt6Window3getEP7QWindow.restype = ctypes.c_void_p
            lib._ZN12LayerShellQt6Window8setLayerENS0_5LayerE.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib._ZN12LayerShellQt6Window10setAnchorsE6QFlagsINS0_6AnchorEE.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib._ZN12LayerShellQt6Window10setMarginsERK8QMargins.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lib._ZN12LayerShellQt6Window16setExclusiveZoneEi.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib._ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_21KeyboardInteractivityE.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
            ]
            lib._ZN12LayerShellQt6Window17setActivateOnShowEb.argtypes = [ctypes.c_void_p, ctypes.c_bool]
            lib._ZN12LayerShellQt6Window9setScreenEP7QScreen.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lib._ZN12LayerShellQt6Window26setWantsToBeOnActiveScreenEb.argtypes = [ctypes.c_void_p, ctypes.c_bool]
            cls._lib = lib
        except Exception:
            cls._lib = None
        return cls._lib

    @classmethod
    def is_available(cls) -> bool:
        return cls._load() is not None

    @classmethod
    def attach(cls, qwindow, x: int, y: int, target_screen=None) -> bool:
        lib = cls._load()
        if lib is None or qwindow is None:
            return False
        try:
            if target_screen is not None:
                qwindow.setScreen(target_screen)
            lsw = lib._ZN12LayerShellQt6Window3getEP7QWindow(sip.unwrapinstance(qwindow))
            if not lsw:
                return False
            if target_screen is not None:
                lib._ZN12LayerShellQt6Window26setWantsToBeOnActiveScreenEb(lsw, False)
                lib._ZN12LayerShellQt6Window9setScreenEP7QScreen(lsw, sip.unwrapinstance(target_screen))
            lib._ZN12LayerShellQt6Window8setLayerENS0_5LayerE(lsw, cls.LAYER_OVERLAY)
            lib._ZN12LayerShellQt6Window10setAnchorsE6QFlagsINS0_6AnchorEE(lsw, cls.ANCHOR_TOP_LEFT)
            m = QMargins(int(x), int(y), 0, 0)
            lib._ZN12LayerShellQt6Window10setMarginsERK8QMargins(lsw, sip.unwrapinstance(m))
            lib._ZN12LayerShellQt6Window16setExclusiveZoneEi(lsw, -1)
            lib._ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_21KeyboardInteractivityE(lsw, cls.KB_NONE)
            lib._ZN12LayerShellQt6Window17setActivateOnShowEb(lsw, False)
            return True
        except Exception:
            return False

    @classmethod
    def set_margins(cls, qwindow, x: int, y: int) -> bool:
        lib = cls._load()
        if lib is None or qwindow is None:
            return False
        try:
            lsw = lib._ZN12LayerShellQt6Window3getEP7QWindow(sip.unwrapinstance(qwindow))
            if not lsw:
                return False
            m = QMargins(int(x), int(y), 0, 0)
            lib._ZN12LayerShellQt6Window10setMarginsERK8QMargins(lsw, sip.unwrapinstance(m))
            return True
        except Exception:
            return False


class FreeplayHudWindow(QWidget):
    """Frameless, translucent, always-on-top studio-grade vector Gamepad Overlay HUD."""

    position_changed = pyqtSignal(int, int)
    settings_changed = pyqtSignal(str, str, float, bool)
    opacity_changed = pyqtSignal(float)
    extras_changed = pyqtSignal(bool, bool, bool)  # (trails, ips, ripples)

    BASE_W = 340
    BASE_H = 262

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(None)
        self._click_through = False
        self._drag_offset: QPoint | None = None
        self._drag_press_local: QPoint | None = None
        self._layer_shell_active = False
        self._target_screen = None
        self._hud_x = 120
        self._hud_y = 120
        self._has_custom_pos = False
        self._layout_key = "ps5"      # ps5 | ps4 | xbox
        self._style_key = "obsidian"  # obsidian | white | outline | pastel | midnight | crimson | sunset | stealth
        self._scale = 1.0
        self._opacity = 1.0
        self._accent = QColor("#FF2E4C")
        self._button_colors: dict[str, QColor] = {}  # N4: per-button custom glow colors
        self._show_trails = False
        self._show_ips = False
        self._anim_ripples = False
        self._center_logo_path = ""
        self._center_logo_pix: QPixmap | None = None
        self._ripples: list[tuple[float, float, float, QColor]] = []  # (x, y, start_t, color)
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._on_anim_tick)
        # N5: Auto-hide on idle & game-focus only suppression
        self._user_enabled = False
        self._idle_hide_seconds = 0
        self._idle_hidden = False
        self._focus_suppressed = False
        self._last_activity_ts = time.monotonic()
        self._idle_timer = QTimer(self)
        self._idle_timer.setInterval(400)
        self._idle_timer.timeout.connect(self._on_idle_tick)
        self._inner_dz_hint = 0.05
        self._custom_skins: dict[str, dict[str, str]] = {}
        self._l_trail: deque[tuple[float, float]] = deque(maxlen=14)
        self._r_trail: deque[tuple[float, float]] = deque(maxlen=14)
        self._press_times: deque[float] = deque(maxlen=128)
        self._total_presses: int = 0

        # Live controller state (Cartesian Y-up for sticks)
        self._lx = 0.0
        self._ly = 0.0
        self._rx = 0.0
        self._ry = 0.0
        self._lt = 0.0
        self._rt = 0.0
        self._buttons: frozenset[int] = frozenset()
        self._hat_x = 0
        self._hat_y = 0
        self._profile_name = ""
        self._macro_name = ""

        self.setWindowTitle(HUD_WINDOW_TITLE)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._apply_scale()
        self._init_default_position()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._apply_window_flags()

    def _init_default_position(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self._hud_x = max(24, geo.width() - self.width() - 48)
            self._hud_y = max(24, geo.height() - self.height() - 48)

    def set_target_screen(self, screen) -> None:
        """Pin the HUD to the same monitor/QScreen as the main window."""
        self._target_screen = screen
        if screen is None:
            return
        if not self._has_custom_pos:
            geo = screen.availableGeometry()
            self._hud_x = max(24, geo.width() - self.width() - 48)
            self._hud_y = max(24, geo.height() - self.height() - 48)
        if _LayerShellHelper.is_available():
            was_vis = self.isVisible()
            if was_vis:
                self.hide()
            self._attach_layer_shell()
            if was_vis:
                self.show()
        else:
            wh = self.windowHandle()
            if wh is not None:
                wh.setScreen(screen)

    def _clamp_pos(self, x: int, y: int) -> tuple[int, int]:
        screen = self._target_screen or self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return (max(0, int(x)), max(0, int(y)))
        geo = screen.geometry()
        max_x = max(0, geo.width() - self.width())
        max_y = max(0, geo.height() - self.height())
        return (max(0, min(max_x, int(x))), max(0, min(max_y, int(y))))

    def _attach_layer_shell(self) -> bool:
        if not _LayerShellHelper.is_available():
            self._layer_shell_active = False
            return False
        self.winId()
        wh = self.windowHandle()
        cx, cy = self._clamp_pos(self._hud_x, self._hud_y)
        self._hud_x, self._hud_y = cx, cy
        ok = _LayerShellHelper.attach(wh, cx, cy, target_screen=self._target_screen)
        self._layer_shell_active = ok
        return ok

    def move(self, *args) -> None:  # type: ignore[override]
        if len(args) == 1 and isinstance(args[0], QPoint):
            nx, ny = int(args[0].x()), int(args[0].y())
        elif len(args) == 2:
            nx, ny = int(args[0]), int(args[1])
        else:
            super().move(*args)
            return
        nx, ny = self._clamp_pos(nx, ny)
        self._hud_x, self._hud_y = nx, ny
        self._has_custom_pos = True
        if self._layer_shell_active:
            _LayerShellHelper.set_margins(self.windowHandle(), nx, ny)
            self.update()
        else:
            super().move(nx, ny)

    def showEvent(self, event) -> None:
        if _LayerShellHelper.is_available() and not self._layer_shell_active:
            self._attach_layer_shell()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        if self._anim_timer.isActive():
            self._anim_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        if self._anim_timer.isActive():
            self._anim_timer.stop()
        if self._idle_timer.isActive():
            self._idle_timer.stop()
        super().closeEvent(event)

    def _apply_scale(self) -> None:
        s = max(0.65, min(1.50, float(self._scale)))
        self._scale = s
        self.setFixedSize(int(round(self.BASE_W * s)), int(round(self.BASE_H * s)))

    def _apply_window_flags(self) -> None:
        was_vis = self.isVisible()
        if was_vis and not self._layer_shell_active:
            # Capture current screen position before Qt recreates the window on X11
            p = self.pos()
            if p.x() != 0 or p.y() != 0 or self._has_custom_pos:
                self._hud_x, self._hud_y = int(p.x()), int(p.y())
        flags = (
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus
        self.setWindowFlags(flags)
        if _LayerShellHelper.is_available():
            self._attach_layer_shell()
        if was_vis:
            if not self._layer_shell_active:
                super().move(self._hud_x, self._hud_y)
            self.show()
            if not self._layer_shell_active:
                super().move(self._hud_x, self._hud_y)
            self.raise_()

    def set_layout_key(self, key: str) -> None:
        valid = {k for k, _ in HUD_LAYOUTS}
        if key in valid and key != self._layout_key:
            self._layout_key = key
            self.update()

    def set_center_logo(self, path: str) -> None:
        clean = str(path or "").strip()
        if clean == self._center_logo_path:
            return
        self._center_logo_path = clean
        if clean and Path(clean).is_file():
            pix = QPixmap(clean)
            self._center_logo_pix = pix if not pix.isNull() else None
        else:
            self._center_logo_pix = None
        self.update()

    def set_anim_ripples(self, enabled: bool) -> None:
        want = bool(enabled)
        if want != self._anim_ripples:
            self._anim_ripples = want
            if not want:
                self._ripples.clear()
                self._anim_timer.stop()
            elif self.isVisible():
                self._anim_timer.start()
            self.update()

    def _on_anim_tick(self) -> None:
        now = time.monotonic()
        self._ripples = [r for r in self._ripples if (now - r[2]) < 0.34]
        if not self._ripples and not (self._anim_ripples and self._style_key in ("outline", "pastel")):
            self._anim_timer.stop()
        if self.isVisible():
            self.update()

    def set_style_key(self, key: str) -> None:
        valid = {k for k, _ in HUD_STYLES} | set(self._custom_skins.keys())
        if key in valid and key != self._style_key:
            self._style_key = key
            self.update()

    def set_custom_skins(self, skins: dict[str, dict[str, str]]) -> None:
        self._custom_skins = dict(skins or {})
        self.update()

    def set_show_trails(self, enabled: bool) -> None:
        want = bool(enabled)
        if want != self._show_trails:
            self._show_trails = want
            if not want:
                self._l_trail.clear()
                self._r_trail.clear()
            self.update()

    def set_show_ips(self, enabled: bool) -> None:
        want = bool(enabled)
        if want != self._show_ips:
            self._show_ips = want
            self.update()

    def set_inner_deadzone_hint(self, dz: float) -> None:
        self._inner_dz_hint = max(0.0, min(0.40, float(dz)))

    def set_scale(self, scale: float) -> None:
        clamped = max(0.65, min(1.50, float(scale)))
        if abs(clamped - self._scale) > 0.01:
            self._scale = clamped
            self._apply_scale()
            self.update()

    def set_click_through(self, locked: bool) -> None:
        want = bool(locked)
        if want == self._click_through:
            return
        self._click_through = want
        self.setCursor(Qt.CursorShape.ArrowCursor if want else Qt.CursorShape.OpenHandCursor)
        self._apply_window_flags()
        self.update()

    def is_click_through(self) -> bool:
        return self._click_through

    def set_opacity(self, opacity: float) -> None:
        clamped = max(0.35, min(1.00, float(opacity)))
        if abs(clamped - self._opacity) > 0.005:
            self._opacity = clamped
            self.update()

    def opacity(self) -> float:
        return self._opacity

    def reset_position(self) -> None:
        """Reset HUD to default bottom-right corner of the active target screen."""
        self._has_custom_pos = False
        screen = self._target_screen or self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            nx = max(24, geo.width() - self.width() - 48)
            ny = max(24, geo.height() - self.height() - 48)
        else:
            nx, ny = 120, 120
        self.move(nx, ny)
        self.position_changed.emit(int(self._hud_x), int(self._hud_y))

    def set_accent_color(self, hex_color: str) -> None:
        col = QColor(hex_color)
        if col.isValid() and col != self._accent:
            self._accent = col
            self.update()

    def set_button_colors(self, mapping: dict[str, str]) -> None:
        """N4: Set per-button custom glow colors (keys: a,b,x,y,lb,rb,lt,rt,l3,r3,dpad,select,start,guide)."""
        parsed: dict[str, QColor] = {}
        for k, v in (mapping or {}).items():
            c = QColor(str(v))
            if c.isValid():
                parsed[str(k).lower()] = c
        self._button_colors = parsed
        if self.isVisible():
            self.update()

    def button_colors_hex(self) -> dict[str, str]:
        return {k: c.name() for k, c in self._button_colors.items()}

    def _btn_color(self, key: str, fallback: QColor) -> QColor:
        return self._button_colors.get(key, fallback)

    def set_user_enabled(self, enabled: bool) -> None:
        """N5: Track whether user toggled HUD ON; reconciles with idle-hide & focus suppression."""
        self._user_enabled = bool(enabled)
        if self._user_enabled:
            self._last_activity_ts = time.monotonic()
            self._idle_hidden = False
            if self._idle_hide_seconds > 0 and not self._idle_timer.isActive():
                self._idle_timer.start()
        else:
            if self._idle_timer.isActive():
                self._idle_timer.stop()
        self._sync_visibility()

    def set_idle_hide_seconds(self, seconds: int) -> None:
        """N5: Auto-hide HUD after N seconds of inactivity (0 = disabled)."""
        self._idle_hide_seconds = max(0, min(120, int(seconds)))
        self._last_activity_ts = time.monotonic()
        self._idle_hidden = False
        if self._idle_hide_seconds > 0 and self._user_enabled:
            if not self._idle_timer.isActive():
                self._idle_timer.start()
        else:
            if self._idle_timer.isActive():
                self._idle_timer.stop()
        self._sync_visibility()

    def set_focus_suppressed(self, suppressed: bool) -> None:
        """N5: Hide HUD when Game-Focus Only mode is active and target game is unfocused."""
        sup = bool(suppressed)
        if sup != self._focus_suppressed:
            self._focus_suppressed = sup
            self._sync_visibility()

    def _sync_visibility(self) -> None:
        should_show = self._user_enabled and (not self._idle_hidden) and (not self._focus_suppressed)
        if should_show and not self.isVisible():
            self.show()
        elif not should_show and self.isVisible():
            self.hide()

    def _on_idle_tick(self) -> None:
        if not self._user_enabled or self._idle_hide_seconds <= 0:
            self._idle_timer.stop()
            return
        if (time.monotonic() - self._last_activity_ts) >= float(self._idle_hide_seconds):
            if not self._idle_hidden:
                self._idle_hidden = True
                self._sync_visibility()

    def set_controller_state(
        self,
        *,
        lx: float = 0.0,
        ly: float = 0.0,
        rx: float = 0.0,
        ry: float = 0.0,
        lt: float = 0.0,
        rt: float = 0.0,
        active_buttons: tuple[int, ...] = (),
        hat_x: int = 0,
        hat_y: int = 0,
        profile_name: str = "",
        macro_name: str = "",
    ) -> None:
        bset = frozenset(active_buttons)
        changed = (
            abs(lx - self._lx) > 0.004
            or abs(ly - self._ly) > 0.004
            or abs(rx - self._rx) > 0.004
            or abs(ry - self._ry) > 0.004
            or abs(lt - self._lt) > 0.008
            or abs(rt - self._rt) > 0.008
            or bset != self._buttons
            or hat_x != self._hat_x
            or hat_y != self._hat_y
            or profile_name != self._profile_name
            or macro_name != self._macro_name
        )
        if not changed:
            return
        newly_pressed = bset - self._buttons
        # N5: Wake from idle auto-hide on meaningful controller activity
        if (
            newly_pressed
            or abs(lx) > 0.06
            or abs(ly) > 0.06
            or abs(rx) > 0.06
            or abs(ry) > 0.06
            or lt > 0.04
            or rt > 0.04
            or hat_x != 0
            or hat_y != 0
        ):
            self._last_activity_ts = time.monotonic()
            if self._idle_hidden and self._user_enabled:
                self._idle_hidden = False
                self._sync_visibility()
        if newly_pressed:
            now_s = time.monotonic()
            for bcode in newly_pressed:
                self._press_times.append(now_s)
                self._total_presses += 1
                if self._anim_ripples:
                    bx, by, bkey = self._button_ripple_info(bcode)
                    if bx > 0:
                        rcol = self._btn_color(bkey, self._accent)
                        self._ripples.append((bx, by, now_s, rcol))
                        if self.isVisible() and not self._anim_timer.isActive():
                            self._anim_timer.start()
        self._lx = max(-1.0, min(1.0, lx))
        self._ly = max(-1.0, min(1.0, ly))
        self._rx = max(-1.0, min(1.0, rx))
        self._ry = max(-1.0, min(1.0, ry))
        if self._show_trails:
            self._l_trail.append((self._lx, self._ly))
            self._r_trail.append((self._rx, self._ry))
        self._lt = max(0.0, min(1.0, lt))
        self._rt = max(0.0, min(1.0, rt))
        self._buttons = bset
        self._hat_x = hat_x
        self._hat_y = hat_y
        self._profile_name = profile_name
        self._macro_name = macro_name
        if self.isVisible():
            self.update()

    def set_state(
        self,
        raw_x: float,
        raw_y: float,
        out_x: float,
        out_y: float,
        profile_name: str = "",
        macro_name: str = "",
    ) -> None:
        self.set_controller_state(
            lx=out_x,
            ly=out_y,
            profile_name=profile_name,
            macro_name=macro_name,
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._click_through:
            super().mousePressEvent(event)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._layer_shell_active:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self._drag_press_local = event.position().toPoint()
                event.accept()
                return
            wh = self.windowHandle()
            if wh is not None and wh.startSystemMove():
                event.accept()
                return
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._open_context_menu(event.position().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._layer_shell_active and self._drag_press_local is not None and not self._click_through:
            cur = event.position().toPoint()
            delta = cur - self._drag_press_local
            if delta.x() != 0 or delta.y() != 0:
                nx, ny = self._clamp_pos(self._hud_x + delta.x(), self._hud_y + delta.y())
                if nx != self._hud_x or ny != self._hud_y:
                    self._hud_x, self._hud_y = nx, ny
                    self._has_custom_pos = True
                    _LayerShellHelper.set_margins(self.windowHandle(), nx, ny)
                    self.update()
            event.accept()
            return
        if self._drag_offset is not None and not self._click_through:
            pos = event.globalPosition().toPoint() - self._drag_offset
            self.move(pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_press_local is not None:
            self._drag_press_local = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.position_changed.emit(int(self._hud_x), int(self._hud_y))
            event.accept()
            return
        if self._drag_offset is not None:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            g = self.geometry()
            self._hud_x, self._hud_y = int(g.x()), int(g.y())
            self.position_changed.emit(int(g.x()), int(g.y()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if self.isVisible() and not self._layer_shell_active:
            g = self.geometry()
            self._hud_x, self._hud_y = int(g.x()), int(g.y())
            self.position_changed.emit(int(g.x()), int(g.y()))

    def _open_context_menu(self, local_pos: QPoint) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #13151C; border: 1px solid #2E3548; border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 5px 14px; border-radius: 5px; color: #E8ECF5; font-size: 12px; }"
            "QMenu::item:selected { background-color: #FF2E4C; color: #FFFFFF; }"
            "QMenu::separator { height: 1px; background: #232734; margin: 4px 8px; }"
        )

        hdr1 = menu.addAction("── Controller Layout ──")
        hdr1.setEnabled(False)
        for key, label in HUD_LAYOUTS:
            act = menu.addAction(f"{'● ' if self._layout_key == key else '   '}{label}")
            act.triggered.connect(lambda _c=False, k=key: self._pick_option(layout=k))

        menu.addSeparator()
        hdr2 = menu.addAction("── Visual Style ──")
        hdr2.setEnabled(False)
        for key, label in HUD_STYLES:
            act = menu.addAction(f"{'● ' if self._style_key == key else '   '}{label}")
            act.triggered.connect(lambda _c=False, k=key: self._pick_option(style=k))
        for skey in sorted(self._custom_skins.keys()):
            slabel = f"★ {skey.replace('custom:', '')}"
            act = menu.addAction(f"{'● ' if self._style_key == skey else '   '}{slabel}")
            act.triggered.connect(lambda _c=False, k=skey: self._pick_option(style=k))

        menu.addSeparator()
        hdr3 = menu.addAction("── Overlay Size ──")
        hdr3.setEnabled(False)
        for val, label in ((0.75, "Compact (75%)"), (1.0, "Normal (100%)"), (1.25, "Large (125%)")):
            act = menu.addAction(f"{'● ' if abs(self._scale - val) < 0.05 else '   '}{label}")
            act.triggered.connect(lambda _c=False, v=val: self._pick_option(scale=v))

        menu.addSeparator()
        hdr4 = menu.addAction("── Opacity ──")
        hdr4.setEnabled(False)
        for ov, label in ((1.0, "100% (Solid)"), (0.80, "80%"), (0.60, "60%"), (0.45, "45% (Ghost)")):
            act = menu.addAction(f"{'● ' if abs(self._opacity - ov) < 0.05 else '   '}{label}")
            act.triggered.connect(lambda _c=False, v=ov: self._pick_opacity(v))

        menu.addSeparator()
        hdr5 = menu.addAction("── Effects ──")
        hdr5.setEnabled(False)
        tr_act = menu.addAction(f"{'✓ ' if self._show_trails else '   '}Stick Trails")
        tr_act.triggered.connect(lambda: self._toggle_extra("trails"))
        ip_act = menu.addAction(f"{'✓ ' if self._show_ips else '   '}IPS Counter")
        ip_act.triggered.connect(lambda: self._toggle_extra("ips"))
        rp_act = menu.addAction(f"{'✓ ' if self._anim_ripples else '   '}Press Ripples")
        rp_act.triggered.connect(lambda: self._toggle_extra("ripples"))

        menu.addSeparator()
        lock_act = menu.addAction("Lock Click-Through (Unlock in Profiles or Tray)")
        lock_act.triggered.connect(lambda: self._pick_option(click_through=True))

        menu.popup(self.mapToGlobal(local_pos))

    def _pick_option(
        self,
        *,
        layout: str | None = None,
        style: str | None = None,
        scale: float | None = None,
        click_through: bool | None = None,
    ) -> None:
        if layout is not None:
            self.set_layout_key(layout)
        if style is not None:
            self.set_style_key(style)
        if scale is not None:
            self.set_scale(scale)
        if click_through is not None:
            self.set_click_through(click_through)
        self.settings_changed.emit(self._layout_key, self._style_key, self._scale, self._click_through)

    def _pick_opacity(self, value: float) -> None:
        self.set_opacity(value)
        self.opacity_changed.emit(self._opacity)

    def _toggle_extra(self, which: str) -> None:
        if which == "trails":
            self.set_show_trails(not self._show_trails)
        elif which == "ips":
            self.set_show_ips(not self._show_ips)
        elif which == "ripples":
            self.set_anim_ripples(not self._anim_ripples)
        self.extras_changed.emit(self._show_trails, self._show_ips, self._anim_ripples)

    # ------------------------------------------------------------------
    # Studio-Grade Vector Controller Rendering (340 x 232 logical canvas)
    # ------------------------------------------------------------------

    def _palette(self) -> dict[str, QColor]:
        acc = self._accent
        if self._style_key in self._custom_skins:
            sk = self._custom_skins[self._style_key]
            def _c(k: str, fb: str, a: int = 250) -> QColor:
                q = QColor(sk.get(k, fb))
                if not q.isValid():
                    q = QColor(fb)
                q.setAlpha(a)
                return q
            pal_c: dict[str, QColor] = {
                "body_top": _c("body_top", "#2e3548", 250),
                "body_bot": _c("body_bot", "#151822", 252),
                "trim_top": _c("trim", "#1b1f2c", 252),
                "trim_bot": _c("trim", "#11141d", 252),
                "border": _c("border", "#7c89a8", 225),
                "inner_hi": QColor(255, 255, 255, 70),
                "well": QColor(12, 14, 20, 248),
                "btn_top": QColor(36, 40, 52, 250),
                "btn_bot": QColor(18, 21, 28, 252),
                "btn_border": _c("border", "#7c89a8", 210),
                "btn_fg": QColor(240, 244, 252),
                "stick_top": _c("stick", "#eef2fa", 255),
                "stick_bot": _c("stick", "#c8d0e0", 255).darker(118),
                "accent": acc,
            }
            if sk.get("body_mid"):
                pal_c["body_mid"] = _c("body_mid", "#222738", 250)
            return pal_c
        if self._style_key == "white":
            return {
                "body_top": QColor(246, 248, 252, 250),
                "body_bot": QColor(210, 216, 228, 250),
                "trim_top": QColor(34, 38, 48, 252),
                "trim_bot": QColor(18, 20, 27, 252),
                "border": QColor(156, 165, 184, 235),
                "inner_hi": QColor(255, 255, 255, 175),
                "well": QColor(20, 23, 31, 250),
                "btn_top": QColor(42, 47, 60, 250),
                "btn_bot": QColor(22, 25, 34, 250),
                "btn_border": QColor(95, 104, 126, 215),
                "btn_fg": QColor(236, 241, 250),
                "stick_top": QColor(252, 253, 255),
                "stick_bot": QColor(212, 218, 230),
                "accent": acc,
            }
        if self._style_key == "outline":
            return {
                "body_top": QColor(12, 14, 20, 125),
                "body_bot": QColor(8, 10, 15, 155),
                "trim_top": QColor(12, 14, 20, 165),
                "trim_bot": QColor(8, 10, 14, 185),
                "border": QColor(acc.red(), acc.green(), acc.blue(), 225),
                "inner_hi": QColor(acc.red(), acc.green(), acc.blue(), 70),
                "well": QColor(10, 12, 18, 195),
                "btn_top": QColor(20, 24, 34, 210),
                "btn_bot": QColor(12, 14, 22, 220),
                "btn_border": QColor(acc.red(), acc.green(), acc.blue(), 160),
                "btn_fg": QColor(235, 240, 250),
                "stick_top": QColor(240, 244, 252, 240),
                "stick_bot": QColor(190, 198, 216, 240),
                "accent": acc,
            }
        if self._style_key == "pastel":
            return {
                "body_top": QColor(255, 78, 226, 250),
                "body_mid": QColor(186, 152, 255, 250),
                "body_bot": QColor(86, 244, 255, 250),
                "trim_top": QColor(252, 253, 255, 252),
                "trim_bot": QColor(232, 238, 250, 252),
                "border": QColor(255, 255, 255, 210),
                "inner_hi": QColor(255, 255, 255, 165),
                "well": QColor(255, 255, 255, 210),
                "btn_top": QColor(34, 32, 46, 252),
                "btn_bot": QColor(18, 17, 26, 252),
                "btn_border": QColor(255, 255, 255, 195),
                "btn_fg": QColor(255, 255, 255),
                "stick_top": QColor(42, 44, 56),
                "stick_bot": QColor(18, 20, 28),
                "accent": acc,
            }
        if self._style_key == "midnight":
            return {
                "body_top": QColor(32, 68, 138, 250),
                "body_mid": QColor(20, 44, 96, 250),
                "body_bot": QColor(12, 24, 56, 252),
                "trim_top": QColor(14, 22, 44, 252),
                "trim_bot": QColor(8, 13, 28, 252),
                "border": QColor(96, 168, 255, 225),
                "inner_hi": QColor(160, 210, 255, 68),
                "well": QColor(9, 15, 32, 252),
                "btn_top": QColor(26, 46, 92, 252),
                "btn_bot": QColor(14, 24, 50, 252),
                "btn_border": QColor(96, 168, 255, 185),
                "btn_fg": QColor(232, 244, 255),
                "stick_top": QColor(238, 246, 255),
                "stick_bot": QColor(182, 204, 232),
                "accent": acc,
            }
        if self._style_key == "crimson":
            return {
                "body_top": QColor(138, 24, 46, 250),
                "body_mid": QColor(88, 16, 32, 250),
                "body_bot": QColor(34, 12, 20, 252),
                "trim_top": QColor(24, 14, 20, 252),
                "trim_bot": QColor(14, 9, 13, 252),
                "border": QColor(255, 86, 118, 220),
                "inner_hi": QColor(255, 164, 182, 58),
                "well": QColor(16, 10, 14, 252),
                "btn_top": QColor(54, 22, 32, 252),
                "btn_bot": QColor(24, 12, 18, 252),
                "btn_border": QColor(255, 98, 128, 180),
                "btn_fg": QColor(255, 238, 242),
                "stick_top": QColor(250, 244, 246),
                "stick_bot": QColor(204, 188, 194),
                "accent": acc,
            }
        if self._style_key == "sunset":
            return {
                "body_top": QColor(255, 126, 72, 250),
                "body_mid": QColor(236, 62, 134, 250),
                "body_bot": QColor(94, 34, 142, 252),
                "trim_top": QColor(32, 18, 44, 252),
                "trim_bot": QColor(18, 10, 28, 252),
                "border": QColor(255, 208, 160, 215),
                "inner_hi": QColor(255, 236, 204, 110),
                "well": QColor(22, 12, 34, 248),
                "btn_top": QColor(46, 26, 62, 252),
                "btn_bot": QColor(24, 14, 36, 252),
                "btn_border": QColor(255, 182, 140, 195),
                "btn_fg": QColor(255, 246, 242),
                "stick_top": QColor(255, 248, 244),
                "stick_bot": QColor(220, 196, 214),
                "accent": acc,
            }
        if self._style_key == "stealth":
            return {
                "body_top": QColor(24, 28, 38, 178),
                "body_bot": QColor(12, 14, 20, 198),
                "trim_top": QColor(16, 18, 26, 210),
                "trim_bot": QColor(8, 10, 15, 222),
                "border": QColor(140, 152, 178, 165),
                "inner_hi": QColor(255, 255, 255, 42),
                "well": QColor(8, 10, 15, 215),
                "btn_top": QColor(34, 38, 50, 215),
                "btn_bot": QColor(16, 18, 26, 225),
                "btn_border": QColor(130, 142, 168, 170),
                "btn_fg": QColor(232, 238, 248),
                "stick_top": QColor(238, 242, 250, 235),
                "stick_bot": QColor(186, 196, 214, 235),
                "accent": acc,
            }
        # Default: Obsidian Matte
        return {
            "body_top": QColor(50, 54, 66, 250),
            "body_bot": QColor(24, 27, 35, 252),
            "trim_top": QColor(22, 25, 33, 252),
            "trim_bot": QColor(12, 14, 20, 252),
            "border": QColor(84, 92, 114, 225),
            "inner_hi": QColor(255, 255, 255, 36),
            "well": QColor(12, 14, 20, 252),
            "btn_top": QColor(40, 44, 56, 252),
            "btn_bot": QColor(20, 23, 31, 252),
            "btn_border": QColor(94, 102, 126, 220),
            "btn_fg": QColor(228, 234, 248),
            "stick_top": QColor(248, 250, 255),
            "stick_bot": QColor(204, 212, 226),
            "accent": acc,
        }

    def _build_body_path(self) -> QPainterPath:
        """Build authentic sculpted controller silhouette in 340x232 logical coordinates."""
        path = QPainterPath()
        if self._layout_key == "xbox":
            # 1:1 Xbox One / Series silhouette replica (triggers & bumpers untouched at top shoulders):
            # authentic ~0.64 H/W aspect ratio, taller sculpted grips with rounded teardrop tips,
            # sleek lower bridge at y=174, widest flanks low on the grips
            path.moveTo(106, 44)
            path.cubicTo(118, 44, 124, 47, 136, 47)
            path.lineTo(204, 47)
            path.cubicTo(216, 47, 222, 44, 234, 44)
            path.cubicTo(264, 44, 286, 62, 298, 94)
            path.cubicTo(311, 128, 322, 168, 322, 198)
            path.cubicTo(322, 222, 308, 237, 294, 237)
            path.cubicTo(280, 237, 260, 206, 240, 184)
            path.cubicTo(228, 174, 214, 174, 170, 174)
            path.cubicTo(126, 174, 112, 174, 100, 184)
            path.cubicTo(80, 206, 60, 237, 46, 237)
            path.cubicTo(32, 237, 18, 222, 18, 198)
            path.cubicTo(18, 168, 29, 128, 42, 94)
            path.cubicTo(54, 62, 76, 44, 106, 44)
            path.closeSubpath()
        elif self._layout_key == "xbox360":
            # 1:1 Xbox 360 silhouette: signature rounded central top dome, plump ergonomic grips,
            # recessed battery-pack lower arch, wider lower flanks
            path.moveTo(106, 44)
            path.cubicTo(130, 38, 210, 38, 234, 44)
            path.cubicTo(266, 48, 290, 68, 302, 104)
            path.cubicTo(314, 140, 322, 178, 318, 208)
            path.cubicTo(314, 228, 298, 238, 282, 235)
            path.cubicTo(264, 232, 246, 200, 230, 178)
            path.cubicTo(214, 162, 196, 166, 170, 166)
            path.cubicTo(144, 166, 126, 162, 110, 178)
            path.cubicTo(94, 200, 76, 232, 58, 235)
            path.cubicTo(42, 238, 26, 228, 22, 208)
            path.cubicTo(18, 178, 26, 140, 38, 104)
            path.cubicTo(50, 68, 74, 48, 106, 44)
            path.closeSubpath()
        elif self._layout_key == "switch_pro":
            # 1:1 Nintendo Switch Pro silhouette: wide flat top deck, sleek angled shoulders,
            # distinct slim ergonomic grips with subtle outer seam taper, clean flat lower bridge
            path.moveTo(104, 43)
            path.lineTo(236, 43)
            path.cubicTo(268, 44, 290, 64, 302, 100)
            path.cubicTo(314, 136, 322, 176, 318, 206)
            path.cubicTo(314, 226, 300, 236, 284, 234)
            path.cubicTo(268, 232, 250, 198, 234, 174)
            path.cubicTo(224, 162, 208, 162, 170, 162)
            path.cubicTo(132, 162, 116, 162, 106, 174)
            path.cubicTo(90, 198, 72, 232, 56, 234)
            path.cubicTo(40, 236, 26, 226, 22, 206)
            path.cubicTo(18, 176, 26, 136, 38, 100)
            path.cubicTo(50, 64, 72, 44, 104, 43)
            path.closeSubpath()
        elif self._layout_key == "ps4":
            # 1:1 DualShock 4 silhouette: flat top bar, prominent circular cheek pods,
            # twin lower thumbstick domes, broad outward-splayed rounded tubular grips
            path.moveTo(82, 46)
            path.cubicTo(98, 44, 110, 44, 120, 44)
            path.lineTo(220, 44)
            path.cubicTo(230, 44, 242, 44, 258, 46)
            path.cubicTo(286, 49, 306, 72, 312, 102)
            path.cubicTo(318, 134, 322, 174, 318, 204)
            path.cubicTo(314, 226, 298, 236, 280, 234)
            path.cubicTo(262, 232, 248, 204, 238, 174)
            path.cubicTo(234, 166, 228, 169, 220, 169)
            path.cubicTo(206, 169, 198, 158, 184, 157)
            path.lineTo(156, 157)
            path.cubicTo(142, 158, 134, 169, 120, 169)
            path.cubicTo(112, 169, 106, 166, 102, 174)
            path.cubicTo(92, 204, 78, 232, 60, 234)
            path.cubicTo(42, 236, 26, 226, 22, 204)
            path.cubicTo(18, 174, 22, 134, 28, 102)
            path.cubicTo(34, 72, 54, 49, 82, 46)
            path.closeSubpath()
        else:
            # 1:1 PS5 DualSense silhouette: gently arched wide top brow, sleek angled flanks,
            # crisp flat-angled tapered grip tips, steep inner grip edges, flat lower bridge
            path.moveTo(82, 44)
            path.cubicTo(106, 40, 138, 39, 170, 39)
            path.cubicTo(202, 39, 234, 40, 258, 44)
            path.cubicTo(286, 49, 304, 76, 314, 118)
            path.cubicTo(322, 152, 326, 188, 322, 218)
            path.cubicTo(320, 231, 308, 237, 292, 237)
            path.cubicTo(280, 237, 264, 204, 248, 176)
            path.cubicTo(240, 164, 228, 164, 170, 164)
            path.cubicTo(112, 164, 100, 164, 92, 176)
            path.cubicTo(76, 204, 60, 237, 48, 237)
            path.cubicTo(32, 237, 20, 231, 18, 218)
            path.cubicTo(14, 188, 18, 152, 26, 118)
            path.cubicTo(36, 76, 54, 49, 82, 44)
            path.closeSubpath()
        return path

    def _draw_connected_shoulder_and_trigger(
        self,
        p: QPainter,
        side: str,
        trig_val: float,
        bumper_pressed: bool,
        pal: dict[str, QColor],
    ) -> None:
        """Draw low-profile, sculpted LT/RT trigger + flush LB/RB bumper physically joined to the body."""
        trig_acc = self._btn_color("lt" if side == "left" else "rt", pal["accent"])
        bump_acc = self._btn_color("lb" if side == "left" else "rb", pal["accent"])
        is_xbox = self._layout_key in ("xbox", "xbox360", "switch_pro")

        # 1. Trigger tucked right into the top shoulder contour (extends down into body so zero gap!)
        tpath = QPainterPath()
        if side == "left":
            if is_xbox:
                x1, x2 = 76, 118
                tpath.moveTo(x1 - 2, 54)
                tpath.lineTo(x1 + 5, 13)
                tpath.cubicTo(x1 + 8, 8, x2 - 6, 8, x2 - 2, 14)
                tpath.lineTo(x2 + 2, 54)
                tpath.closeSubpath()
                trect = QRectF(x1 - 2, 9, (x2 - x1) + 4, 38)
            else:
                x1, x2 = 68, 110
                tpath.moveTo(x1 - 2, 54)
                tpath.lineTo(x1 + 3, 18)
                tpath.cubicTo(x1 + 6, 12, x2 - 6, 12, x2 - 2, 19)
                tpath.lineTo(x2 + 2, 54)
                tpath.closeSubpath()
                trect = QRectF(x1 - 2, 13, (x2 - x1) + 4, 34)
        else:
            if is_xbox:
                x1, x2 = 222, 264
                tpath.moveTo(x2 + 2, 54)
                tpath.lineTo(x2 - 5, 13)
                tpath.cubicTo(x2 - 8, 8, x1 + 6, 8, x1 + 2, 14)
                tpath.lineTo(x1 - 2, 54)
                tpath.closeSubpath()
                trect = QRectF(x1 - 2, 9, (x2 - x1) + 4, 38)
            else:
                x1, x2 = 230, 272
                tpath.moveTo(x2 + 2, 54)
                tpath.lineTo(x2 - 3, 18)
                tpath.cubicTo(x2 - 6, 12, x1 + 6, 12, x1 + 2, 19)
                tpath.lineTo(x1 - 2, 54)
                tpath.closeSubpath()
                trect = QRectF(x1 - 2, 13, (x2 - x1) + 4, 34)

        tg = QLinearGradient(trect.topLeft(), trect.bottomLeft())
        tg.setColorAt(0.0, pal["trim_top"])
        tg.setColorAt(1.0, pal["trim_bot"])
        p.setPen(QPen(pal["border"], 1.2))
        p.setBrush(tg)
        p.drawPath(tpath)

        # G0 Fix: Map 0%..100% strictly across the VISIBLE trigger height above the bumper/body!
        if trig_val > 0.01:
            p.save()
            p.setClipPath(tpath, Qt.ClipOperation.IntersectClip)
            vis_top = 7.5 if is_xbox else 11.5
            vis_bot = 39.0
            if trig_val >= 0.99:
                fill_r = QRectF(trect.left() - 2.0, vis_top - 4.0, trect.width() + 4.0, 62.0)
            else:
                fh = (vis_bot - vis_top) * max(0.0, min(1.0, trig_val))
                fill_r = QRectF(trect.left() - 2.0, vis_bot - fh, trect.width() + 4.0, fh + 20.0)
            fg = QLinearGradient(fill_r.topLeft(), fill_r.bottomLeft())
            fg.setColorAt(0.0, trig_acc.lighter(122))
            fg.setColorAt(1.0, trig_acc)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            p.drawRect(fill_r)
            p.restore()
            p.setPen(QPen(trig_acc.lighter(135), 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(tpath)

        # 2. Compact, flush curved bumper hugging only the upper shoulder peak (short & crisp!)
        bpath = QPainterPath()
        if side == "left":
            if is_xbox:
                bpath.moveTo(68, 55)
                bpath.cubicTo(78, 39, 98, 35, 118, 39)
                bpath.lineTo(116, 51)
                bpath.cubicTo(98, 47, 82, 49, 74, 60)
            else:
                bpath.moveTo(64, 53)
                bpath.cubicTo(74, 38, 92, 35, 110, 38)
                bpath.lineTo(108, 49)
                bpath.cubicTo(92, 46, 78, 48, 70, 58)
            bpath.closeSubpath()
        else:
            if is_xbox:
                bpath.moveTo(272, 55)
                bpath.cubicTo(262, 39, 242, 35, 222, 39)
                bpath.lineTo(224, 51)
                bpath.cubicTo(242, 47, 258, 49, 266, 60)
            else:
                bpath.moveTo(276, 53)
                bpath.cubicTo(266, 38, 248, 35, 230, 38)
                bpath.lineTo(232, 49)
                bpath.cubicTo(248, 46, 262, 48, 270, 58)
            bpath.closeSubpath()

        p.setPen(QPen(bump_acc.lighter(130) if bumper_pressed else pal["border"], 1.3))
        p.setBrush(bump_acc if bumper_pressed else pal["trim_top"])
        p.drawPath(bpath)

    def _draw_stick(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        radius: float,
        x: float,
        y: float,
        clicked: bool,
        pal: dict[str, QColor],
    ) -> None:
        acc = self._btn_color("l3" if cx < 170 else "r3", pal["accent"])
        mag = min(1.0, math.hypot(x, y))

        if self._layout_key == "ps4":
            # Authentic DS4 circular outer stick base ring
            p.setPen(QPen(QColor(255, 255, 255, 24), 1.1))
            p.setBrush(QColor(0, 0, 0, 72))
            p.drawEllipse(QPointF(cx, cy), radius + 3.2, radius + 3.2)

        well_grad = QRadialGradient(QPointF(cx, cy), radius)
        well_grad.setColorAt(0.0, QColor(8, 10, 14, 250))
        well_grad.setColorAt(0.82, pal["well"])
        well_grad.setColorAt(1.0, QColor(48, 54, 70, 220))
        p.setPen(QPen(pal["border"], 1.3))
        p.setBrush(well_grad)
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        travel = radius * 0.46
        if self._show_trails:
            if self._inner_dz_hint > 0.01:
                dz_r = max(2.0, travel * self._inner_dz_hint)
                p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 110), 1.0, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(cx, cy), dz_r, dz_r)
            trail = self._l_trail if cx < 170 else self._r_trail
            n_t = len(trail)
            if n_t > 1:
                for i in range(1, n_t):
                    px0, py0 = trail[i - 1]
                    px1, py1 = trail[i]
                    a_t = int(170 * (i / n_t))
                    p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), a_t), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    p.drawLine(QPointF(cx + px0 * travel, cy - py0 * travel), QPointF(cx + px1 * travel, cy - py1 * travel))
        kx = cx + x * travel
        ky = cy - y * travel
        cap_r = radius * 0.64

        if mag > 0.05 or clicked:
            halo_r = cap_r * 1.65
            halo = QRadialGradient(QPointF(kx, ky), halo_r)
            alpha = 185 if clicked else int(145 * mag)
            halo.setColorAt(0.0, QColor(acc.red(), acc.green(), acc.blue(), alpha))
            halo.setColorAt(0.6, QColor(acc.red(), acc.green(), acc.blue(), int(alpha * 0.35)))
            halo.setColorAt(1.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(kx, ky), halo_r, halo_r)

        cap_grad = QLinearGradient(QPointF(kx, ky - cap_r), QPointF(kx, ky + cap_r))
        if clicked:
            cap_grad.setColorAt(0.0, acc.lighter(120))
            cap_grad.setColorAt(1.0, acc)
        else:
            cap_grad.setColorAt(0.0, pal["stick_top"])
            cap_grad.setColorAt(1.0, pal["stick_bot"])

        rim_col = acc if (mag > 0.06 or clicked) else pal["btn_border"]
        p.setPen(QPen(rim_col, 2.4 if (mag > 0.06 or clicked) else 1.5))
        p.setBrush(cap_grad)
        p.drawEllipse(QPointF(kx, ky), cap_r, cap_r)

        if self._layout_key in ("xbox", "xbox360", "switch_pro", "ps5", "ps4") and not clicked:
            # Subtle knurled outer ring + concave satin inner dish like real modern sticks
            p.setPen(QPen(QColor(0, 0, 0, 52), 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(kx, ky), cap_r * 0.78, cap_r * 0.78)
            dish = QRadialGradient(QPointF(kx - cap_r * 0.16, ky - cap_r * 0.18), cap_r * 0.76)
            dish.setColorAt(0.0, QColor(255, 255, 255, 42))
            dish.setColorAt(0.55, QColor(0, 0, 0, 18))
            dish.setColorAt(1.0, QColor(0, 0, 0, 56))
            p.setPen(QPen(QColor(255, 255, 255, 26), 0.9))
            p.setBrush(dish)
            p.drawEllipse(QPointF(kx, ky), cap_r * 0.62, cap_r * 0.62)
            if self._layout_key == "xbox360":
                # Iconic Xbox 360 4 cardinal grip nubs on thumbstick rim
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 95))
                nr = cap_r * 0.72
                for dx_n, dy_n in ((0.0, -nr), (0.0, nr), (-nr, 0.0), (nr, 0.0)):
                    p.drawEllipse(QPointF(kx + dx_n, ky + dy_n), 1.35, 1.35)
        else:
            p.setPen(QPen(QColor(0, 0, 0, 38) if not clicked else QColor(255, 255, 255, 70), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(kx, ky), cap_r * 0.66, cap_r * 0.66)

    def _draw_dpad(self, p: QPainter, cx: float, cy: float, pal: dict[str, QColor]) -> None:
        acc = self._btn_color("dpad", pal["accent"])
        up = self._hat_y < 0 or _BTN_DPAD_UP in self._buttons
        down = self._hat_y > 0 or _BTN_DPAD_DOWN in self._buttons
        left = self._hat_x < 0 or _BTN_DPAD_LEFT in self._buttons
        right = self._hat_x > 0 or _BTN_DPAD_RIGHT in self._buttons

        if self._layout_key in ("xbox", "xbox360", "switch_pro"):
            # Authentic unified sculpted cross D-pad (with classic circular disc base on Xbox 360)
            if self._layout_key == "xbox360":
                disc_g = QRadialGradient(QPointF(cx, cy - 4.0), 23.0)
                disc_g.setColorAt(0.0, pal["btn_top"].lighter(110))
                disc_g.setColorAt(1.0, pal["btn_bot"].darker(120))
                p.setPen(QPen(pal["btn_border"], 1.25))
                p.setBrush(disc_g)
                p.drawEllipse(QPointF(cx, cy), 22.5, 22.5)

            arm_w = 13.4 if self._layout_key != "switch_pro" else 12.6
            arm_ext = 21.4 if self._layout_key != "xbox360" else 19.6
            hw = arm_w * 0.5
            r_arm = 2.8 if self._layout_key != "switch_pro" else 2.0

            def _cross_path(pad: float = 0.0) -> QPainterPath:
                vp = QPainterPath()
                vp.addRoundedRect(QRectF(cx - hw - pad, cy - arm_ext - pad, arm_w + 2 * pad, 2 * (arm_ext + pad)), r_arm, r_arm)
                hp = QPainterPath()
                hp.addRoundedRect(QRectF(cx - arm_ext - pad, cy - hw - pad, 2 * (arm_ext + pad), arm_w + 2 * pad), r_arm, r_arm)
                return vp.united(hp)

            # Recessed cross housing shadow (no flat grey circular plate)
            well_p = _cross_path(2.4)
            p.setPen(QPen(QColor(255, 255, 255, 18), 0.9))
            p.setBrush(QColor(0, 0, 0, 125))
            p.drawPath(well_p)

            # Unified glossy cross body
            cross_p = _cross_path(0.0)
            cg = QLinearGradient(QPointF(cx, cy - arm_ext), QPointF(cx, cy + arm_ext))
            cg.setColorAt(0.0, pal["btn_top"].lighter(118))
            cg.setColorAt(0.48, pal["btn_top"])
            cg.setColorAt(1.0, pal["btn_bot"])
            p.setPen(QPen(pal["btn_border"], 1.15))
            p.setBrush(cg)
            p.drawPath(cross_p)

            # Highlight active pressed arm(s) cleanly clipped inside the unified cross
            arm_rects = (
                (QRectF(cx - hw, cy - arm_ext, arm_w, arm_ext - hw + 2.5), up),
                (QRectF(cx - hw, cy + hw - 2.5, arm_w, arm_ext - hw + 2.5), down),
                (QRectF(cx - arm_ext, cy - hw, arm_ext - hw + 2.5, arm_w), left),
                (QRectF(cx + hw - 2.5, cy - hw, arm_ext - hw + 2.5, arm_w), right),
            )
            p.save()
            p.setClipPath(cross_p)
            for rect, pressed in arm_rects:
                if pressed:
                    ag = QLinearGradient(rect.topLeft(), rect.bottomLeft())
                    ag.setColorAt(0.0, acc.lighter(120))
                    ag.setColorAt(1.0, acc)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(ag)
                    p.drawRoundedRect(rect, 2.2, 2.2)
            # Subtle center concave dimple
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 42))
            p.drawEllipse(QPointF(cx, cy), 3.6, 3.6)
            p.restore()
            return

        if self._layout_key in ("ps5", "ps4"):
            # Authentic PlayStation 4-button split chevron/pentagon D-pad pointing inward
            is_ps4 = self._layout_key == "ps4"
            if is_ps4:
                # Iconic DualShock 4 circular raised island bezel behind D-pad
                island = QRadialGradient(QPointF(cx, cy - 8.0), 34.0)
                island.setColorAt(0.0, QColor(255, 255, 255, 16))
                island.setColorAt(0.82, QColor(0, 0, 0, 42))
                island.setColorAt(1.0, QColor(0, 0, 0, 88))
                p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
                p.setBrush(island)
                p.drawEllipse(QPointF(cx, cy), 31.5, 31.5)

            gap = 2.4
            outer = 22.8 if not is_ps4 else 21.8
            tip_len = 6.4
            hw = 6.6 if not is_ps4 else 6.4
            # Build pointed chevron path for each direction (rotatable via QTransform)
            dirs = (
                (0.0, up),       # Up
                (180.0, down),   # Down
                (270.0, left),   # Left
                (90.0, right),   # Right
            )
            is_white_ps5 = (self._layout_key == "ps5" and self._style_key == "white")
            for angle_deg, pressed in dirs:
                p.save()
                p.translate(cx, cy)
                p.rotate(angle_deg)
                # Pointed cap pointing DOWN toward center (0, 0) from top (-outer)
                bp = QPainterPath()
                y_tip = -gap
                y_shoulder = -(gap + tip_len)
                y_top = -outer
                bp.moveTo(0.0, y_tip)
                bp.lineTo(-hw, y_shoulder)
                bp.lineTo(-hw, y_top + 3.2)
                bp.quadTo(-hw, y_top, -hw + 3.2, y_top)
                bp.lineTo(hw - 3.2, y_top)
                bp.quadTo(hw, y_top, hw, y_top + 3.2)
                bp.lineTo(hw, y_shoulder)
                bp.closeSubpath()

                g = QLinearGradient(QPointF(0.0, y_top), QPointF(0.0, y_tip))
                if pressed:
                    g.setColorAt(0.0, acc.lighter(120))
                    g.setColorAt(1.0, acc)
                    pen_c = acc.lighter(135)
                elif is_white_ps5:
                    g.setColorAt(0.0, QColor(252, 253, 255, 250))
                    g.setColorAt(1.0, QColor(220, 226, 236, 250))
                    pen_c = QColor(148, 158, 178, 220)
                else:
                    g.setColorAt(0.0, pal["btn_top"].lighter(112))
                    g.setColorAt(1.0, pal["btn_bot"])
                    pen_c = pal["btn_border"]

                p.setPen(QPen(pen_c, 1.15))
                p.setBrush(g)
                p.drawPath(bp)

                # Subtle directional triangle pip
                pip_col = QColor("#FFFFFF") if pressed else (
                    QColor(135, 145, 165, 200) if is_white_ps5 else QColor(255, 255, 255, 78)
                )
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pip_col)
                if is_ps4:
                    # Outer triangle indicator on DS4 circular island
                    py_m = y_top - 4.2
                    tri = QPolygonF([
                        QPointF(0.0, py_m - 2.2),
                        QPointF(-2.6, py_m + 1.4),
                        QPointF(2.6, py_m + 1.4),
                    ])
                else:
                    # Subtle inward pip on DualSense cap
                    py_m = y_top + 5.6
                    tri = QPolygonF([
                        QPointF(0.0, py_m - 1.7),
                        QPointF(-2.1, py_m + 1.3),
                        QPointF(2.1, py_m + 1.3),
                    ])
                p.drawPolygon(tri)
                p.restore()
            return

        p.setPen(QPen(QColor(255, 255, 255, 18), 1.0))
        p.setBrush(QColor(0, 0, 0, 55))
        p.drawEllipse(QPointF(cx, cy), 22.0, 22.0)

        arm_w, arm_l = 10.5, 12.5
        arms = (
            (QRectF(cx - arm_w * 0.5, cy - arm_w * 0.5 - arm_l, arm_w, arm_l + 2.5), up),
            (QRectF(cx - arm_w * 0.5, cy + arm_w * 0.5 - 2.5, arm_w, arm_l + 2.5), down),
            (QRectF(cx - arm_w * 0.5 - arm_l, cy - arm_w * 0.5, arm_l + 2.5, arm_w), left),
            (QRectF(cx + arm_w * 0.5 - 2.5, cy - arm_w * 0.5, arm_l + 2.5, arm_w), right),
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal["btn_bot"])
        p.drawRect(QRectF(cx - arm_w * 0.5, cy - arm_w * 0.5, arm_w, arm_w))

        for rect, pressed in arms:
            g = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            if pressed:
                g.setColorAt(0.0, acc.lighter(115))
                g.setColorAt(1.0, acc)
            else:
                g.setColorAt(0.0, pal["btn_top"])
                g.setColorAt(1.0, pal["btn_bot"])
            p.setPen(QPen(acc.lighter(125) if pressed else pal["btn_border"], 1.1))
            p.setBrush(g)
            p.drawRoundedRect(rect, 3.0, 3.0)

    def _draw_ps_symbol(self, p: QPainter, bx: float, by: float, sym: str, color: QColor, r: float = 4.6) -> None:
        p.setPen(QPen(color, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if sym == "tri":
            poly = QPolygonF([
                QPointF(bx, by - r * 0.96),
                QPointF(bx - r * 0.92, by + r * 0.72),
                QPointF(bx + r * 0.92, by + r * 0.72),
            ])
            p.drawPolygon(poly)
        elif sym == "cir":
            p.drawEllipse(QPointF(bx, by), r * 0.92, r * 0.92)
        elif sym == "sqr":
            p.drawRect(QRectF(bx - r * 0.8, by - r * 0.8, r * 1.6, r * 1.6))
        else:
            d = r * 0.78
            p.drawLine(QPointF(bx - d, by - d), QPointF(bx + d, by + d))
            p.drawLine(QPointF(bx + d, by - d), QPointF(bx - d, by + d))

    def _draw_ps_logo_emblem(self, p: QPainter, cx: float, cy: float, color: QColor, scale: float = 1.0) -> None:
        """Draw a crisp minimal stylized PlayStation (PS) vector monogram."""
        p.save()
        p.translate(cx, cy)
        p.scale(scale, scale)
        p.setPen(QPen(color, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        # Vertical P stem + upper loop
        p.drawLine(QPointF(-0.5, -5.2), QPointF(-0.5, 4.4))
        p_loop = QPainterPath()
        p_loop.moveTo(-0.5, -5.0)
        p_loop.cubicTo(3.4, -4.6, 3.6, -0.6, -0.5, -0.4)
        p.drawPath(p_loop)
        # Sweeping S base wings left and right
        s_left = QPainterPath()
        s_left.moveTo(-1.8, 1.6)
        s_left.cubicTo(-6.2, 2.2, -6.2, 4.6, -2.0, 4.6)
        p.drawPath(s_left)
        s_right = QPainterPath()
        s_right.moveTo(1.2, 1.6)
        s_right.cubicTo(5.8, 1.2, 6.2, 4.0, 1.6, 4.5)
        p.drawPath(s_right)
        p.restore()

    def _draw_face_buttons(self, p: QPainter, cx: float, cy: float, pal: dict[str, QColor]) -> None:
        acc = pal["accent"]
        is_ps = self._layout_key in ("ps5", "ps4")
        if self._layout_key == "ps5":
            spread, btn_r, sym_r = 22.8, 10.0, 5.0
        elif self._layout_key == "ps4":
            spread, btn_r, sym_r = 21.8, 9.8, 4.9
        elif self._layout_key in ("xbox", "xbox360", "switch_pro"):
            spread, btn_r, sym_r = 22.0, 10.0, 4.2
        else:
            spread, btn_r, sym_r = 19.5, 8.6, 3.8

        if self._layout_key == "ps4":
            # Iconic DualShock 4 circular raised island bezel behind face buttons
            island = QRadialGradient(QPointF(cx, cy - 8.0), 34.0)
            island.setColorAt(0.0, QColor(255, 255, 255, 16))
            island.setColorAt(0.82, QColor(0, 0, 0, 42))
            island.setColorAt(1.0, QColor(0, 0, 0, 88))
            p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
            p.setBrush(island)
            p.drawEllipse(QPointF(cx, cy), 31.5, 31.5)

        # Authentic subtle Xbox letter colors & classic PS4 colored symbols
        xbox_letter_cols = {
            "A": QColor("#36E080"),
            "B": QColor("#FF5C6C"),
            "X": QColor("#3CCBFF"),
            "Y": QColor("#FFD147"),
        }
        ps4_sym_cols = {
            "tri": QColor("#36D6A8"),
            "cir": QColor("#FF6478"),
            "cross": QColor("#74A6FF"),
            "sqr": QColor("#E888C8"),
        }
        is_white_ps5 = (self._layout_key == "ps5" and self._style_key == "white")
        is_switch = (self._layout_key == "switch_pro")
        specs = (
            (0.0, spread, _BTN_SOUTH, "cross", "B" if is_switch else "A", "a"),
            (spread, 0.0, _BTN_EAST, "cir", "A" if is_switch else "B", "b"),
            (-spread, 0.0, _BTN_WEST, "sqr", "Y" if is_switch else "X", "x"),
            (0.0, -spread, _BTN_NORTH, "tri", "X" if is_switch else "Y", "y"),
        )
        p.setFont(QFont("Inter", 8, QFont.Weight.Bold))
        for dx, dy, code, ps_sym, xb_lbl, ckey in specs:
            bx, by = cx + dx, cy + dy
            if code == _BTN_SOUTH:
                pressed = _BTN_SOUTH in self._buttons
            elif code == _BTN_EAST:
                pressed = _BTN_EAST in self._buttons
            elif code == _BTN_WEST:
                pressed = (_BTN_WEST if is_ps else _BTN_NORTH) in self._buttons
            else:
                pressed = (_BTN_NORTH if is_ps else _BTN_WEST) in self._buttons

            b_acc = self._btn_color(ckey, acc)
            if pressed:
                halo = QRadialGradient(QPointF(bx, by), btn_r * 1.7)
                halo.setColorAt(0.0, QColor(b_acc.red(), b_acc.green(), b_acc.blue(), 150))
                halo.setColorAt(1.0, QColor(b_acc.red(), b_acc.green(), b_acc.blue(), 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(halo)
                p.drawEllipse(QPointF(bx, by), btn_r * 1.7, btn_r * 1.7)

            bg = QLinearGradient(QPointF(bx, by - btn_r), QPointF(bx, by + btn_r))
            if pressed:
                bg.setColorAt(0.0, b_acc.lighter(118))
                bg.setColorAt(1.0, b_acc)
                b_pen = b_acc.lighter(130)
            elif is_white_ps5:
                bg.setColorAt(0.0, QColor(252, 253, 255, 250))
                bg.setColorAt(1.0, QColor(218, 224, 236, 250))
                b_pen = QColor(148, 158, 178, 225)
            else:
                bg.setColorAt(0.0, pal["btn_top"])
                bg.setColorAt(1.0, pal["btn_bot"])
                b_pen = pal["btn_border"]

            p.setPen(QPen(b_pen, 1.3))
            p.setBrush(bg)
            p.drawEllipse(QPointF(bx, by), btn_r, btn_r)

            if self._layout_key in ("xbox", "xbox360", "switch_pro", "ps5", "ps4") and not pressed and self._style_key != "outline":
                # Subtle glossy dome specular sheen
                p.setPen(Qt.PenStyle.NoPen)
                sheen = QLinearGradient(QPointF(bx, by - btn_r), QPointF(bx, by))
                sheen.setColorAt(0.0, QColor(255, 255, 255, 50))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.setBrush(sheen)
                p.drawEllipse(QPointF(bx, by - btn_r * 0.24), btn_r * 0.72, btn_r * 0.44)

            if is_ps:
                if pressed:
                    sym_col = QColor("#FFFFFF")
                elif self._layout_key == "ps4":
                    sym_col = ps4_sym_cols[ps_sym]
                elif is_white_ps5:
                    sym_col = QColor(118, 128, 146)
                else:
                    sym_col = pal["btn_fg"]
                self._draw_ps_symbol(p, bx, by, ps_sym, sym_col, r=sym_r)
            else:
                fg = QColor("#FFFFFF") if pressed else (pal["btn_fg"] if is_switch else xbox_letter_cols[xb_lbl])
                p.setPen(fg)
                p.drawText(
                    QRectF(bx - btn_r, by - btn_r, btn_r * 2.0, btn_r * 2.0),
                    Qt.AlignmentFlag.AlignCenter,
                    xb_lbl,
                )

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._opacity < 0.995:
            p.setOpacity(self._opacity)
        p.scale(self._scale, self._scale)

        pal = self._palette()
        acc = pal["accent"]

        # 1. Connected Shoulders (LT/LB and RT/RB clipped to exterior of body so they join seamlessly with zero interior bleed in outline mode!)
        body_path = self._build_body_path()
        outer_clip = QPainterPath()
        outer_clip.addRect(QRectF(0.0, 0.0, float(self.BASE_W), float(self.BASE_H)))
        outer_clip = outer_clip.subtracted(body_path)
        p.save()
        p.setClipPath(outer_clip)
        self._draw_connected_shoulder_and_trigger(p, "left", self._lt, _BTN_TL in self._buttons, pal)
        self._draw_connected_shoulder_and_trigger(p, "right", self._rt, _BTN_TR in self._buttons, pal)
        p.restore()

        # 2. Sculpted Controller Body with soft drop-shadow & 3D vertical shading
        p.save()
        p.translate(0.0, 3.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 80))
        p.drawPath(body_path)
        p.restore()

        body_grad = QLinearGradient(QPointF(170, 38), QPointF(170, 210))
        body_grad.setColorAt(0.0, pal["body_top"])
        if "body_mid" in pal:
            body_grad.setColorAt(0.52, pal["body_mid"])
        body_grad.setColorAt(1.0, pal["body_bot"])
        p.setPen(QPen(pal["border"], 1.7))
        p.setBrush(body_grad)
        p.drawPath(body_path)

        # Clipped interior details (specular rim, DualSense trim / Xbox Nexus crest)
        p.save()
        p.setClipPath(body_path)
        p.setPen(QPen(pal["inner_hi"], 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(44, 38, 252, 38), 20 * 16, 140 * 16)

        if self._layout_key == "ps5":
            # Iconic DualSense two-tone lower trim wrapping around sticks & down inner grip edges
            trim = QPainterPath()
            trim.moveTo(106, 40)
            trim.lineTo(234, 40)
            trim.cubicTo(226, 70, 224, 92, 232, 108)
            trim.cubicTo(246, 126, 268, 152, 294, 240)
            trim.lineTo(256, 240)
            trim.lineTo(226, 166)
            trim.lineTo(114, 166)
            trim.lineTo(84, 240)
            trim.lineTo(46, 240)
            trim.cubicTo(72, 152, 94, 126, 108, 108)
            trim.cubicTo(116, 92, 114, 70, 106, 40)
            trim.closeSubpath()

            if self._style_key == "outline":
                p.setPen(QPen(QColor(pal["border"].red(), pal["border"].green(), pal["border"].blue(), 110), 1.0))
                p.setBrush(QColor(0, 0, 0, 42))
            else:
                tg = QLinearGradient(QPointF(170, 88), QPointF(170, 236))
                tg.setColorAt(0.0, pal["trim_top"])
                tg.setColorAt(1.0, pal["trim_bot"])
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(tg)
            p.drawPath(trim)

            # Iconic DualSense trapezoid touchpad (matches shell surface + glowing side lightbars)
            tp_path = QPainterPath()
            tp_path.moveTo(109, 39)
            tp_path.lineTo(231, 39)
            tp_path.lineTo(221, 94)
            tp_path.quadTo(219, 103, 210, 103)
            tp_path.lineTo(130, 103)
            tp_path.quadTo(121, 103, 119, 94)
            tp_path.closeSubpath()

            if self._style_key == "outline":
                p.setPen(QPen(pal["border"], 1.3))
                p.setBrush(pal["btn_bot"])
            else:
                tpg = QLinearGradient(QPointF(170, 40), QPointF(170, 104))
                tpg.setColorAt(0.0, pal["body_top"].lighter(104))
                tpg.setColorAt(1.0, pal["body_top"].darker(106))
                p.setPen(QPen(QColor(0, 0, 0, 110), 1.1))
                p.setBrush(tpg)
            p.drawPath(tp_path)

            # DualSense glowing lightbar slits flanking the touchpad sides
            lb_col = QColor(64, 148, 255) if self._style_key in ("white", "obsidian", "stealth") else acc
            for sx0, sx1 in ((107.5, 117.5), (232.5, 222.5)):
                p.setPen(QPen(QColor(lb_col.red(), lb_col.green(), lb_col.blue(), 95), 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(sx0, 44.0), QPointF(sx1, 96.0))
                p.setPen(QPen(lb_col.lighter(120), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(sx0, 44.0), QPointF(sx1, 96.0))

            # Subtle centered white player indicator glow dot under touchpad
            ind_g = QRadialGradient(QPointF(170.0, 106.5), 6.5)
            ind_g.setColorAt(0.0, QColor(240, 248, 255, 220))
            ind_g.setColorAt(1.0, QColor(240, 248, 255, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ind_g)
            p.drawEllipse(QPointF(170.0, 106.5), 6.5, 2.2)

            # DualSense speaker pinhole matrix (5 top, 4 bottom)
            p.setBrush(QColor(0, 0, 0, 185) if self._style_key != "outline" else QColor(pal["border"].red(), pal["border"].green(), pal["border"].blue(), 130))
            for i_d in range(5):
                p.drawEllipse(QPointF(160.0 + i_d * 5.0, 113.0), 1.2, 1.2)
            for i_d in range(4):
                p.drawEllipse(QPointF(162.5 + i_d * 5.0, 117.5), 1.2, 1.2)

            # PS Button with clean stylized PS monogram
            ps_p = _BTN_MODE in self._buttons
            if ps_p:
                ps_halo = QRadialGradient(QPointF(170.0, 134.0), 13.0)
                ps_halo.setColorAt(0.0, QColor(acc.red(), acc.green(), acc.blue(), 160))
                ps_halo.setColorAt(1.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ps_halo)
                p.drawEllipse(QPointF(170.0, 134.0), 13.0, 13.0)
            ps_col = acc.lighter(135) if ps_p else (QColor(175, 184, 202, 230) if self._style_key != "outline" else pal["btn_fg"])
            self._draw_ps_logo_emblem(p, 170.0, 134.0, ps_col, scale=1.18)

            # Mic Mute horizontal pill below PS button
            p.setPen(QPen(QColor(255, 255, 255, 28), 0.9))
            p.setBrush(QColor(24, 28, 38, 235))
            p.drawRoundedRect(QRectF(163.5, 149.0, 13.0, 4.2), 2.1, 2.1)

        elif self._layout_key == "ps4":
            # DualShock 4 subtle matte lower grip base caps
            if self._style_key != "outline":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(0, 0, 0, 44))
                p.drawEllipse(QPointF(48.0, 224.0), 34.0, 26.0)
                p.drawEllipse(QPointF(292.0, 224.0), 34.0, 26.0)

            # DualShock 4 rectangular touchpad with micro-dot grid + top lightbar slit
            tp_r = QRectF(116.0, 43.0, 108.0, 58.0)
            tp_path = QPainterPath()
            tp_path.moveTo(tp_r.left(), tp_r.top())
            tp_path.lineTo(tp_r.right(), tp_r.top())
            tp_path.lineTo(tp_r.right(), tp_r.bottom() - 8.0)
            tp_path.quadTo(tp_r.right(), tp_r.bottom(), tp_r.right() - 8.0, tp_r.bottom())
            tp_path.lineTo(tp_r.left() + 8.0, tp_r.bottom())
            tp_path.quadTo(tp_r.left(), tp_r.bottom(), tp_r.left(), tp_r.bottom() - 8.0)
            tp_path.closeSubpath()

            tpg = QLinearGradient(tp_r.topLeft(), tp_r.bottomLeft())
            tpg.setColorAt(0.0, pal["trim_top"])
            tpg.setColorAt(1.0, pal["trim_bot"])
            p.setPen(QPen(QColor(255, 255, 255, 42) if self._style_key != "outline" else pal["border"], 1.3))
            p.setBrush(tpg)
            p.drawPath(tp_path)

            # Subtle DS4 touchpad micro-dot matrix
            p.save()
            p.setClipPath(tp_path)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 24))
            for gy in range(52, 98, 5):
                for gx in range(122, 220, 5):
                    p.drawRect(QRectF(gx, gy, 1.3, 1.3))

            # Iconic DS4 thin horizontal glowing top lightbar slit
            lb_col = QColor(64, 152, 255) if self._style_key in ("obsidian", "white", "stealth") else acc
            p.setBrush(QColor(lb_col.red(), lb_col.green(), lb_col.blue(), 110))
            p.drawRect(QRectF(122.0, 45.0, 96.0, 4.5))
            p.setBrush(lb_col.lighter(128))
            p.drawRect(QRectF(124.0, 46.0, 92.0, 1.8))
            p.restore()

            # DS4 classic 3-row speaker pinhole cluster (6 / 4 / 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 185) if self._style_key != "outline" else QColor(pal["border"].red(), pal["border"].green(), pal["border"].blue(), 140))
            for row_i, count in enumerate((6, 4, 2)):
                ry = 113.0 + row_i * 4.2
                x0 = 170.0 - (count - 1) * 2.4
                for ci in range(count):
                    p.drawEllipse(QPointF(x0 + ci * 4.8, ry), 1.15, 1.15)

            # Round glossy DS4 PS Button with crisp white PS monogram
            ps_p = _BTN_MODE in self._buttons
            ps_r = 9.0
            ps_cy = 143.0
            pg = QLinearGradient(QPointF(170.0, ps_cy - ps_r), QPointF(170.0, ps_cy + ps_r))
            if ps_p:
                pg.setColorAt(0.0, acc.lighter(120))
                pg.setColorAt(1.0, acc)
            else:
                pg.setColorAt(0.0, pal["btn_top"].lighter(115))
                pg.setColorAt(1.0, pal["btn_bot"])
            p.setPen(QPen(acc.lighter(130) if ps_p else pal["btn_border"], 1.25))
            p.setBrush(pg)
            p.drawEllipse(QPointF(170.0, ps_cy), ps_r, ps_r)
            self._draw_ps_logo_emblem(p, 170.0, ps_cy, QColor("#FFFFFF") if ps_p else pal["btn_fg"], scale=0.95)
        elif self._layout_key == "xbox360":
            # 1:1 Xbox 360 Guide Orb with classic 4-quadrant green Ring of Light
            g_pressed = _BTN_MODE in self._buttons
            g_acc = self._btn_color("guide", acc)
            g_rad = 15.0
            g_cy = 96.0
            p.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
            p.setBrush(QColor(18, 22, 28, 240))
            p.drawEllipse(QPointF(170.0, g_cy), g_rad + 3.2, g_rad + 3.2)
            ring_col = g_acc if g_pressed else QColor("#36E080")
            p.setPen(QPen(ring_col, 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(170.0 - g_rad - 1.6, g_cy - g_rad - 1.6, (g_rad + 1.6) * 2.0, (g_rad + 1.6) * 2.0), 96 * 16, 78 * 16)
            g_grad = QRadialGradient(QPointF(167.0, g_cy - 3.5), g_rad * 1.15)
            if g_pressed:
                g_grad.setColorAt(0.0, g_acc.lighter(140))
                g_grad.setColorAt(1.0, g_acc)
            else:
                g_grad.setColorAt(0.0, QColor(246, 250, 255, 255))
                g_grad.setColorAt(0.75, QColor(214, 222, 234, 255))
                g_grad.setColorAt(1.0, QColor(164, 174, 190, 250))
            p.setPen(QPen(QColor(26, 30, 38, 220), 1.0))
            p.setBrush(g_grad)
            p.drawEllipse(QPointF(170.0, g_cy), g_rad - 1.0, g_rad - 1.0)
            p.setPen(QPen(QColor("#FFFFFF") if g_pressed else QColor("#24B45A"), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            x1 = QPainterPath()
            x1.moveTo(161.8, g_cy - 7.8)
            x1.quadTo(170.0, g_cy - 1.2, 178.2, g_cy + 8.0)
            x2 = QPainterPath()
            x2.moveTo(178.2, g_cy - 7.8)
            x2.quadTo(170.0, g_cy - 1.2, 161.8, g_cy + 8.0)
            p.drawPath(x1)
            p.drawPath(x2)
        elif self._layout_key == "switch_pro":
            # 1:1 Nintendo Switch Pro grip seam panels, Capture button & ringed Home button
            if self._style_key != "outline":
                p.setPen(QPen(QColor(255, 255, 255, 24), 1.1))
                p.setBrush(QColor(0, 0, 0, 48))
                gl = QPainterPath()
                gl.moveTo(74, 134)
                gl.cubicTo(62, 166, 54, 206, 58, 238)
                gl.lineTo(14, 238)
                gl.lineTo(14, 128)
                gl.closeSubpath()
                gr = QPainterPath()
                gr.moveTo(266, 134)
                gr.cubicTo(278, 166, 286, 206, 282, 238)
                gr.lineTo(326, 238)
                gr.lineTo(326, 128)
                gr.closeSubpath()
                p.drawPath(gl)
                p.drawPath(gr)
            g_pressed = _BTN_MODE in self._buttons
            g_acc = self._btn_color("guide", acc)
            p.setPen(QPen(pal["btn_border"], 1.1))
            p.setBrush(pal["btn_top"])
            p.drawRoundedRect(QRectF(143.0, 96.0, 12.0, 12.0), 2.2, 2.2)
            p.setPen(QPen(pal["btn_fg"], 0.9))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(149.0, 102.0), 3.0, 3.0)
            p.setPen(QPen(g_acc if g_pressed else QColor(140, 150, 170, 210), 1.8))
            p.setBrush(g_acc if g_pressed else pal["btn_top"])
            p.drawEllipse(QPointF(191.0, 102.0), 7.2, 7.2)
            p.setPen(QPen(QColor("#FFFFFF") if g_pressed else pal["btn_fg"], 1.1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            home_roof = QPolygonF([QPointF(191.0, 98.2), QPointF(187.4, 101.6), QPointF(194.6, 101.6)])
            p.drawPolygon(home_roof)
            p.drawRect(QRectF(188.6, 101.6, 4.8, 3.2))
        else:
            # Sleek modern Xbox One sculpted top visor (subtle angled trapezoid, no harsh dark semicircle)
            brow = QPainterPath()
            brow.moveTo(116, 44)
            brow.lineTo(224, 44)
            brow.cubicTo(216, 58, 208, 80, 194, 86)
            brow.lineTo(146, 86)
            brow.cubicTo(132, 80, 124, 58, 116, 44)
            brow.closeSubpath()
            if self._style_key == "outline":
                p.setPen(QPen(QColor(pal["border"].red(), pal["border"].green(), pal["border"].blue(), 110), 1.0))
                p.setBrush(QColor(0, 0, 0, 38))
            else:
                bg = QLinearGradient(QPointF(170, 44), QPointF(170, 87))
                bg.setColorAt(0.0, QColor(0, 0, 0, 92))
                bg.setColorAt(0.55, QColor(0, 0, 0, 52))
                bg.setColorAt(1.0, QColor(0, 0, 0, 12))
                p.setPen(QPen(QColor(255, 255, 255, 16), 0.9))
                p.setBrush(bg)
            p.drawPath(brow)

            # Authentic modern Xbox Guide / Nexus sphere with crisp tapered curved X logo
            g_pressed = _BTN_MODE in self._buttons
            g_rad = 13.8
            g_cy = 67.0
            if self._style_key != "outline":
                # Subtle recessed bezel ring around the glowing Xbox sphere
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(0, 0, 0, 130))
                p.drawEllipse(QPointF(170.0, g_cy), g_rad + 1.5, g_rad + 1.5)

                g_grad = QRadialGradient(QPointF(167.2, g_cy - 3.5), g_rad * 1.15)
                if g_pressed:
                    g_grad.setColorAt(0.0, acc.lighter(142))
                    g_grad.setColorAt(0.7, acc)
                    g_grad.setColorAt(1.0, acc.darker(125))
                else:
                    g_grad.setColorAt(0.0, QColor(255, 255, 255, 255))
                    g_grad.setColorAt(0.72, QColor(242, 246, 252, 255))
                    g_grad.setColorAt(1.0, QColor(198, 206, 218, 252))
                p.setPen(QPen(acc if g_pressed else QColor(20, 24, 32, 210), 1.1))
                p.setBrush(g_grad)
                p.drawEllipse(QPointF(170.0, g_cy), g_rad, g_rad)
                slit_col = QColor("#FFFFFF") if g_pressed else QColor(18, 20, 26, 245)
            else:
                p.setPen(QPen(acc if g_pressed else pal["border"], 1.5))
                p.setBrush(acc if g_pressed else pal["btn_bot"])
                p.drawEllipse(QPointF(170.0, g_cy), g_rad, g_rad)
                slit_col = QColor("#FFFFFF") if g_pressed else pal["btn_fg"]

            # Authentic tapered curved Xbox X arcs clipped cleanly inside the Guide sphere
            sphere_clip = QPainterPath()
            sphere_clip.addEllipse(QPointF(170.0, g_cy), g_rad - 0.5, g_rad - 0.5)
            p.save()
            p.setClipPath(sphere_clip)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(slit_col)

            # Left-to-right sweeping curved tapered band (upper-left to lower-right)
            band1 = QPainterPath()
            band1.moveTo(160.4, g_cy - 11.6)
            band1.cubicTo(167.6, g_cy - 7.2, 176.0, g_cy - 0.4, 180.8, g_cy + 11.2)
            band1.lineTo(177.2, g_cy + 12.6)
            band1.cubicTo(173.4, g_cy + 2.0, 166.0, g_cy - 4.4, 158.8, g_cy - 9.8)
            band1.closeSubpath()

            # Right-to-left sweeping curved tapered band (upper-right to lower-left)
            band2 = QPainterPath()
            band2.moveTo(179.6, g_cy - 11.6)
            band2.cubicTo(172.4, g_cy - 7.2, 164.0, g_cy - 0.4, 159.2, g_cy + 11.2)
            band2.lineTo(162.8, g_cy + 12.6)
            band2.cubicTo(166.6, g_cy + 2.0, 174.0, g_cy - 4.4, 181.2, g_cy - 9.8)
            band2.closeSubpath()

            p.drawPath(band1.united(band2))
            p.restore()
        p.restore()

        # Select / Start (Create/Share & Options / View & Menu) buttons
        sel_p = _BTN_SELECT in self._buttons
        st_p = _BTN_START in self._buttons
        if self._layout_key == "ps5":
            # Tilted sleek DualSense Create (-10°) & Options (+10°) pills with subtle icon pips
            is_white_ps5 = (self._style_key == "white")
            for cx_p, ang, pressed, is_left in ((99.0, -10.0, sel_p, True), (241.0, 10.0, st_p, False)):
                cy_p = 63.0
                p.save()
                p.translate(cx_p, cy_p)
                p.rotate(ang)
                pill_fill = acc if pressed else (QColor(242, 246, 252) if is_white_ps5 else pal["btn_top"])
                pill_border = acc.lighter(130) if pressed else (QColor(148, 158, 178, 220) if is_white_ps5 else pal["btn_border"])
                p.setPen(QPen(pill_border, 1.15))
                p.setBrush(pill_fill)
                p.drawRoundedRect(QRectF(-3.6, -7.2, 7.2, 14.4), 3.6, 3.6)
                # Subtle Create 3-ray / Options 3-bar icon above pill
                ic_col = QColor(126, 136, 156, 200) if is_white_ps5 else QColor(255, 255, 255, 115)
                p.setPen(QPen(ic_col, 0.95, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                if is_left:
                    p.drawLine(QPointF(0.0, -10.0), QPointF(0.0, -12.6))
                    p.drawLine(QPointF(-2.2, -9.6), QPointF(-3.8, -11.6))
                    p.drawLine(QPointF(2.2, -9.6), QPointF(3.8, -11.6))
                else:
                    for dy_o in (-12.4, -10.8, -9.2):
                        p.drawLine(QPointF(-2.4, dy_o), QPointF(2.4, dy_o))
                p.restore()
        elif self._layout_key == "ps4":
            # Vertical DualShock 4 Share & Options pills
            for cx_p, pressed in ((102.0, sel_p), (238.0, st_p)):
                r_p = QRectF(cx_p - 4.0, 53.5, 8.0, 17.0)
                p.setPen(QPen(acc.lighter(130) if pressed else pal["btn_border"], 1.15))
                p.setBrush(acc if pressed else pal["btn_top"])
                p.drawRoundedRect(r_p, 4.0, 4.0)
        elif self._layout_key == "xbox360":
            # Authentic Xbox 360 Back (◄) and Start (►) oval buttons flanking Guide orb
            for cx_b, pressed, is_back, ckey in ((135.0, sel_p, True, "select"), (205.0, st_p, False, "start")):
                b_acc = self._btn_color(ckey, acc)
                p.setPen(QPen(b_acc.lighter(130) if pressed else pal["btn_border"], 1.15))
                p.setBrush(b_acc if pressed else pal["btn_top"])
                p.drawRoundedRect(QRectF(cx_b - 7.5, 91.5, 15.0, 9.0), 4.5, 4.5)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#FFFFFF") if pressed else pal["btn_fg"])
                tri = QPolygonF([
                    QPointF(cx_b - 2.4, 96.0), QPointF(cx_b + 2.2, 93.4), QPointF(cx_b + 2.2, 98.6),
                ] if is_back else [
                    QPointF(cx_b + 2.4, 96.0), QPointF(cx_b - 2.2, 93.4), QPointF(cx_b - 2.2, 98.6),
                ])
                p.drawPolygon(tri)
        elif self._layout_key == "switch_pro":
            # Authentic Switch Pro Minus (-) and Plus (+) buttons
            sel_acc = self._btn_color("select", acc)
            st_acc = self._btn_color("start", acc)
            p.setPen(QPen(sel_acc.lighter(130) if sel_p else pal["btn_border"], 1.15))
            p.setBrush(sel_acc if sel_p else pal["btn_top"])
            p.drawEllipse(QPointF(138.0, 76.0), 6.2, 6.2)
            p.setPen(QPen(QColor("#FFFFFF") if sel_p else pal["btn_fg"], 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(134.8, 76.0), QPointF(141.2, 76.0))
            p.setPen(QPen(st_acc.lighter(130) if st_p else pal["btn_border"], 1.15))
            p.setBrush(st_acc if st_p else pal["btn_top"])
            p.drawEllipse(QPointF(202.0, 76.0), 6.2, 6.2)
            p.setPen(QPen(QColor("#FFFFFF") if st_p else pal["btn_fg"], 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(198.8, 76.0), QPointF(205.2, 76.0))
            p.drawLine(QPointF(202.0, 72.8), QPointF(202.0, 79.2))
        else:
            for cx_b, pressed, kind, ckey in ((144.5, sel_p, "view", "select"), (195.5, st_p, "menu", "start")):
                b_acc = self._btn_color(ckey, acc)
                cy_b = 101.0
                r_b = 7.0
                bg_vm = QLinearGradient(QPointF(cx_b, cy_b - r_b), QPointF(cx_b, cy_b + r_b))
                if pressed:
                    bg_vm.setColorAt(0.0, b_acc.lighter(118))
                    bg_vm.setColorAt(1.0, b_acc)
                else:
                    bg_vm.setColorAt(0.0, pal["btn_top"])
                    bg_vm.setColorAt(1.0, pal["btn_bot"])
                p.setPen(QPen(b_acc.lighter(130) if pressed else pal["btn_border"], 1.15))
                p.setBrush(bg_vm)
                p.drawEllipse(QPointF(cx_b, cy_b), r_b, r_b)

                icon_col = QColor("#FFFFFF") if pressed else QColor(pal["btn_fg"].red(), pal["btn_fg"].green(), pal["btn_fg"].blue(), 220)
                p.setPen(QPen(icon_col, 1.05, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.setBrush(Qt.BrushStyle.NoBrush)
                if kind == "view":
                    p.drawRect(QRectF(cx_b - 2.9, cy_b - 2.6, 3.6, 3.3))
                    p.drawRect(QRectF(cx_b - 0.7, cy_b - 0.6, 3.6, 3.3))
                else:
                    for dy_m in (-2.2, 0.0, 2.2):
                        p.drawLine(QPointF(cx_b - 3.1, cy_b + dy_m), QPointF(cx_b + 3.1, cy_b + dy_m))

        # 3. Layout-Specific Sticks, D-Pad & Face Buttons
        if self._layout_key in ("xbox", "xbox360", "switch_pro"):
            self._draw_stick(p, 84, 101, 24.5, self._lx, self._ly, _BTN_THUMBL in self._buttons, pal)
            self._draw_dpad(p, 125, 149, pal)
            self._draw_face_buttons(p, 254, 101, pal)
            self._draw_stick(p, 214, 149, 24.5, self._rx, self._ry, _BTN_THUMBR in self._buttons, pal)
        elif self._layout_key == "ps5":
            self._draw_dpad(p, 74, 96, pal)
            self._draw_face_buttons(p, 266, 96, pal)
            self._draw_stick(p, 122, 139, 23.5, self._lx, self._ly, _BTN_THUMBL in self._buttons, pal)
            self._draw_stick(p, 218, 139, 23.5, self._rx, self._ry, _BTN_THUMBR in self._buttons, pal)
        else:
            # PS4 DualShock 4
            self._draw_dpad(p, 74, 94, pal)
            self._draw_face_buttons(p, 266, 94, pal)
            self._draw_stick(p, 120, 143, 24.0, self._lx, self._ly, _BTN_THUMBL in self._buttons, pal)
            self._draw_stick(p, 220, 143, 24.0, self._rx, self._ry, _BTN_THUMBR in self._buttons, pal)

        # I4: Optional Custom Center Logo / Esports Emblem
        if self._center_logo_pix is not None:
            lrect = QRectF(146, 54, 48, 38) if self._layout_key in ("ps5", "ps4") else QRectF(157, 50, 26, 26)
            scaled = self._center_logo_pix.scaled(
                int(lrect.width() * 2),
                int(lrect.height() * 2),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            dw = scaled.width() * 0.5
            dh = scaled.height() * 0.5
            p.drawPixmap(QRectF(lrect.center().x() - dw * 0.5, lrect.center().y() - dh * 0.5, dw, dh), scaled, QRectF(scaled.rect()))

        # I5: Animated Press Ripples (with N4 per-button color support)
        if self._anim_ripples and self._ripples:
            now_r = time.monotonic()
            for rx_p, ry_p, t0, rcol in self._ripples:
                prog = min(1.0, (now_r - t0) / 0.32)
                rad = 8.0 + prog * 18.0
                alpha = int((1.0 - prog) * 190)
                p.setPen(QPen(QColor(rcol.red(), rcol.green(), rcol.blue(), alpha), 2.0 * (1.0 - prog * 0.5)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(rx_p, ry_p), rad, rad)

        # Optional C3 IPS & Press Counter badge
        if self._show_ips:
            now_s = time.monotonic()
            while self._press_times and (now_s - self._press_times[0]) > 1.0:
                self._press_times.popleft()
            ips = len(self._press_times)
            badge = QRectF(112, 240, 116, 20)
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 160), 1.1))
            p.setBrush(QColor(11, 14, 22, 224))
            p.drawRoundedRect(badge, 7.0, 7.0)
            p.setFont(QFont("JetBrains Mono", 7, QFont.Weight.Bold))
            p.setPen(QColor("#E8ECF5"))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, f"IPS {ips} · {self._total_presses}")

        p.end()

    def _button_ripple_info(self, bcode: int) -> tuple[float, float, str]:
        """Return (x, y, button_color_key) for press ripples with exact evdev layout mapping."""
        is_ps = self._layout_key in ("ps5", "ps4")
        if self._layout_key in ("xbox", "xbox360", "switch_pro"):
            fcx, fcy, sp = 254.0, 101.0, 22.0
            lsx, lsy, rsx, rsy = 84.0, 101.0, 214.0, 149.0
        elif self._layout_key == "ps5":
            fcx, fcy, sp = 266.0, 96.0, 22.8
            lsx, lsy, rsx, rsy = 122.0, 139.0, 218.0, 139.0
        else:
            fcx, fcy, sp = 266.0, 94.0, 21.8
            lsx, lsy, rsx, rsy = 120.0, 143.0, 220.0, 143.0

        # Linux evdev: BTN_NORTH (307) = Xbox X (Left) / PS Triangle (Top);
        #              BTN_WEST  (308) = Xbox Y (Top)  / PS Square   (Left).
        left_code = _BTN_WEST if is_ps else _BTN_NORTH
        top_code = _BTN_NORTH if is_ps else _BTN_WEST
        mapping = {
            _BTN_SOUTH: (fcx, fcy + sp, "a"),
            _BTN_EAST: (fcx + sp, fcy, "b"),
            left_code: (fcx - sp, fcy, "x"),
            top_code: (fcx, fcy - sp, "y"),
            _BTN_TL: (92.0, 44.0, "lb"),
            _BTN_TR: (248.0, 44.0, "rb"),
            _BTN_THUMBL: (lsx, lsy, "l3"),
            _BTN_THUMBR: (rsx, rsy, "r3"),
        }
        return mapping.get(bcode, (-1.0, -1.0, ""))

    def _button_ripple_pos(self, bcode: int) -> tuple[float, float]:
        x, y, _ = self._button_ripple_info(bcode)
        return (x, y)


class StatusPillHudWindow(QWidget):
    """L2: Ultra-compact 224x34 always-on-top floating status pill (Profile + Active dot + Hz)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(None)
        self._profile = "Default"
        self._active = True
        self._hz = 0.0
        self._accent = QColor("#FF2E4C")
        self._hud_x = 24
        self._hud_y = 24
        self._layer_shell_active = False
        self._target_screen = None
        self._drag_local: QPoint | None = None
        self._drag_offset: QPoint | None = None

        self.setWindowTitle("HybriStick Status Pill")
        self.setFixedSize(224, 34)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def set_target_screen(self, screen) -> None:
        self._target_screen = screen
        if _LayerShellHelper.is_available():
            self.winId()
            self._layer_shell_active = _LayerShellHelper.attach(
                self.windowHandle(), self._hud_x, self._hud_y, target_screen=screen
            )

    def set_status(self, profile: str, active: bool, hz: float, accent_hex: str = "#FF2E4C") -> None:
        changed = (
            profile != self._profile
            or active != self._active
            or abs(hz - self._hz) >= 1.0
            or QColor(accent_hex) != self._accent
        )
        if not changed:
            return
        self._profile = profile
        self._active = active
        self._hz = hz
        col = QColor(accent_hex)
        if col.isValid():
            self._accent = col
        if self.isVisible():
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._layer_shell_active:
                self._drag_local = event.position().toPoint()
            else:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._layer_shell_active and self._drag_local is not None:
            d = event.position().toPoint() - self._drag_local
            self._hud_x = max(0, self._hud_x + d.x())
            self._hud_y = max(0, self._hud_y + d.y())
            _LayerShellHelper.set_margins(self.windowHandle(), self._hud_x, self._hud_y)
            event.accept()
        elif self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_local = None
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 170), 1.3))
        p.setBrush(QColor(13, 15, 22, 228))
        p.drawRoundedRect(r, 16.0, 16.0)

        dot_col = QColor("#36E080") if self._active else QColor("#FFB647")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot_col)
        p.drawEllipse(QPointF(16.0, 17.0), 4.5, 4.5)

        p.setFont(QFont("Inter", 8, QFont.Weight.Bold))
        p.setPen(QColor("#E8ECF5"))
        short_p = self._profile if len(self._profile) <= 15 else self._profile[:14] + "…"
        p.drawText(QRectF(28, 0, 132, 34), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, short_p)

        p.setFont(QFont("JetBrains Mono", 8, QFont.Weight.Bold))
        p.setPen(QColor("#00E5FF"))
        p.drawText(QRectF(160, 0, 54, 34), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"{self._hz:.0f} Hz")
        p.end()


class RadialProfileWheelWindow(QWidget):
    """Q5: Always-on-top translucent radial profile-switch wheel controlled by Left Stick."""

    SIZE = 320

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(None)
        self._profiles: list[str] = []
        self._active_name: str = ""
        self._selected_idx: int = -1
        self._stick_x: float = 0.0
        self._stick_y: float = 0.0
        self._accent = QColor("#FF2E4C")
        self._target_screen = None
        self._layer_shell_active = False

        self.setWindowTitle("HybriStick Radial Profile Wheel")
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )

    def set_accent_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._accent = c
            self.update()

    def set_target_screen(self, screen) -> None:
        self._target_screen = screen

    def open_wheel(self, profile_names: list[str], active_name: str) -> None:
        self._profiles = list(profile_names)[:8]
        self._active_name = active_name
        self._selected_idx = -1
        self._stick_x = 0.0
        self._stick_y = 0.0
        screen = self._target_screen or QGuiApplication.primaryScreen()
        cx, cy = 480, 260
        if screen is not None:
            geo = screen.geometry()
            cx = max(0, (geo.width() - self.SIZE) // 2)
            cy = max(0, (geo.height() - self.SIZE) // 2)
        if _LayerShellHelper.is_available():
            self.winId()
            self._layer_shell_active = _LayerShellHelper.attach(
                self.windowHandle(), cx, cy, target_screen=screen
            )
        else:
            if screen is not None:
                geo = screen.geometry()
                self.move(geo.left() + cx, geo.top() + cy)
            else:
                self.move(cx, cy)
        self.show()
        self.update()

    def update_stick(self, x: float, y: float) -> int:
        """Update Left Stick (Cartesian Y-up) and return highlighted wedge index (-1 = center cancel)."""
        self._stick_x = max(-1.0, min(1.0, float(x)))
        self._stick_y = max(-1.0, min(1.0, float(y)))
        n = len(self._profiles)
        mag = math.hypot(self._stick_x, self._stick_y)
        if n == 0 or mag < 0.35:
            new_idx = -1
        else:
            # Clockwise from 12 o'clock (top = 0°)
            ang = (math.degrees(math.atan2(self._stick_x, self._stick_y)) + 360.0) % 360.0
            step = 360.0 / float(n)
            new_idx = int(((ang + step * 0.5) % 360.0) // step) % n
        if new_idx != self._selected_idx:
            self._selected_idx = new_idx
            self.update()
        elif self.isVisible():
            self.update()
        return self._selected_idx

    def selected_profile_name(self) -> str | None:
        if 0 <= self._selected_idx < len(self._profiles):
            return self._profiles[self._selected_idx]
        return None

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.SIZE * 0.5
        cy = self.SIZE * 0.5
        outer_r = 148.0
        inner_r = 56.0
        n = len(self._profiles)
        acc = self._accent

        # Outer dark glass backing ring
        p.setPen(QPen(QColor(255, 255, 255, 32), 1.5))
        p.setBrush(QColor(11, 13, 20, 224))
        p.drawEllipse(QPointF(cx, cy), outer_r, outer_r)

        if n > 0:
            step = 360.0 / float(n)
            outer_rect = QRectF(cx - outer_r + 4, cy - outer_r + 4, (outer_r - 4) * 2, (outer_r - 4) * 2)
            for i, name in enumerate(self._profiles):
                center_cw = i * step
                start_qt = 90.0 - (center_cw + step * 0.5)
                is_sel = (i == self._selected_idx)
                is_act = (name == self._active_name)

                wedge = QPainterPath()
                wedge.moveTo(cx, cy)
                wedge.arcTo(outer_rect, start_qt, step)
                wedge.closeSubpath()

                if is_sel:
                    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 195))
                    p.setPen(QPen(acc.lighter(135), 1.8))
                elif is_act:
                    p.setBrush(QColor(0, 229, 255, 42))
                    p.setPen(QPen(QColor(0, 229, 255, 135), 1.1))
                else:
                    p.setBrush(QColor(24, 28, 40, 155))
                    p.setPen(QPen(QColor(68, 76, 98, 120), 1.0))
                p.drawPath(wedge)

                rad_cw = math.radians(center_cw)
                lbl_r = (outer_r + inner_r) * 0.52
                lx = cx + math.sin(rad_cw) * lbl_r
                ly = cy - math.cos(rad_cw) * lbl_r
                short = name if len(name) <= 13 else name[:12] + "…"
                p.setFont(QFont("Inter", 8, QFont.Weight.Bold if is_sel else QFont.Weight.Medium))
                p.setPen(QColor("#FFFFFF") if is_sel else (QColor("#00E5FF") if is_act else QColor("#D6DCEB")))
                p.drawText(QRectF(lx - 48, ly - 12, 96, 24), Qt.AlignmentFlag.AlignCenter, short)

        # Center hub
        p.setPen(QPen(acc if self._selected_idx >= 0 else QColor(88, 96, 120, 210), 2.0))
        p.setBrush(QColor(15, 18, 26, 248))
        p.drawEllipse(QPointF(cx, cy), inner_r, inner_r)

        dot_x = cx + self._stick_x * (inner_r * 0.62)
        dot_y = cy - self._stick_y * (inner_r * 0.62)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 140))
        p.drawEllipse(QPointF(dot_x, dot_y), 5.5, 5.5)

        center_lbl = self.selected_profile_name() or "Keep Current"
        if len(center_lbl) > 14:
            center_lbl = center_lbl[:13] + "…"
        p.setFont(QFont("Inter", 8, QFont.Weight.Bold))
        p.setPen(QColor("#FFFFFF") if self._selected_idx >= 0 else QColor("#9AA4BD"))
        p.drawText(QRectF(cx - 48, cy - 16, 96, 32), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, center_lbl)
        p.end()
