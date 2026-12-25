"""Vector Gamepad Overlay HUD for HybriStick Linux (PS5 DualSense, PS4 DS4, Xbox One/Series).

Supports multiple controller layouts, visual skins (Obsidian Matte, Esports White, Minimal Outline),
live analog sticks, progressive LT/RT trigger fills, LB/RB bumpers, D-pad, face buttons,
draggable positioning, and optional click-through lock.
"""

from __future__ import annotations

import math
from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QMenu, QWidget

HUD_LAYOUTS: tuple[tuple[str, str], ...] = (
    ("ps5", "PS5 DualSense"),
    ("ps4", "PS4 DualShock 4"),
    ("xbox", "Xbox One / Series"),
)

HUD_STYLES: tuple[tuple[str, str], ...] = (
    ("obsidian", "Obsidian Matte"),
    ("white", "Esports White"),
    ("outline", "Minimal Outline"),
)

# Linux evdev button codes
_BTN_SOUTH = 304   # A / Cross
_BTN_EAST = 305    # B / Circle
_BTN_NORTH = 307   # X / Square (evdev: 307=BTN_NORTH/X on Xbox? Wait: 307=BTN_NORTH/X, 308=BTN_WEST/Y)
_BTN_WEST = 308
_BTN_TL = 310      # LB / L1
_BTN_TR = 311      # RB / R1
_BTN_SELECT = 314  # Back / Share
_BTN_START = 315   # Start / Options
_BTN_MODE = 316    # Guide / PS
_BTN_THUMBL = 317  # L3
_BTN_THUMBR = 318  # R3
_BTN_DPAD_UP = 544
_BTN_DPAD_DOWN = 545
_BTN_DPAD_LEFT = 546
_BTN_DPAD_RIGHT = 547


class FreeplayHudWindow(QWidget):
    """Frameless, translucent, always-on-top vector Gamepad Overlay HUD."""

    position_changed = pyqtSignal(int, int)
    settings_changed = pyqtSignal(str, str, float, bool)

    BASE_W = 300
    BASE_H = 216

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._click_through = False
        self._drag_offset: QPoint | None = None
        self._layout_key = "ps5"   # ps5 | ps4 | xbox
        self._style_key = "obsidian"  # obsidian | white | outline
        self._scale = 1.0
        self._accent = QColor("#FF2E4C")

        # Live controller state (Cartesian Y-up for sticks)
        self._lx = 0.0
        self._ly = 0.0
        self._rx = 0.0
        self._ry = 0.0
        self._lt = 0.0  # 0.0 .. 1.0
        self._rt = 0.0  # 0.0 .. 1.0
        self._buttons: frozenset[int] = frozenset()
        self._hat_x = 0
        self._hat_y = 0
        self._profile_name = ""
        self._macro_name = ""

        self._apply_scale()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._apply_window_flags()

    def _apply_scale(self) -> None:
        s = max(0.65, min(1.50, float(self._scale)))
        self._scale = s
        self.setFixedSize(int(round(self.BASE_W * s)), int(round(self.BASE_H * s)))

    def _apply_window_flags(self) -> None:
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        was_vis = self.isVisible()
        self.setWindowFlags(flags)
        if was_vis:
            self.show()

    def set_layout_key(self, key: str) -> None:
        if key in ("ps5", "ps4", "xbox") and key != self._layout_key:
            self._layout_key = key
            self.update()

    def set_style_key(self, key: str) -> None:
        if key in ("obsidian", "white", "outline") and key != self._style_key:
            self._style_key = key
            self.update()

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
        self._apply_window_flags()
        self.update()

    def is_click_through(self) -> bool:
        return self._click_through

    def set_accent_color(self, hex_color: str) -> None:
        col = QColor(hex_color)
        if col.isValid() and col != self._accent:
            self._accent = col
            self.update()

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
        self._lx = max(-1.0, min(1.0, lx))
        self._ly = max(-1.0, min(1.0, ly))
        self._rx = max(-1.0, min(1.0, rx))
        self._ry = max(-1.0, min(1.0, ry))
        self._lt = max(0.0, min(1.0, lt))
        self._rt = max(0.0, min(1.0, rt))
        self._buttons = bset
        self._hat_x = hat_x
        self._hat_y = hat_y
        self._profile_name = profile_name
        self._macro_name = macro_name
        if self.isVisible():
            self.update()

    # Backward-compatible helper used by tests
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
        if not self._click_through:
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                self._open_context_menu(event.globalPosition().toPoint())
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and not self._click_through:
            pos = event.globalPosition().toPoint() - self._drag_offset
            self.move(pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            g = self.geometry()
            self.position_changed.emit(int(g.x()), int(g.y()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _open_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        lay_menu = menu.addMenu("Controller Layout")
        for key, label in HUD_LAYOUTS:
            act = lay_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._layout_key == key)
            act.triggered.connect(lambda _c=False, k=key: self._pick_option(layout=k))

        sty_menu = menu.addMenu("Visual Style")
        for key, label in HUD_STYLES:
            act = sty_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._style_key == key)
            act.triggered.connect(lambda _c=False, k=key: self._pick_option(style=k))

        scl_menu = menu.addMenu("Overlay Size")
        for val, label in ((0.75, "Compact (75%)"), (1.0, "Normal (100%)"), (1.25, "Large (125%)")):
            act = scl_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(abs(self._scale - val) < 0.05)
            act.triggered.connect(lambda _c=False, v=val: self._pick_option(scale=v))

        menu.addSeparator()
        lock_act = menu.addAction("Lock Click-Through (Ctrl+K to unlock)")
        lock_act.triggered.connect(lambda: self._pick_option(click_through=True))
        menu.exec(global_pos)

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

    # ------------------------------------------------------------------
    # Vector Controller Rendering (300 x 216 logical canvas)
    # ------------------------------------------------------------------

    def _palette(self) -> dict[str, QColor]:
        acc = self._accent
        if self._style_key == "white":
            return {
                "body": QColor(232, 236, 244, 240),
                "body_dark": QColor(30, 34, 46, 245),
                "border": QColor(170, 178, 196, 220),
                "well": QColor(24, 28, 38, 235),
                "btn_bg": QColor(34, 39, 52, 235),
                "btn_border": QColor(90, 98, 120, 200),
                "btn_fg": QColor(235, 240, 248),
                "stick_cap": QColor(245, 247, 252),
                "accent": acc,
            }
        if self._style_key == "outline":
            return {
                "body": QColor(12, 14, 20, 115),
                "body_dark": QColor(12, 14, 20, 150),
                "border": QColor(acc.red(), acc.green(), acc.blue(), 190),
                "well": QColor(10, 12, 18, 160),
                "btn_bg": QColor(16, 19, 28, 175),
                "btn_border": QColor(135, 145, 175, 165),
                "btn_fg": QColor(225, 232, 245),
                "stick_cap": QColor(230, 236, 248, 220),
                "accent": acc,
            }
        # Default: Obsidian Matte (sleek dark pro-esports look)
        return {
            "body": QColor(34, 37, 46, 242),
            "body_dark": QColor(18, 20, 27, 248),
            "border": QColor(62, 68, 86, 225),
            "well": QColor(16, 18, 25, 245),
            "btn_bg": QColor(26, 29, 39, 245),
            "btn_border": QColor(82, 90, 112, 210),
            "btn_fg": QColor(220, 226, 240),
            "stick_cap": QColor(236, 240, 248),
            "accent": acc,
        }

    def _build_body_path(self) -> QPainterPath:
        """Build smooth symmetric controller silhouette in 300x216 logical coordinates."""
        path = QPainterPath()
        if self._layout_key == "xbox":
            # Wider, sculpted Xbox One / Series silhouette
            path.moveTo(78, 42)
            path.cubicTo(115, 36, 185, 36, 222, 42)
            path.cubicTo(255, 48, 276, 86, 278, 134)
            path.cubicTo(280, 174, 266, 198, 246, 196)
            path.cubicTo(226, 194, 212, 162, 196, 152)
            path.cubicTo(174, 144, 126, 144, 104, 152)
            path.cubicTo(88, 162, 74, 194, 54, 196)
            path.cubicTo(34, 198, 20, 174, 22, 134)
            path.cubicTo(24, 86, 45, 48, 78, 42)
            path.closeSubpath()
        elif self._layout_key == "ps4":
            # Classic rounded DualShock 4 grips
            path.moveTo(72, 46)
            path.cubicTo(112, 42, 188, 42, 228, 46)
            path.cubicTo(258, 52, 274, 92, 274, 142)
            path.cubicTo(274, 180, 256, 198, 238, 194)
            path.cubicTo(220, 190, 208, 158, 194, 150)
            path.cubicTo(176, 146, 124, 146, 106, 150)
            path.cubicTo(92, 158, 80, 190, 62, 194)
            path.cubicTo(44, 198, 26, 180, 26, 142)
            path.cubicTo(26, 92, 42, 52, 72, 46)
            path.closeSubpath()
        else:
            # PS5 DualSense sleek tapered horns (matches modern RL overlays)
            path.moveTo(72, 44)
            path.cubicTo(110, 40, 190, 40, 228, 44)
            path.cubicTo(258, 48, 274, 88, 280, 142)
            path.cubicTo(284, 178, 268, 202, 250, 198)
            path.cubicTo(232, 194, 214, 160, 198, 152)
            path.cubicTo(176, 146, 124, 146, 102, 152)
            path.cubicTo(86, 160, 68, 194, 50, 198)
            path.cubicTo(32, 202, 16, 178, 20, 142)
            path.cubicTo(26, 88, 42, 48, 72, 44)
            path.closeSubpath()
        return path

    def _draw_trigger(self, p: QPainter, rect: QRectF, val: float, pal: dict[str, QColor]) -> None:
        acc = pal["accent"]
        p.setPen(QPen(pal["border"], 1.1))
        p.setBrush(pal["body_dark"])
        p.drawRoundedRect(rect, 6.0, 6.0)
        if val > 0.01:
            fh = rect.height() * val
            fill_r = QRectF(rect.left() + 1.0, rect.bottom() - fh, rect.width() - 2.0, fh)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(acc)
            p.drawRoundedRect(fill_r, 5.0, 5.0)

    def _draw_bumper(self, p: QPainter, rect: QRectF, pressed: bool, pal: dict[str, QColor]) -> None:
        acc = pal["accent"]
        p.setPen(QPen(acc if pressed else pal["border"], 1.2))
        p.setBrush(acc if pressed else pal["body_dark"])
        p.drawRoundedRect(rect, 5.0, 5.0)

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
        acc = pal["accent"]
        mag = min(1.0, math.hypot(x, y))
        # Outer well
        p.setPen(QPen(pal["border"], 1.3))
        p.setBrush(pal["well"])
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        # Deflected cap position
        travel = radius * 0.48
        kx = cx + x * travel
        ky = cy - y * travel
        cap_r = radius * 0.64

        if mag > 0.06 or clicked:
            halo = QRadialGradient(QPointF(kx, ky), cap_r * 1.55)
            halo.setColorAt(0.0, QColor(acc.red(), acc.green(), acc.blue(), 155 if clicked else int(125 * mag)))
            halo.setColorAt(1.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(kx, ky), cap_r * 1.55, cap_r * 1.55)

        rim_col = acc if (mag > 0.08 or clicked) else pal["btn_border"]
        p.setPen(QPen(rim_col, 2.2 if (mag > 0.08 or clicked) else 1.4))
        p.setBrush(acc if clicked else pal["stick_cap"])
        p.drawEllipse(QPointF(kx, ky), cap_r, cap_r)

    def _draw_dpad(self, p: QPainter, cx: float, cy: float, pal: dict[str, QColor]) -> None:
        acc = pal["accent"]
        up = self._hat_y < 0 or _BTN_DPAD_UP in self._buttons
        down = self._hat_y > 0 or _BTN_DPAD_DOWN in self._buttons
        left = self._hat_x < 0 or _BTN_DPAD_LEFT in self._buttons
        right = self._hat_x > 0 or _BTN_DPAD_RIGHT in self._buttons

        arm_w, arm_l = 10.0, 12.0
        arms = (
            (QRectF(cx - arm_w * 0.5, cy - arm_w * 0.5 - arm_l, arm_w, arm_l + 2), up),
            (QRectF(cx - arm_w * 0.5, cy + arm_w * 0.5 - 2, arm_w, arm_l + 2), down),
            (QRectF(cx - arm_w * 0.5 - arm_l, cy - arm_w * 0.5, arm_l + 2, arm_w), left),
            (QRectF(cx + arm_w * 0.5 - 2, cy - arm_w * 0.5, arm_l + 2, arm_w), right),
        )
        # Center pivot
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal["btn_bg"])
        p.drawRect(QRectF(cx - arm_w * 0.5, cy - arm_w * 0.5, arm_w, arm_w))
        for rect, pressed in arms:
            p.setPen(QPen(acc if pressed else pal["btn_border"], 1.1))
            p.setBrush(acc if pressed else pal["btn_bg"])
            p.drawRoundedRect(rect, 2.5, 2.5)

    def _draw_face_buttons(self, p: QPainter, cx: float, cy: float, pal: dict[str, QColor]) -> None:
        acc = pal["accent"]
        is_ps = self._layout_key in ("ps5", "ps4")
        spread = 17.5
        btn_r = 7.6
        # (dx, dy, code, ps_sym, xbox_sym)
        specs = (
            (0.0, spread, _BTN_SOUTH, "✕", "A"),
            (spread, 0.0, _BTN_EAST, "○", "B"),
            (-spread, 0.0, _BTN_WEST, "□", "X"),
            (0.0, -spread, _BTN_NORTH, "△", "Y"),
        )
        p.setFont(QFont("Inter", 7, QFont.Weight.Bold))
        for dx, dy, code, ps_lbl, xb_lbl in specs:
            bx, by = cx + dx, cy + dy
            # Map evdev NORTH/WEST cleanly for Xbox vs PlayStation
            if code == _BTN_WEST:
                pressed = _BTN_NORTH in self._buttons or _BTN_WEST in self._buttons and False
                pressed = _BTN_NORTH in self._buttons if not is_ps else _BTN_NORTH in self._buttons
            # Exact Linux evdev Xbox/PS mapping:
            # 304=SOUTH(A/Cross), 305=EAST(B/Circle), 307=NORTH(X/Square on Xbox, Triangle on PS), 308=WEST(Y/Triangle on Xbox, Square on PS)
            if code == _BTN_SOUTH:
                pressed = _BTN_SOUTH in self._buttons
            elif code == _BTN_EAST:
                pressed = _BTN_EAST in self._buttons
            elif code == _BTN_WEST:
                pressed = (_BTN_WEST if is_ps else _BTN_NORTH) in self._buttons
            else:
                pressed = (_BTN_NORTH if is_ps else _BTN_WEST) in self._buttons

            p.setPen(QPen(acc if pressed else pal["btn_border"], 1.2))
            p.setBrush(acc if pressed else pal["btn_bg"])
            p.drawEllipse(QPointF(bx, by), btn_r, btn_r)
            p.setPen(QColor("#FFFFFF") if pressed else pal["btn_fg"])
            p.drawText(
                QRectF(bx - btn_r, by - btn_r, btn_r * 2.0, btn_r * 2.0),
                Qt.AlignmentFlag.AlignCenter,
                ps_lbl if is_ps else xb_lbl,
            )

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self._scale, self._scale)

        pal = self._palette()
        acc = pal["accent"]

        # 1. Top Triggers (LT / RT) behind shoulders
        self._draw_trigger(p, QRectF(56, 8, 36, 26), self._lt, pal)
        self._draw_trigger(p, QRectF(208, 8, 36, 26), self._rt, pal)

        # 2. Bumpers (LB / RB)
        self._draw_bumper(p, QRectF(52, 33, 46, 12), _BTN_TL in self._buttons, pal)
        self._draw_bumper(p, QRectF(202, 33, 46, 12), _BTN_TR in self._buttons, pal)

        # 3. Main Controller Body
        body_path = self._build_body_path()
        p.setPen(QPen(pal["border"], 1.6))
        p.setBrush(pal["body"])
        p.drawPath(body_path)

        # DualSense / DS4 center dark trim & touchpad
        if self._layout_key in ("ps5", "ps4"):
            trim = QPainterPath()
            trim.moveTo(106, 44)
            trim.lineTo(194, 44)
            trim.lineTo(186, 146)
            trim.lineTo(114, 146)
            trim.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pal["body_dark"])
            p.drawPath(trim)

            # Touchpad
            tp = QRectF(112, 48, 76, 42)
            p.setPen(QPen(pal["border"], 1.0))
            p.setBrush(pal["btn_bg"])
            p.drawRoundedRect(tp, 6.0, 6.0)
        else:
            # Xbox Guide button (top center)
            g_pressed = _BTN_MODE in self._buttons
            p.setPen(QPen(acc if g_pressed else pal["btn_border"], 1.4))
            p.setBrush(acc if g_pressed else pal["body_dark"])
            p.drawEllipse(QPointF(150, 68), 11.0, 11.0)

        # Small Select/Start pills
        sel_p = _BTN_SELECT in self._buttons
        st_p = _BTN_START in self._buttons
        p.setPen(QPen(acc if sel_p else pal["btn_border"], 1.0))
        p.setBrush(acc if sel_p else pal["btn_bg"])
        p.drawRoundedRect(QRectF(101 if self._layout_key != "xbox" else 124, 54 if self._layout_key != "xbox" else 86, 7, 13) if self._layout_key != "xbox" else QRectF(124, 86, 13, 7), 3.0, 3.0)
        p.setPen(QPen(acc if st_p else pal["btn_border"], 1.0))
        p.setBrush(acc if st_p else pal["btn_bg"])
        p.drawRoundedRect(QRectF(192 if self._layout_key != "xbox" else 163, 54 if self._layout_key != "xbox" else 86, 7, 13) if self._layout_key != "xbox" else QRectF(163, 86, 13, 7), 3.0, 3.0)

        # 4. Sticks, D-Pad & Face Buttons (layout-specific positions!)
        if self._layout_key == "xbox":
            # Asymmetric: Left Stick top-left, D-Pad bottom-left, Face top-right, Right Stick bottom-right
            self._draw_stick(p, 74, 88, 20.0, self._lx, self._ly, _BTN_THUMBL in self._buttons, pal)
            self._draw_dpad(p, 108, 128, pal)
            self._draw_face_buttons(p, 224, 88, pal)
            self._draw_stick(p, 192, 128, 20.0, self._rx, self._ry, _BTN_THUMBR in self._buttons, pal)
        else:
            # Symmetrical PlayStation (PS5 / PS4): D-Pad top-left, Face top-right, Both Sticks bottom-center
            self._draw_dpad(p, 72, 86, pal)
            self._draw_face_buttons(p, 228, 86, pal)
            self._draw_stick(p, 114, 124, 19.5, self._lx, self._ly, _BTN_THUMBL in self._buttons, pal)
            self._draw_stick(p, 186, 124, 19.5, self._rx, self._ry, _BTN_THUMBR in self._buttons, pal)

        # 5. Active Macro pill floating cleanly at bottom center when a macro runs
        if self._macro_name:
            pill = QRectF(72, 194, 156, 18)
            p.setPen(QPen(QColor("#00E5FF"), 1.0))
            p.setBrush(QColor(11, 14, 22, 225))
            p.drawRoundedRect(pill, 6.0, 6.0)
            p.setFont(QFont("JetBrains Mono", 7, QFont.Weight.Bold))
            p.setPen(QColor("#7BF2FF"))
            mtxt = self._macro_name if len(self._macro_name) <= 20 else self._macro_name[:19] + "…"
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, f"MACRO: {mtxt}")

        p.end()
