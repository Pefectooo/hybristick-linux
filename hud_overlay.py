"""Translucent always-on-top Freeplay HUD overlay for HybriStick Linux."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen, QRadialGradient
from PyQt6.QtWidgets import QWidget


class FreeplayHudWindow(QWidget):
    """Draggable, optionally click-through mini stick & active macro overlay."""

    position_changed = pyqtSignal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._click_through = False
        self._drag_offset: QPoint | None = None
        self._raw_x = 0.0
        self._raw_y = 0.0
        self._out_x = 0.0
        self._out_y = 0.0
        self._profile_name = ""
        self._macro_name = ""
        self._accent = QColor("#FF2E4C")

        self.setFixedSize(212, 196)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._apply_window_flags()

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

    def set_state(
        self,
        raw_x: float,
        raw_y: float,
        out_x: float,
        out_y: float,
        profile_name: str = "",
        macro_name: str = "",
    ) -> None:
        changed = (
            abs(raw_x - self._raw_x) > 1e-3
            or abs(raw_y - self._raw_y) > 1e-3
            or abs(out_x - self._out_x) > 1e-3
            or abs(out_y - self._out_y) > 1e-3
            or profile_name != self._profile_name
            or macro_name != self._macro_name
        )
        if not changed:
            return
        self._raw_x = raw_x
        self._raw_y = raw_y
        self._out_x = out_x
        self._out_y = out_y
        self._profile_name = profile_name
        self._macro_name = macro_name
        if self.isVisible():
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._click_through and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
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

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        # Translucent obsidian capsule
        p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 110), 1.2))
        p.setBrush(QColor(11, 12, 16, 205))
        p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 14.0, 14.0)

        # Header caption
        p.setFont(QFont("JetBrains Mono", 7, QFont.Weight.Bold))
        p.setPen(QColor("#8C96B0"))
        prof_short = self._profile_name if len(self._profile_name) <= 22 else self._profile_name[:21] + "…"
        p.drawText(QRectF(10, 6, w - 50, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, prof_short or "HybriStick")

        mode_txt = "LOCK" if self._click_through else "DRAG"
        p.setPen(QColor("#00E5FF") if self._click_through else QColor("#69728C"))
        p.drawText(QRectF(w - 46, 6, 36, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, mode_txt)

        # Mini 2D stick ring
        side = 122.0
        rect = QRectF((w - side) * 0.5, 26.0, side, side)
        center = rect.center()
        half = side * 0.5

        p.setPen(QPen(QColor("#262C3C"), 1.0))
        p.setBrush(QColor(17, 19, 27, 210))
        p.drawRect(rect)
        p.setPen(QPen(QColor("#333B52"), 1.0, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(center, half, half)
        p.setPen(QPen(QColor("#1F2433"), 1.0))
        p.drawLine(QPointF(rect.left(), center.y()), QPointF(rect.right(), center.y()))
        p.drawLine(QPointF(center.x(), rect.top()), QPointF(center.x(), rect.bottom()))

        raw_pt = QPointF(center.x() + self._raw_x * half, center.y() - self._raw_y * half)
        out_pt = QPointF(center.x() + self._out_x * half, center.y() - self._out_y * half)

        # Raw cyan dot
        p.setPen(QPen(QColor(0, 229, 255, 200), 1.2))
        p.setBrush(QColor(0, 229, 255, 80))
        p.drawEllipse(raw_pt, 4.5, 4.5)

        # Output accent glowing dot
        halo = QRadialGradient(out_pt, 12.0)
        halo.setColorAt(0.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 170))
        halo.setColorAt(1.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(out_pt, 12.0, 12.0)
        p.setBrush(self._accent)
        p.drawEllipse(out_pt, 5.0, 5.0)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(out_pt, 1.8, 1.8)

        # Bottom telemetry / active macro pill
        bot_r = QRectF(10.0, h - 34.0, w - 20.0, 24.0)
        if self._macro_name:
            p.setPen(QPen(QColor("#00E5FF"), 1.0))
            p.setBrush(QColor(0, 229, 255, 42))
            p.drawRoundedRect(bot_r, 6.0, 6.0)
            p.setPen(QColor("#7BF2FF"))
            mtxt = f"MACRO: {self._macro_name}"
            if len(mtxt) > 25:
                mtxt = mtxt[:24] + "…"
            p.drawText(bot_r, Qt.AlignmentFlag.AlignCenter, mtxt)
        else:
            p.setPen(QPen(QColor("#232836"), 1.0))
            p.setBrush(QColor(15, 17, 23, 210))
            p.drawRoundedRect(bot_r, 6.0, 6.0)
            p.setPen(QColor("#D9DFEE"))
            p.drawText(
                bot_r,
                Qt.AlignmentFlag.AlignCenter,
                f"OUT {self._out_x:+.2f}, {self._out_y:+.2f}",
            )
        p.end()
