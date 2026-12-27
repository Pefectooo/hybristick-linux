"""Custom antialiased PyQt6 widgets for HybriStick Linux."""

from __future__ import annotations

from collections import deque
import math
from pathlib import Path

from PyQt6.QtCore import QEasingCurve, QLocale, QPointF, QRectF, QSize, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from math_engine import (
    DEFAULT_CURVE_POINTS,
    StickConfig,
    build_curve_lut,
    compute_boost_zone_inner_radius,
    compute_inner_deadzone_center_polygon,
    compute_outer_boundary_polygon,
    compute_post_deadzone_magnitude,
    eval_curve_lut,
    get_axial_strip_halfwidth,
)

COLOR_BG = QColor("#0B0C10")
COLOR_SURFACE = QColor("#0E1016")
COLOR_CARD = QColor("#13151C")
COLOR_BORDER = QColor("#232734")
COLOR_GRID = QColor("#1E2330")
COLOR_TEXT = QColor("#E8ECF5")
COLOR_MUTED = QColor("#7A8299")
COLOR_CRIMSON = QColor("#FF2E4C")
COLOR_CYAN = QColor("#00E5FF")
COLOR_GREEN = QColor("#36E080")

ACCENT_THEMES: dict[str, tuple[str, str, str]] = {
    "crimson": ("Obsidian Crimson", "#FF2E4C", "#FF4D67"),
    "cyan": ("Cyber Cyan", "#00B8E6", "#33D6FF"),
    "emerald": ("Emerald Pulse", "#22C572", "#47E392"),
    "violet": ("Hyper Violet", "#9B6BFF", "#B894FF"),
    "amber": ("Solar Amber", "#F59E0B", "#FFB84D"),
}

SURFACE_THEMES: dict[str, tuple[str, str, str, str]] = {
    # key: (label, window_bg, card_bg, border)
    "obsidian": ("Obsidian Dark", "#0B0D12", "#12151E", "#232734"),
    "oled": ("True OLED Black", "#000000", "#07080B", "#1A1D26"),
    "slate": ("Nordic Slate", "#121722", "#1A2232", "#2D3952"),
}


def set_accent_theme(key: str) -> tuple[str, str]:
    """Update shared accent QColor in-place and return (primary_hex, light_hex)."""
    _label, primary, light = ACCENT_THEMES.get(key, ACCENT_THEMES["crimson"])
    COLOR_CRIMSON.setNamedColor(primary)
    return (primary, light)


def _draw_fallback_icon(size: int = 128) -> QPixmap:
    """Render an antialiased programmatic icon mirroring assets/hybristick-linux.svg."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    s = float(size)
    grad = QRadialGradient(QPointF(s * 0.5, s * 0.5), s * 0.58)
    grad.setColorAt(0.0, QColor("#191D28"))
    grad.setColorAt(1.0, COLOR_BG)
    p.setBrush(grad)
    p.setPen(QPen(COLOR_BORDER, s * 0.02))
    p.drawRoundedRect(QRectF(s * 0.05, s * 0.05, s * 0.90, s * 0.90), s * 0.20, s * 0.20)

    # Subtle cyan axes & diagonals.
    p.setPen(QPen(QColor(0, 229, 255, 62), max(1.0, s * 0.012)))
    p.drawLine(QPointF(s * 0.5, s * 0.17), QPointF(s * 0.5, s * 0.83))
    p.drawLine(QPointF(s * 0.17, s * 0.5), QPointF(s * 0.83, s * 0.5))

    diag_pen = QPen(QColor(0, 229, 255, 42), max(1.0, s * 0.01), Qt.PenStyle.DashLine)
    p.setPen(diag_pen)
    p.drawLine(QPointF(s * 0.22, s * 0.22), QPointF(s * 0.78, s * 0.78))
    p.drawLine(QPointF(s * 0.78, s * 0.22), QPointF(s * 0.22, s * 0.78))

    # Hybrid square outer boundary with soft glow.
    outer_rect = QRectF(s * 0.19, s * 0.19, s * 0.62, s * 0.62)
    p.setBrush(QColor(255, 46, 76, 18))
    p.setPen(QPen(QColor(255, 46, 76, 75), s * 0.06))
    p.drawRoundedRect(outer_rect, s * 0.15, s * 0.15)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(COLOR_CRIMSON, s * 0.025))
    p.drawRoundedRect(outer_rect, s * 0.15, s * 0.15)

    # Inner deadzone circle.
    p.setBrush(QColor(0, 229, 255, 22))
    p.setPen(QPen(QColor(0, 229, 255, 175), max(1.0, s * 0.014)))
    p.drawEllipse(QPointF(s * 0.5, s * 0.5), s * 0.11, s * 0.11)

    # Raw & output dots.
    p.setPen(QPen(QColor("#2D3344"), max(1.0, s * 0.014)))
    p.drawLine(QPointF(s * 0.5, s * 0.5), QPointF(s * 0.73, s * 0.27))

    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 229, 255, 195))
    p.drawEllipse(QPointF(s * 0.65, s * 0.35), s * 0.04, s * 0.04)

    out_pt = QPointF(s * 0.73, s * 0.27)
    halo = QRadialGradient(out_pt, s * 0.12)
    halo.setColorAt(0.0, QColor(255, 46, 76, 170))
    halo.setColorAt(1.0, QColor(255, 46, 76, 0))
    p.setBrush(halo)
    p.drawEllipse(out_pt, s * 0.12, s * 0.12)

    p.setBrush(COLOR_CRIMSON)
    p.drawEllipse(out_pt, s * 0.058, s * 0.058)
    p.setBrush(QColor("#FFFFFF"))
    p.drawEllipse(out_pt, s * 0.023, s * 0.023)

    p.end()
    return pm


def create_app_icon(svg_path: Path | None = None) -> QIcon:
    """Load the SVG icon when Qt SVG rendering works, otherwise return a crisp painted fallback."""
    if svg_path is not None and svg_path.exists():
        icon = QIcon(str(svg_path))
        if not icon.isNull():
            test_pm = icon.pixmap(64, 64)
            if not test_pm.isNull():
                return icon
    icon = QIcon()
    for sz in (32, 64, 128):
        icon.addPixmap(_draw_fallback_icon(sz))
    return icon


def _lerp_color(c0: QColor, c1: QColor, t: float) -> QColor:
    u = max(0.0, min(1.0, t))
    return QColor(
        int(round(c0.red() + (c1.red() - c0.red()) * u)),
        int(round(c0.green() + (c1.green() - c0.green()) * u)),
        int(round(c0.blue() + (c1.blue() - c0.blue()) * u)),
        int(round(c0.alpha() + (c1.alpha() - c0.alpha()) * u)),
    )


class ToggleSwitch(QAbstractButton):
    """Modern pill-shaped animated toggle switch replacing default checkboxes."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(44, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._knob_pos: float = 0.0
        self._hovered: bool = False
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(120)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)
        self.toggled.connect(self._on_toggled_anim)

    def _on_anim_value(self, val) -> None:
        self._knob_pos = float(val)
        self.update()

    def _on_toggled_anim(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        if not self.isVisible():
            self._anim.stop()
            self._knob_pos = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._knob_pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:
        was_blocked = self.signalsBlocked()
        super().setChecked(checked)
        if was_blocked or not self.isVisible():
            self._anim.stop()
            self._knob_pos = 1.0 if checked else 0.0
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(44, 24)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        radius = rect.height() * 0.5
        t = self._knob_pos
        enabled = self.isEnabled()

        if enabled:
            track = _lerp_color(QColor("#202431"), QColor("#FF2E4C"), t)
            border_off = QColor("#454E68") if self._hovered else QColor("#31384B")
            border_on = QColor(255, 92, 117, 175) if self._hovered else QColor(255, 46, 76, 115)
            border = _lerp_color(border_off, border_on, t)
            pen_w = 1.0 + 1.2 * t
            p.setPen(QPen(border, pen_w))
            p.setBrush(track)
        else:
            track = _lerp_color(QColor("#171A22"), QColor("#6E2D38"), t)
            border = _lerp_color(QColor("#222633"), QColor("#434A5F"), t)
            p.setPen(QPen(border, 1.0))
            p.setBrush(track)

        p.drawRoundedRect(rect, radius, radius)

        knob_d = rect.height() - 6.0
        left_x = rect.left() + 3.0
        right_x = rect.right() - knob_d - 3.0
        kx = left_x + (right_x - left_x) * t
        ky = rect.top() + 3.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF") if enabled else QColor("#8A92A8"))
        p.drawEllipse(QRectF(kx, ky, knob_d, knob_d))
        p.end()


class SegmentedControl(QWidget):
    """Mutually exclusive pill selector group styled via style.qss."""

    changed = pyqtSignal(str)

    def __init__(
        self,
        options: list[tuple[str, str]],
        parent: QWidget | None = None,
        button_object_name: str = "SegmentBtn",
    ) -> None:
        super().__init__(parent)
        self._keys: list[str] = []
        self._buttons: dict[str, QPushButton] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        frame = QFrame(self)
        frame.setObjectName("SegmentedContainer")
        inner = QHBoxLayout(frame)
        inner.setContentsMargins(3, 3, 3, 3)
        inner.setSpacing(3)

        for key, label in options:
            btn = QPushButton(label, frame)
            btn.setObjectName(button_object_name)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _checked=False, k=key: self.changed.emit(k))
            self._group.addButton(btn)
            inner.addWidget(btn)
            self._keys.append(key)
            self._buttons[key] = btn

        outer.addWidget(frame)
        if self._keys:
            self._buttons[self._keys[0]].setChecked(True)

    def current_key(self) -> str:
        for key in self._keys:
            if self._buttons[key].isChecked():
                return key
        return self._keys[0] if self._keys else ""

    def set_current_key(self, key: str, emit: bool = False) -> None:
        btn = self._buttons.get(key)
        if btn is None:
            return
        changed = not btn.isChecked()
        btn.blockSignals(True)
        btn.setChecked(True)
        btn.blockSignals(False)
        if emit and changed:
            self.changed.emit(key)


class _SmoothSlider(QSlider):
    """Horizontal slider with click-anywhere jump and scroll-area-safe wheel handling."""

    def __init__(self, orientation: Qt.Orientation, parent: QWidget | None = None) -> None:
        super().__init__(orientation, parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _value_from_x(self, x: float) -> int:
        w = max(1.0, float(self.width() - 14))
        ratio = max(0.0, min(1.0, (x - 7.0) / w))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self._value_from_x(event.position().x()))
            self.setSliderDown(True)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.setValue(self._value_from_x(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        if not self.hasFocus():
            event.ignore()
            return
        super().wheelEvent(event)


class _SafeDoubleSpinBox(QDoubleSpinBox):
    """QDoubleSpinBox using C locale (dot decimals) and scroll-area-safe wheel handling."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setLocale(QLocale.c())
        self.setKeyboardTracking(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event) -> None:
        if not self.hasFocus():
            event.ignore()
            return
        super().wheelEvent(event)


class ValueSliderRow(QWidget):
    """Slim QSS slider paired with a right-aligned editable monospace numeric badge."""

    valueChanged = pyqtSignal(float)

    def __init__(
        self,
        title: str,
        min_val: float,
        max_val: float,
        step: float = 0.01,
        decimals: int = 2,
        subtitle: str = "",
        suffix: str = "",
        default_value: float | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._min = float(min_val)
        self._max = float(max_val)
        self._step = float(step)
        self._scale = max(1, int(round(1.0 / self._step)))
        self._value = self._min
        self._default_value = default_value

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 2)
        root.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("ControlLabel")
        if default_value is not None:
            self.title_label.setToolTip(f"Double-click to reset to {default_value:.{decimals}f}{suffix}")
        top.addWidget(self.title_label)

        if subtitle:
            self.subtitle_label = QLabel(subtitle, self)
            self.subtitle_label.setObjectName("MutedText")
            top.addWidget(self.subtitle_label)
        else:
            self.subtitle_label = None

        top.addStretch(1)
        root.addLayout(top)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(10)

        self.slider = _SmoothSlider(Qt.Orientation.Horizontal, self)
        self.slider.setMinimum(int(round(self._min * self._scale)))
        self.slider.setMaximum(int(round(self._max * self._scale)))
        self.slider.setSingleStep(1)
        self.slider.setPageStep(max(1, self._scale // 10))
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        controls.addWidget(self.slider, 1)

        self.spinbox = _SafeDoubleSpinBox(self)
        self.spinbox.setObjectName("ValueBadge")
        self.spinbox.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.spinbox.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.spinbox.setRange(self._min, self._max)
        self.spinbox.setSingleStep(self._step)
        self.spinbox.setDecimals(decimals)
        if suffix:
            self.spinbox.setSuffix(suffix)
        controls.addWidget(self.spinbox)

        root.addLayout(controls)

        self.slider.valueChanged.connect(self._on_slider_changed)
        self.spinbox.valueChanged.connect(self._on_spinbox_changed)

    def mouseDoubleClickEvent(self, event) -> None:
        if self._default_value is not None and self.isEnabled():
            self.set_value(self._default_value, emit=True)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _on_slider_changed(self, raw_int: int) -> None:
        val = max(self._min, min(self._max, raw_int / float(self._scale)))
        self._value = val
        self.spinbox.blockSignals(True)
        self.spinbox.setValue(val)
        self.spinbox.blockSignals(False)
        self.valueChanged.emit(val)

    def _on_spinbox_changed(self, raw_float: float) -> None:
        val = max(self._min, min(self._max, float(raw_float)))
        self._value = val
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(val * self._scale)))
        self.slider.blockSignals(False)
        self.valueChanged.emit(val)

    def value(self) -> float:
        return self._value

    def set_value(self, value: float, emit: bool = False) -> None:
        clamped = max(self._min, min(self._max, float(value)))
        changed = abs(clamped - self._value) > 1e-6
        self._value = clamped
        self.slider.blockSignals(True)
        self.spinbox.blockSignals(True)
        self.slider.setValue(int(round(clamped * self._scale)))
        self.spinbox.setValue(clamped)
        self.slider.blockSignals(False)
        self.spinbox.blockSignals(False)
        if emit and changed:
            self.valueChanged.emit(clamped)


class TelemetryBadge(QFrame):
    """Sleek mini telemetry readout tile with uppercase label and monospace value."""

    def __init__(self, label: str, initial_value: str = "--", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TelemetryBadge")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 7, 8, 7)
        layout.setSpacing(2)

        self._label = QLabel(label, self)
        self._label.setObjectName("TelemetryLabel")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._value = QLabel(initial_value, self)
        self._value.setObjectName("TelemetryValue")
        self._value.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(self._label)
        layout.addWidget(self._value)
        self._last_text: str = initial_value
        self._last_color: str | None = None

    def set_value(self, text: str, color: str | None = None) -> None:
        if text != self._last_text:
            self._last_text = text
            self._value.setText(text)
        if color != self._last_color:
            self._last_color = color
            self._value.setStyleSheet(f"color: {color};" if color else "")


class StatusDot(QWidget):
    """Compact glowing connection indicator dot."""

    def __init__(self, size: int = 10, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor("#FF2E4C")
        self.setFixedSize(size + 6, size + 6)

    def set_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c != self._color:
            self._color = c
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() * 0.5, self.height() * 0.5)
        r = min(self.width(), self.height()) * 0.30
        halo = QRadialGradient(center, r * 2.1)
        hc = QColor(self._color)
        hc.setAlpha(125)
        halo.setColorAt(0.0, hc)
        hc_zero = QColor(self._color)
        hc_zero.setAlpha(0)
        halo.setColorAt(1.0, hc_zero)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(center, r * 2.1, r * 2.1)
        p.setBrush(self._color)
        p.drawEllipse(center, r, r)
        p.end()


class StickVisualizerWidget(QWidget):
    """High-FPS antialiased 2D stick visualizer with drag-to-test simulation.

    Uses standard Cartesian display coordinates (+X right, +Y up).
    """

    simulated_raw_changed = pyqtSignal(float, float, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(340, 340)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(False)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self._config = StickConfig()
        self._inner_poly: list[tuple[float, float]] = []
        self._outer_poly: list[tuple[float, float]] = []
        self._axial_hw: float = 0.0
        self._boost_r: float | None = None

        self._raw_x = 0.0
        self._raw_y = 0.0
        self._out_x = 0.0
        self._out_y = 0.0
        self._stall_suppressed = False
        self._macro_suppressed = False
        self._active_macro_name = ""
        self._show_ghost = False
        self._peak_reach = 0.0
        self._circ_mode = False
        self._circ_sectors: list[float] = [0.0] * 72
        self._trail: deque[tuple[float, float]] = deque(maxlen=22)

        self._dragging = False
        self._pinned = False
        self._sim_x = 0.0
        self._sim_y = 0.0
        self._heatmap_mode = False
        self._heatmap_bins = 28
        self._heatmap_grid: list[int] = [0] * (28 * 28)
        self._heatmap_max = 0
        self._heatmap_total = 0

        # Cached QPainterPath / QPolygonF geometry rebuilt only on config or resize.
        self._cached_rect: QRectF | None = None
        self._outer_path = QPainterPath()
        self._boost_path = QPainterPath()
        self._dz_qpoly = QPolygonF()
        self._rebuild_geometry()

    def set_config(self, cfg: StickConfig) -> None:
        if cfg == self._config:
            return
        self._config = cfg
        self._rebuild_geometry()
        self.update()

    def set_active_macro_name(self, name: str) -> None:
        clean = (name or "").strip()
        if clean == self._active_macro_name:
            return
        self._active_macro_name = clean
        self.update()

    def _rebuild_geometry(self) -> None:
        self._inner_poly = compute_inner_deadzone_center_polygon(self._config, 24)
        self._outer_poly = compute_outer_boundary_polygon(self._config, 180)
        self._axial_hw = get_axial_strip_halfwidth(self._config)
        self._boost_r = compute_boost_zone_inner_radius(self._config)
        self._cached_rect = None

    def _ensure_cached_paths(self, rect: QRectF) -> None:
        if self._cached_rect is not None and self._cached_rect == rect:
            return
        self._cached_rect = QRectF(rect)
        center = rect.center()
        half = rect.width() * 0.5

        outer_path = QPainterPath()
        if self._outer_poly:
            poly = QPolygonF([self._to_px(x, y, rect) for x, y in self._outer_poly])
            outer_path.addPolygon(poly)
            outer_path.closeSubpath()
        self._outer_path = outer_path

        boost_path = QPainterPath()
        if self._boost_r is not None and not outer_path.isEmpty() and self._boost_r < 0.999:
            boost_path.setFillRule(Qt.FillRule.OddEvenFill)
            boost_path.addPath(outer_path)
            if self._boost_r > 0.01:
                br = half * self._boost_r
                boost_path.addEllipse(center, br, br)
        self._boost_path = boost_path

        if self._inner_poly:
            self._dz_qpoly = QPolygonF([self._to_px(x, y, rect) for x, y in self._inner_poly])
        else:
            self._dz_qpoly = QPolygonF()

    def set_stall_suppressed(self, suppressed: bool) -> None:
        if bool(suppressed) != self._stall_suppressed:
            self._stall_suppressed = bool(suppressed)
            self.update()

    def set_macro_suppressed(self, suppressed: bool) -> None:
        if bool(suppressed) != self._macro_suppressed:
            self._macro_suppressed = bool(suppressed)
            self.update()

    def set_show_ghost(self, show: bool) -> None:
        if bool(show) != self._show_ghost:
            self._show_ghost = bool(show)
            self.update()

    def set_peak_reach(self, peak_r: float) -> None:
        clamped = max(0.0, min(1.42, float(peak_r)))
        if abs(clamped - self._peak_reach) > 0.002:
            self._peak_reach = clamped
            if self._show_ghost:
                self.update()

    def set_circularity_mode(self, enabled: bool) -> None:
        want = bool(enabled)
        if want != self._circ_mode:
            self._circ_mode = want
            self.update()

    def reset_circularity(self) -> None:
        self._circ_sectors = [0.0] * 72
        self.update()

    def set_heatmap_mode(self, enabled: bool) -> None:
        want = bool(enabled)
        if want != self._heatmap_mode:
            self._heatmap_mode = want
            self.update()

    def reset_heatmap(self) -> None:
        self._heatmap_grid = [0] * (self._heatmap_bins * self._heatmap_bins)
        self._heatmap_max = 0
        self._heatmap_total = 0
        self.update()

    def get_heatmap_samples(self) -> int:
        return self._heatmap_total

    def get_circularity_stats(self) -> tuple[float, int]:
        """Return (avg_error_pct, covered_sectors) across the 72 5-degree perimeter sectors."""
        covered = [r for r in self._circ_sectors if r > 0.0]
        if not covered:
            return (0.0, 0)
        avg_err = sum(abs(r - 1.0) for r in covered) / float(len(covered)) * 100.0
        return (avg_err, len(covered))

    def set_state(self, raw_x: float, raw_y: float, out_x: float, out_y: float) -> None:
        moved = (
            abs(raw_x - self._raw_x) > 1e-4
            or abs(raw_y - self._raw_y) > 1e-4
            or abs(out_x - self._out_x) > 1e-4
            or abs(out_y - self._out_y) > 1e-4
        )
        self._raw_x = raw_x
        self._raw_y = raw_y
        self._out_x = out_x
        self._out_y = out_y

        if self._circ_mode:
            raw_r = math.hypot(raw_x, raw_y)
            if raw_r >= 0.55:
                ang = math.degrees(math.atan2(raw_y, raw_x)) % 360.0
                idx = int(ang / 5.0) % 72
                if raw_r > self._circ_sectors[idx]:
                    self._circ_sectors[idx] = min(1.42, raw_r)
                    moved = True

        if self._heatmap_mode and (moved or math.hypot(raw_x, raw_y) > 0.02):
            bins = self._heatmap_bins
            gx = min(bins - 1, max(0, int((out_x + 1.0) * 0.5 * bins)))
            gy = min(bins - 1, max(0, int((1.0 - out_y) * 0.5 * bins)))
            cell = gy * bins + gx
            nv = self._heatmap_grid[cell] + 1
            self._heatmap_grid[cell] = nv
            self._heatmap_total += 1
            if nv > self._heatmap_max:
                self._heatmap_max = nv
            moved = True

        trail_changed = False
        # Update trail smoothly so it fades when returning to rest.
        if (
            not self._trail
            or math.hypot(out_x - self._trail[-1][0], out_y - self._trail[-1][1]) > 0.0025
        ):
            self._trail.append((out_x, out_y))
            trail_changed = True
        elif len(self._trail) > 1:
            self._trail.popleft()
            trail_changed = True

        if moved or trail_changed:
            self.update()

    def clear_trail(self) -> None:
        self._trail.clear()
        self.update()

    def is_simulating(self) -> bool:
        return self._dragging or self._pinned

    def simulated_raw(self) -> tuple[float, float]:
        return (self._sim_x, self._sim_y)

    def _plot_rect(self) -> QRectF:
        top_pad = 44.0
        bot_pad = 26.0
        side_pad = 30.0
        avail_w = self.width() - 2.0 * side_pad
        avail_h = self.height() - top_pad - bot_pad
        side = max(120.0, min(avail_w, avail_h))
        left = (self.width() - side) * 0.5
        top = top_pad + (avail_h - side) * 0.5
        return QRectF(left, top, side, side)

    def _to_px(self, x: float, y: float, rect: QRectF) -> QPointF:
        cx = rect.center().x()
        cy = rect.center().y()
        half = rect.width() * 0.5
        return QPointF(cx + x * half, cy - y * half)

    def _from_px(self, pos: QPointF) -> tuple[float, float]:
        rect = self._plot_rect()
        half = max(1.0, rect.width() * 0.5)
        x = (pos.x() - rect.center().x()) / half
        y = -(pos.y() - rect.center().y()) / half
        mag = math.hypot(x, y)
        if mag > 1.0:
            x /= mag
            y /= mag
        return (x, y)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._pinned = False
            self._sim_x, self._sim_y = self._from_px(event.position())
            self.simulated_raw_changed.emit(self._sim_x, self._sim_y, True)
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            if self._pinned:
                self._pinned = False
                self._sim_x, self._sim_y = 0.0, 0.0
                self.simulated_raw_changed.emit(0.0, 0.0, False)
            else:
                self._pinned = True
                self._sim_x, self._sim_y = self._from_px(event.position())
                self.simulated_raw_changed.emit(self._sim_x, self._sim_y, True)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._sim_x, self._sim_y = self._from_px(event.position())
            self.simulated_raw_changed.emit(self._sim_x, self._sim_y, True)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            if not self._pinned:
                self._sim_x, self._sim_y = 0.0, 0.0
                self.simulated_raw_changed.emit(0.0, 0.0, False)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self._plot_rect()
        self._ensure_cached_paths(rect)
        center = rect.center()
        half = rect.width() * 0.5

        # Background subtle plate.
        p.setPen(QPen(QColor("#1E222E"), 1.0))
        p.setBrush(COLOR_SURFACE)
        p.drawRoundedRect(rect.adjusted(-8, -8, 8, 8), 14, 14)

        # Unit square boundary frame.
        p.setPen(QPen(QColor("#232836"), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(rect)

        # Radial dark radar rings (0.25, 0.50, 0.75, 1.00).
        for frac in (0.25, 0.50, 0.75):
            r = half * frac
            p.setPen(QPen(QColor("#1B202D"), 1.0))
            p.drawEllipse(center, r, r)
        p.setPen(QPen(QColor("#2C3346"), 1.2, Qt.PenStyle.DashLine))
        p.drawEllipse(center, half, half)

        # Outer deadzone saturation ring (when outer_deadzone > 0).
        if self._config.outer_deadzone > 1e-4:
            odz_r = half * (1.0 - self._config.outer_deadzone)
            p.setPen(QPen(QColor(255, 182, 71, 145), 1.3, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(center, odz_r, odz_r)

        # Circularity test polar trace (72 perimeter sectors, green near 1.00, amber if error > 6%).
        if self._heatmap_mode and self._heatmap_max > 0:
            bins = self._heatmap_bins
            cell_w = rect.width() / float(bins)
            cell_h = rect.height() / float(bins)
            inv_log = 1.0 / math.log1p(float(self._heatmap_max))
            p.setPen(Qt.PenStyle.NoPen)
            for gy in range(bins):
                row_off = gy * bins
                py = rect.top() + gy * cell_h
                for gx in range(bins):
                    val = self._heatmap_grid[row_off + gx]
                    if val <= 0:
                        continue
                    t = min(1.0, math.log1p(float(val)) * inv_log)
                    if t < 0.5:
                        u = t * 2.0
                        r_c = int(0 + 255 * u)
                        g_c = int(229 - 47 * u)
                        b_c = int(255 - 184 * u)
                    else:
                        u = (t - 0.5) * 2.0
                        r_c = 255
                        g_c = int(182 - 136 * u)
                        b_c = int(71 + 5 * u)
                    alpha = int(38 + 150 * t)
                    p.setBrush(QColor(r_c, g_c, b_c, alpha))
                    p.drawRoundedRect(
                        QRectF(rect.left() + gx * cell_w + 0.5, py + 0.5, cell_w - 1.0, cell_h - 1.0),
                        2.0,
                        2.0,
                    )

        if self._circ_mode:
            for idx, r_val in enumerate(self._circ_sectors):
                if r_val <= 0.0:
                    continue
                ang_rad = math.radians(idx * 5.0 + 2.5)
                px = center.x() + math.cos(ang_rad) * r_val * half
                py = center.y() - math.sin(ang_rad) * r_val * half
                err = abs(r_val - 1.0)
                col = QColor(54, 224, 128, 210) if err <= 0.06 else QColor(255, 182, 71, 220)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(px, py), 3.0, 3.0)

        # Axes crosshairs & faint cyan 45° diagonal guides.
        p.setPen(QPen(QColor("#252C3D"), 1.0))
        p.drawLine(QPointF(rect.left(), center.y()), QPointF(rect.right(), center.y()))
        p.drawLine(QPointF(center.x(), rect.top()), QPointF(center.x(), rect.bottom()))

        diag_pen = QPen(QColor(0, 229, 255, 42), 1.0, Qt.PenStyle.DashLine)
        p.setPen(diag_pen)
        p.drawLine(rect.topLeft(), rect.bottomRight())
        p.drawLine(rect.topRight(), rect.bottomLeft())

        # Diagonal boost zone fill (cached path between inner boost radius circle and outer polygon).
        if not self._boost_path.isEmpty():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 46, 76, 20))
            p.drawPath(self._boost_path)

            if self._boost_r is not None and self._boost_r > 0.02:
                br = half * self._boost_r
                p.setPen(QPen(QColor(255, 46, 76, 65), 1.0, Qt.PenStyle.DotLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(center, br, br)

        # Glowing outer hybrid boundary curve (cached).
        if not self._outer_path.isEmpty():
            p.setBrush(QColor(255, 46, 76, 10))
            p.setPen(QPen(QColor(255, 46, 76, 48), 5.0))
            p.drawPath(self._outer_path)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor("#FF2E4C"), 2.0))
            p.drawPath(self._outer_path)

        # Optional Ghost Reference & Peak Physical Reach overlay.
        if self._show_ghost:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 229, 255, 115), 1.3, Qt.PenStyle.DashLine))
            p.drawEllipse(center, half, half)
            if self._peak_reach > 0.05:
                pr = min(1.0, self._peak_reach) * half
                p.setPen(QPen(QColor(255, 182, 71, 185), 1.5, Qt.PenStyle.DotLine))
                p.drawEllipse(center, pr, pr)
                p.setFont(QFont("JetBrains Mono", 7, QFont.Weight.Bold))
                p.setPen(QColor("#FFB647"))
                p.drawText(
                    QRectF(rect.left() + 4, rect.bottom() - 16, 110, 14),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    f"PEAK {self._peak_reach:.2f}",
                )

        # Axial cross snap strips (for Cross or Hybrid inner deadzone).
        if self._axial_hw > 1e-4:
            strip_px = self._axial_hw * half
            p.setPen(QPen(QColor(0, 229, 255, 45), 1.0))
            p.setBrush(QColor(0, 229, 255, 22))
            p.drawRect(QRectF(rect.left(), center.y() - strip_px, rect.width(), 2.0 * strip_px))
            p.drawRect(QRectF(center.x() - strip_px, rect.top(), 2.0 * strip_px, rect.height()))

        # Central inner deadzone polygon (cached).
        if not self._dz_qpoly.isEmpty():
            p.setBrush(QColor(0, 229, 255, 34))
            p.setPen(QPen(QColor(0, 229, 255, 165), 1.5))
            p.drawPolygon(self._dz_qpoly)

        # Cardinal axis snap wedges near the outer rim (Stall & Flip Cancel assist).
        if self._config.cardinal_snap_enabled:
            r_in = max(0.0, min(1.0, self._config.cardinal_snap_threshold)) * half
            r_out = half
            if r_out > r_in + 1.0:
                outer_box = QRectF(center.x() - r_out, center.y() - r_out, 2.0 * r_out, 2.0 * r_out)
                inner_box = QRectF(center.x() - r_in, center.y() - r_in, 2.0 * r_in, 2.0 * r_in)

                def _annular_sector_path(start_deg: float, span_deg: float) -> QPainterPath:
                    wp = QPainterPath()
                    wp.arcMoveTo(outer_box, start_deg)
                    wp.arcTo(outer_box, start_deg, span_deg)
                    wp.arcTo(inner_box, start_deg + span_deg, -span_deg)
                    wp.closeSubpath()
                    return wp

                post_dz_r = compute_post_deadzone_magnitude(self._raw_x, self._raw_y, self._config)
                in_rim = post_dz_r > self._config.cardinal_snap_threshold
                arx = abs(self._raw_x)
                ary = abs(self._raw_y)

                wedges: list[tuple[float, float, bool]] = []
                h_deg = self._config.cardinal_snap_h_deg
                if h_deg > 1e-3:
                    h_hit = in_rim and arx >= ary and arx > 1e-9 and (ary / arx) <= self._config._tan_h
                    wedges.append((-h_deg, 2.0 * h_deg, h_hit and self._raw_x >= 0.0))
                    wedges.append((180.0 - h_deg, 2.0 * h_deg, h_hit and self._raw_x < 0.0))

                v_deg = self._config.cardinal_snap_v_deg
                if v_deg > 1e-3:
                    v_hit = in_rim and ary > arx and ary > 1e-9 and (arx / ary) <= self._config._tan_v
                    wedges.append((90.0 - v_deg, 2.0 * v_deg, v_hit and self._raw_y >= 0.0))
                    wedges.append((270.0 - v_deg, 2.0 * v_deg, v_hit and self._raw_y < 0.0))

                for start_deg, span_deg, active_hit in wedges:
                    if active_hit:
                        p.setBrush(QColor(0, 229, 255, 68))
                        p.setPen(QPen(QColor(0, 229, 255, 225), 1.4))
                    else:
                        p.setBrush(QColor(0, 229, 255, 28))
                        p.setPen(QPen(QColor(0, 229, 255, 130), 1.1))
                    p.drawPath(_annular_sector_path(start_deg, span_deg))

        # Axis labels placed neatly around the plot border without colliding with top legend.
        label_font = QFont("JetBrains Mono", 8)
        label_font.setBold(True)
        p.setFont(label_font)
        p.setPen(QColor("#5C647C"))
        p.drawText(QRectF(center.x() - 18, rect.top() - 22, 36, 13), Qt.AlignmentFlag.AlignCenter, "+Y")
        p.drawText(QRectF(center.x() - 18, rect.bottom() + 10, 36, 13), Qt.AlignmentFlag.AlignCenter, "-Y")
        p.drawText(QRectF(rect.left() - 28, center.y() - 7, 20, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "-X")
        p.drawText(QRectF(rect.right() + 8, center.y() - 7, 20, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "+X")

        # Connector line between raw and processed stick positions.
        raw_pt = self._to_px(self._raw_x, self._raw_y, rect)
        out_pt = self._to_px(self._out_x, self._out_y, rect)
        if math.hypot(self._out_x - self._raw_x, self._out_y - self._raw_y) > 0.005:
            p.setPen(QPen(QColor(232, 236, 245, 95), 1.2, Qt.PenStyle.DashLine))
            p.drawLine(raw_pt, out_pt)

        # Processed output motion trail.
        n_trail = len(self._trail)
        if n_trail > 1:
            p.setPen(Qt.PenStyle.NoPen)
            for idx, (tx, ty) in enumerate(self._trail):
                ratio = (idx + 1) / float(n_trail)
                pt = self._to_px(tx, ty, rect)
                p.setBrush(QColor(255, 46, 76, int(115 * ratio * ratio)))
                rad = 2.0 + 4.5 * ratio
                p.drawEllipse(pt, rad, rad)

        # Raw physical stick position dot (translucent cyan).
        p.setPen(QPen(QColor(0, 229, 255, 210), 1.5))
        p.setBrush(QColor(0, 229, 255, 90))
        p.drawEllipse(raw_pt, 6.0, 6.0)

        # Processed virtual stick output dot (glowing crimson + crisp core).
        halo = QRadialGradient(out_pt, 17.0)
        halo.setColorAt(0.0, QColor(255, 46, 76, 175))
        halo.setColorAt(0.55, QColor(255, 46, 76, 55))
        halo.setColorAt(1.0, QColor(255, 46, 76, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(out_pt, 17.0, 17.0)

        p.setBrush(COLOR_CRIMSON)
        p.setPen(QPen(QColor(255, 209, 216, 180), 1.0))
        p.drawEllipse(out_pt, 6.5, 6.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(out_pt, 2.2, 2.2)

        # Top legend row cleanly separated above +Y label (zero collision at any width).
        leg_font = QFont("JetBrains Mono", 8)
        leg_font.setBold(True)
        p.setFont(leg_font)
        leg_y = max(2.0, rect.top() - 38.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(COLOR_CYAN)
        p.drawEllipse(QPointF(rect.left() + 4, leg_y + 7), 3.5, 3.5)
        p.setPen(QColor("#8C96B0"))
        p.drawText(QRectF(rect.left() + 12, leg_y, 34, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "RAW")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(COLOR_CRIMSON)
        p.drawEllipse(QPointF(rect.left() + 50, leg_y + 7), 3.5, 3.5)
        p.setPen(QColor("#8C96B0"))
        p.drawText(QRectF(rect.left() + 58, leg_y, 34, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "OUT")

        if self._macro_suppressed or self._active_macro_name:
            label = f"MACRO: {self._active_macro_name}" if self._active_macro_name else "MACRO LOCK"
            if len(label) > 22:
                label = label[:21] + "…"
            pill_w = max(92.0, min(172.0, 14.0 + len(label) * 6.4))
            pill_r = QRectF(center.x() - pill_w * 0.5, leg_y, pill_w, 15)
            p.setPen(QPen(QColor("#00E5FF"), 1.0))
            p.setBrush(QColor(0, 229, 255, 42))
            p.drawRoundedRect(pill_r, 4, 4)
            p.setPen(QColor("#7BF2FF"))
            p.drawText(pill_r, Qt.AlignmentFlag.AlignCenter, label)
        elif self._stall_suppressed:
            pill_r = QRectF(center.x() - 44, leg_y, 88, 15)
            p.setPen(QPen(QColor("#FF2E4C"), 1.0))
            p.setBrush(QColor(255, 46, 76, 48))
            p.drawRoundedRect(pill_r, 4, 4)
            p.setPen(QColor("#FF7A8E"))
            p.drawText(pill_r, Qt.AlignmentFlag.AlignCenter, "STALL LOCK")

        hint_text = "PINNED (R-CLICK)" if self._pinned else "DRAG TO TEST"
        p.setPen(QColor("#00E5FF") if self._pinned else QColor("#59627B"))
        p.drawText(
            QRectF(rect.right() - 135, leg_y, 135, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            hint_text,
        )
        p.end()


class ResponseCurveWidget(QWidget):
    """Interactive response curve editor supporting power curves and draggable Hermite nodes."""

    points_changed = pyqtSignal(tuple)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(250)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

        self._config = StickConfig()
        self._lut: tuple[float, ...] = build_curve_lut(self._config, 129)
        self._compare_lut: tuple[float, ...] | None = None
        self._live_in = 0.0
        self._live_out = 0.0
        self._hover_idx: int | None = None
        self._drag_idx: int | None = None

    def set_config(self, cfg: StickConfig) -> None:
        self._config = cfg
        self._lut = build_curve_lut(cfg, 129)
        self.update()

    def set_compare_config(self, cfg: StickConfig | None) -> None:
        self._compare_lut = build_curve_lut(cfg, 129) if cfg is not None else None
        self.update()

    def set_operating_point(self, in_mag: float, out_mag: float) -> None:
        im = max(0.0, min(1.0, in_mag))
        om = max(0.0, min(1.0, out_mag))
        if abs(im - self._live_in) > 0.002 or abs(om - self._live_out) > 0.002:
            self._live_in = im
            self._live_out = om
            self.update()

    def _plot_rect(self) -> QRectF:
        return QRectF(48.0, 16.0, max(120.0, self.width() - 66.0), max(120.0, self.height() - 56.0))

    def _to_px(self, x: float, y: float, rect: QRectF) -> QPointF:
        return QPointF(rect.left() + x * rect.width(), rect.bottom() - y * rect.height())

    def _from_px(self, pos: QPointF, rect: QRectF) -> tuple[float, float]:
        x = (pos.x() - rect.left()) / max(1.0, rect.width())
        y = (rect.bottom() - pos.y()) / max(1.0, rect.height())
        return (max(0.0, min(1.0, x)), max(0.0, min(1.0, y)))

    def _active_nodes(self) -> list[tuple[float, float]]:
        if self._config.curve_mode == "custom":
            return list(self._config.curve_points)
        # In power mode, display nodes on the active curve so dragging starts smoothly from there.
        xs = (0.25, 0.50, 0.75)
        return [(x, eval_curve_lut(self._lut, x)) for x in xs]

    def _hit_test(self, pos: QPointF) -> int | None:
        rect = self._plot_rect()
        for idx, (nx, ny) in enumerate(self._active_nodes()):
            pt = self._to_px(nx, ny, rect)
            if math.hypot(pos.x() - pt.x(), pos.y() - pt.y()) <= 14.0:
                return idx
        return None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._hit_test(event.position())
            if idx is not None:
                self._drag_idx = idx
                self._hover_idx = idx
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_idx is not None:
            rect = self._plot_rect()
            nodes = self._active_nodes()
            x, y = self._from_px(event.position(), rect)
            min_x = 0.04 if self._drag_idx == 0 else nodes[self._drag_idx - 1][0] + 0.04
            max_x = 0.96 if self._drag_idx == len(nodes) - 1 else nodes[self._drag_idx + 1][0] - 0.04
            x = max(min_x, min(max_x, x))
            y = max(0.0, min(1.0, y))
            nodes[self._drag_idx] = (round(x, 4), round(y, 4))
            self.points_changed.emit(tuple(nodes))
            event.accept()
            return

        hit = self._hit_test(event.position())
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.setCursor(
                Qt.CursorShape.OpenHandCursor if hit is not None else Qt.CursorShape.ArrowCursor
            )
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_idx is not None:
            self._drag_idx = None
            self.setCursor(
                Qt.CursorShape.OpenHandCursor
                if self._hover_idx is not None
                else Qt.CursorShape.ArrowCursor
            )
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._hit_test(event.position())
            if idx is not None:
                nodes = self._active_nodes()
                nx = nodes[idx][0]
                nodes[idx] = (round(nx, 4), round(nx, 4))
                self.points_changed.emit(tuple(nodes))
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self._plot_rect()

        # Plot surface.
        p.setPen(QPen(QColor("#232734"), 1.0))
        p.setBrush(COLOR_SURFACE)
        p.drawRoundedRect(rect, 8, 8)

        # Grid lines + numeric ticks.
        tick_font = QFont("JetBrains Mono", 8)
        p.setFont(tick_font)
        for frac in (0.0, 0.25, 0.50, 0.75, 1.0):
            gx = rect.left() + frac * rect.width()
            gy = rect.bottom() - frac * rect.height()
            if 0.0 < frac < 1.0:
                p.setPen(QPen(COLOR_GRID, 1.0))
                p.drawLine(QPointF(gx, rect.top()), QPointF(gx, rect.bottom()))
                p.drawLine(QPointF(rect.left(), gy), QPointF(rect.right(), gy))
            p.setPen(QColor("#6C758E"))
            p.drawText(QRectF(gx - 18, rect.bottom() + 4, 36, 14), Qt.AlignmentFlag.AlignCenter, f"{frac:.2f}")
            p.drawText(QRectF(14, gy - 7, 30, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{frac:.2f}")

        # Axis titles (cleanly separated from tick numbers).
        axis_font = QFont("Inter", 8)
        axis_font.setBold(True)
        p.setFont(axis_font)
        p.setPen(QColor("#7A8299"))
        p.drawText(QRectF(rect.left(), self.height() - 16, rect.width(), 14), Qt.AlignmentFlag.AlignCenter, "INPUT MAGNITUDE")

        p.save()
        p.translate(10.0, rect.center().y())
        p.rotate(-90.0)
        p.drawText(QRectF(-60.0, -7.0, 120.0, 14.0), Qt.AlignmentFlag.AlignCenter, "OUTPUT")
        p.restore()

        # 1:1 linear dashed reference line.
        p.setPen(QPen(QColor(0, 229, 255, 70), 1.3, Qt.PenStyle.DashLine))
        p.drawLine(self._to_px(0.0, 0.0, rect), self._to_px(1.0, 1.0, rect))

        # Optional A/B Compare Slot B dashed cyan ghost curve.
        if self._compare_lut is not None:
            comp_path = QPainterPath()
            c_steps = len(self._compare_lut) - 1
            for i, yv in enumerate(self._compare_lut):
                pt = self._to_px(i / float(c_steps), yv, rect)
                if i == 0:
                    comp_path.moveTo(pt)
                else:
                    comp_path.lineTo(pt)
            p.setPen(QPen(QColor(0, 229, 255, 195), 2.0, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(comp_path)
            p.setFont(QFont("JetBrains Mono", 7, QFont.Weight.Bold))
            p.setPen(QColor("#00E5FF"))
            p.drawText(
                QRectF(rect.left() + 8, rect.top() + 22, 90, 14),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "--- COMP B",
            )

        # Sample curve path (dual X/Y curves when Separate X/Y mode is enabled).
        if self._config.use_separate_xy_curves:
            ex = max(0.25, min(3.0, self._config.curve_exponent_x))
            ey = max(0.25, min(3.0, self._config.curve_exponent_y))
            path_x = QPainterPath()
            path_y = QPainterPath()
            n_s = 128
            for i in range(n_s + 1):
                u = i / float(n_s)
                ptx = self._to_px(u, u ** ex if u > 0.0 else 0.0, rect)
                pty = self._to_px(u, u ** ey if u > 0.0 else 0.0, rect)
                if i == 0:
                    path_x.moveTo(ptx)
                    path_y.moveTo(pty)
                else:
                    path_x.lineTo(ptx)
                    path_y.lineTo(pty)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 229, 255, 58), 5.0))
            p.drawPath(path_x)
            p.setPen(QPen(QColor("#00E5FF"), 2.2))
            p.drawPath(path_x)

            p.setPen(QPen(QColor(255, 46, 76, 58), 5.0))
            p.drawPath(path_y)
            p.setPen(QPen(COLOR_CRIMSON, 2.2))
            p.drawPath(path_y)

            p.setFont(QFont("JetBrains Mono", 8, QFont.Weight.Bold))
            p.setPen(QColor("#00E5FF"))
            p.drawText(QRectF(rect.left() + 8, rect.top() + 6, 110, 16), Qt.AlignmentFlag.AlignLeft, f"● X ({ex:.2f})")
            p.setPen(COLOR_CRIMSON)
            p.drawText(QRectF(rect.left() + 114, rect.top() + 6, 110, 16), Qt.AlignmentFlag.AlignLeft, f"● Y ({ey:.2f})")
        else:
            curve_path = QPainterPath()
            fill_path = QPainterPath()
            steps = len(self._lut) - 1
            fill_path.moveTo(self._to_px(0.0, 0.0, rect))
            for i, yv in enumerate(self._lut):
                pt = self._to_px(i / float(steps), yv, rect)
                if i == 0:
                    curve_path.moveTo(pt)
                else:
                    curve_path.lineTo(pt)
                fill_path.lineTo(pt)
            fill_path.lineTo(self._to_px(1.0, 0.0, rect))
            fill_path.closeSubpath()

            # Subtle shaded fill under curve.
            fill_grad = QLinearGradient(QPointF(rect.left(), rect.top()), QPointF(rect.left(), rect.bottom()))
            fill_grad.setColorAt(0.0, QColor(255, 46, 76, 48))
            fill_grad.setColorAt(1.0, QColor(255, 46, 76, 2))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill_grad)
            p.drawPath(fill_path)

            # Glowing curve stroke.
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 46, 76, 58), 5.5))
            p.drawPath(curve_path)
            p.setPen(QPen(COLOR_CRIMSON, 2.2))
            p.drawPath(curve_path)

        # Live operating point crosshair & dot.
        if self._live_in > 0.002 or self._live_out > 0.002:
            op = self._to_px(self._live_in, self._live_out, rect)
            p.setPen(QPen(QColor(0, 229, 255, 95), 1.0, Qt.PenStyle.DotLine))
            p.drawLine(QPointF(op.x(), rect.bottom()), op)
            p.drawLine(QPointF(rect.left(), op.y()), op)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 229, 255, 80))
            p.drawEllipse(op, 8.5, 8.5)
            p.setBrush(COLOR_CYAN)
            p.drawEllipse(op, 4.0, 4.0)

        # Draggable control nodes (hidden in Separate X/Y mode where X and Y have independent exponents).
        is_custom = self._config.curve_mode == "custom"
        if not self._config.use_separate_xy_curves:
            nodes = self._active_nodes()
            active_idx = self._drag_idx if self._drag_idx is not None else self._hover_idx
            for idx, (nx, ny) in enumerate(nodes):
                pt = self._to_px(nx, ny, rect)
                highlighted = idx == active_idx
                if highlighted:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(0, 229, 255, 75) if not is_custom else QColor(255, 46, 76, 85))
                    p.drawEllipse(pt, 12.0, 12.0)

                rad = 6.5 if highlighted else (5.5 if is_custom else 4.5)
                p.setPen(QPen(COLOR_CYAN if highlighted else (COLOR_CRIMSON if is_custom else QColor("#6E7791")), 2.0))
                p.setBrush(QColor("#0F1117") if not highlighted else QColor("#FFFFFF"))
                p.drawEllipse(pt, rad, rad)

            # Coordinate readout pill when hovering/dragging a node.
            if active_idx is not None and 0 <= active_idx < len(nodes):
                nx, ny = nodes[active_idx]
                pt = self._to_px(nx, ny, rect)
                pill = QRectF(pt.x() + 10, pt.y() - 26, 98, 20)
                if pill.right() > rect.right() - 2:
                    pill.moveLeft(pt.x() - 108)
                if pill.top() < rect.top() + 2:
                    pill.moveTop(pt.y() + 10)
                p.setPen(QPen(QColor("#2F374D"), 1.0))
                p.setBrush(QColor(15, 17, 23, 235))
                p.drawRoundedRect(pill, 5, 5)
                p.setFont(QFont("JetBrains Mono", 8, QFont.Weight.Bold))
                p.setPen(COLOR_CYAN)
                p.drawText(pill, Qt.AlignmentFlag.AlignCenter, f"({nx:.2f}, {ny:.2f})")

            # Mode badge inside top-left of graph.
            mode_text = "CUSTOM BEZIER" if is_custom else f"POWER  γ = {self._config.curve_exponent:.2f}"
            p.setFont(QFont("JetBrains Mono", 8, QFont.Weight.Bold))
            p.setPen(QColor("#7A8299"))
            p.drawText(QRectF(rect.left() + 8, rect.top() + 6, 150, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, mode_text)
        p.end()


def reset_curve_points() -> tuple[tuple[float, float], ...]:
    return DEFAULT_CURVE_POINTS


class MacroTimelineWidget(QWidget):
    """Compact horizontal Gantt-style timing preview for macro step sequences."""

    _LANE_COLORS = (
        QColor("#FF2E4C"),
        QColor("#00E5FF"),
        QColor("#36E080"),
        QColor("#FFB647"),
        QColor("#C4A6FF"),
        QColor("#FF7A59"),
    )

    delayAdjusted = pyqtSignal(int, int)  # (step_index, new_ms)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(112)
        self.setMaximumHeight(136)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip("Scroll wheel to zoom timeline · Drag any delay region horizontally to resize ms")
        self._lanes: list[tuple[str, list[tuple[float, float]]]] = []
        self._delay_spans: list[tuple[int, float, float]] = []  # (step_idx, start_ms, dur_ms)
        self._total_ms: float = 0.0
        self._zoom: float = 1.0
        self._drag_step_idx: int = -1
        self._drag_start_x: float = 0.0
        self._drag_orig_ms: float = 0.0

    def set_steps(
        self,
        steps: list[dict],
        delay_vars: dict[str, float] | None = None,
        speed_scale: float = 1.0,
    ) -> None:
        dvars = delay_vars or {}
        try:
            scale = max(0.50, min(2.00, float(speed_scale)))
        except (TypeError, ValueError):
            scale = 1.0
        inv_scale = 1.0 / scale
        t = 0.0
        open_press: dict[str, float] = {}
        intervals: dict[str, list[tuple[float, float]]] = {}
        order: list[str] = []

        self._delay_spans = []
        for s_idx, s in enumerate(steps or []):
            st = s.get("type")
            if st == "press":
                k = str(s.get("key", "")).strip()
                if k:
                    if k not in intervals:
                        intervals[k] = []
                        order.append(k)
                    if k not in open_press:
                        open_press[k] = t
            elif st == "release":
                k = str(s.get("key", "")).strip()
                if k and k in open_press:
                    start = open_press.pop(k)
                    intervals[k].append((start, max(start + 1.0, t)))
            elif st == "delay":
                dur = max(0.0, float(s.get("ms", 0) or 0)) * inv_scale
                self._delay_spans.append((s_idx, t, dur))
                t += dur
            elif st == "delay_var":
                vn = str(s.get("var", ""))
                t += max(0.0, float(dvars.get(vn, s.get("default_ms", 0) or 0))) * inv_scale

        for k, start in open_press.items():
            intervals[k].append((start, max(start + 1.0, t)))

        self._lanes = [(k, intervals[k]) for k in order[:6]]
        self._total_ms = max(1.0, t)
        self.update()

    def wheelEvent(self, event) -> None:
        dy = event.angleDelta().y()
        if dy != 0:
            self._zoom = max(1.0, min(6.0, self._zoom * (1.2 if dy > 0 else 1.0 / 1.2)))
            self.update()
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._delay_spans and self._total_ms > 0:
            label_w = 96.0
            plot_w = max(40.0, float(self.width()) - label_w - 12.0)
            vis_ms = self._total_ms / self._zoom
            mx = float(event.position().x())
            if mx >= label_w:
                click_ms = ((mx - label_w) / plot_w) * vis_ms
                for s_idx, s_t, dur in self._delay_spans:
                    if s_t <= click_ms <= s_t + max(4.0, dur):
                        self._drag_step_idx = s_idx
                        self._drag_start_x = mx
                        self._drag_orig_ms = dur
                        self.setCursor(Qt.CursorShape.SizeHorCursor)
                        event.accept()
                        return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_step_idx >= 0:
            plot_w = max(40.0, float(self.width()) - 108.0)
            vis_ms = self._total_ms / self._zoom
            dx = float(event.position().x()) - self._drag_start_x
            new_ms = max(1, int(round(self._drag_orig_ms + (dx / plot_w) * vis_ms)))
            self.delayAdjusted.emit(self._drag_step_idx, new_ms)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_step_idx >= 0:
            self._drag_step_idx = -1
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        p.setPen(QPen(QColor("#232734"), 1.0))
        p.setBrush(COLOR_SURFACE)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 8, 8)

        if not self._lanes:
            p.setFont(QFont("JetBrains Mono", 8))
            p.setPen(COLOR_MUTED)
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Timeline preview (add steps to visualize)")
            p.end()
            return

        label_w = 124.0
        pad_r = 16.0
        pad_t = 10.0
        pad_b = 20.0
        plot_w = max(40.0, w - label_w - pad_r)
        plot_h = max(20.0, h - pad_t - pad_b)
        row_h = plot_h / float(len(self._lanes))

        vis_ms = max(1.0, self._total_ms / self._zoom)
        # Subtle vertical grid ticks (0%, 25%, 50%, 75%, 100% of visible zoom window)
        p.setFont(QFont("JetBrains Mono", 7))
        for frac in (0.0, 0.25, 0.50, 0.75, 1.0):
            gx = label_w + frac * plot_w
            p.setPen(QPen(QColor("#1D2230"), 1.0))
            p.drawLine(QPointF(gx, pad_t), QPointF(gx, h - pad_b))
            p.setPen(QColor("#69728C"))
            ms_lbl = f"{vis_ms * frac:.0f}ms"
            p.drawText(QRectF(gx - 22, h - pad_b + 2, 44, 13), Qt.AlignmentFlag.AlignCenter, ms_lbl)

        # Draw each key lane
        p.setFont(QFont("JetBrains Mono", 7, QFont.Weight.Bold))
        for idx, (kname, spans) in enumerate(self._lanes):
            y0 = pad_t + idx * row_h
            col = self._LANE_COLORS[idx % len(self._LANE_COLORS)]
            p.setPen(QColor("#B6BFD6"))
            short = kname if len(kname) <= 16 else kname[:15] + "…"
            p.drawText(QRectF(8, y0, label_w - 14, row_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, short)
            bar_h = max(4.0, min(11.0, row_h - 4.0))
            by = y0 + (row_h - bar_h) * 0.5
            for s_ms, e_ms in spans:
                if s_ms > vis_ms:
                    continue
                x1 = label_w + (s_ms / vis_ms) * plot_w
                x2 = label_w + (min(e_ms, vis_ms) / vis_ms) * plot_w
                bw = max(3.0, x2 - x1)
                fill = QColor(col)
                fill.setAlpha(185)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(fill)
                p.drawRoundedRect(QRectF(x1, by, bw, bar_h), 3.0, 3.0)
        if self._zoom > 1.05:
            p.setPen(QColor("#00E5FF"))
            p.drawText(QRectF(6, h - pad_b + 2, 80, 13), Qt.AlignmentFlag.AlignLeft, f"ZOOM {self._zoom:.1f}×")
        p.end()


class ToastBanner(QFrame):
    """Subtle non-blocking in-app notification banner."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ToastBanner")
        self.setVisible(False)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)
        self._lbl = QLabel("", self)
        self._lbl.setObjectName("ControlLabel")
        self._lbl.setWordWrap(True)
        lay.addWidget(self._lbl, 1)

    def show_message(self, text: str, level: str = "info") -> None:
        self._lbl.setText(text)
        self.setProperty("level", level)
        self.style().unpolish(self)
        self.style().polish(self)
        self.setVisible(True)


class TriggerBarWidget(QWidget):
    """Painted horizontal trigger meter showing raw vs output, deadzones, and hair-trigger threshold."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._label = "RT"
        self._raw = 0
        self._out = 0
        self._in_dz = 0.0
        self._out_dz = 0.0
        self._hair_enabled = False
        self._hair_thresh = 0.15

    def set_state(
        self,
        label: str,
        raw_val: int,
        out_val: int,
        inner_dz: float,
        outer_dz: float,
        hair_enabled: bool,
        hair_threshold: float,
    ) -> None:
        raw_c = max(0, min(255, int(raw_val)))
        out_c = max(0, min(255, int(out_val)))
        state = (
            label,
            raw_c,
            out_c,
            round(float(inner_dz), 3),
            round(float(outer_dz), 3),
            bool(hair_enabled),
            round(float(hair_threshold), 3),
        )
        prev = (
            self._label,
            self._raw,
            self._out,
            round(self._in_dz, 3),
            round(self._out_dz, 3),
            self._hair_enabled,
            round(self._hair_thresh, 3),
        )
        if state == prev:
            return
        self._label = label
        self._raw = raw_c
        self._out = out_c
        self._in_dz = float(inner_dz)
        self._out_dz = float(outer_dz)
        self._hair_enabled = bool(hair_enabled)
        self._hair_thresh = float(hair_threshold)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        # Top caption row
        f = QFont("JetBrains Mono", 8, QFont.Weight.Bold)
        p.setFont(f)
        raw_pct = int(round(self._raw * 100.0 / 255.0))
        out_pct = int(round(self._out * 100.0 / 255.0))
        p.setPen(QColor("#8C96B0"))
        p.drawText(QRectF(2, 0, 140, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{self._label} LIVE RESPONSE")
        p.setPen(QColor("#00E5FF") if self._raw > 0 else QColor("#69728C"))
        p.drawText(
            QRectF(w - 170, 0, 76, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"RAW {raw_pct:3d}%",
        )
        p.setPen(QColor("#FF4D67") if self._out > 0 else QColor("#69728C"))
        p.drawText(
            QRectF(w - 88, 0, 86, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"→ OUT {out_pct:3d}%",
        )

        # Meter track
        bar_y = 18.0
        bar_h = 14.0
        track = QRectF(1.0, bar_y, max(20.0, w - 2.0), bar_h)
        p.setPen(QPen(QColor("#232734"), 1.0))
        p.setBrush(QColor("#0C0E14"))
        p.drawRoundedRect(track, 5.0, 5.0)

        inner_w = track.width() - 2.0
        x0 = track.left() + 1.0
        y0 = track.top() + 1.0
        ih = bar_h - 2.0

        # Deadzone shaded bands
        if self._in_dz > 0.001:
            dz_w = inner_w * max(0.0, min(0.49, self._in_dz))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 16))
            p.drawRoundedRect(QRectF(x0, y0, dz_w, ih), 3.0, 3.0)
        if self._out_dz > 0.001:
            odz_w = inner_w * max(0.0, min(0.49, self._out_dz))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 16))
            p.drawRoundedRect(QRectF(x0 + inner_w - odz_w, y0, odz_w, ih), 3.0, 3.0)

        # Raw fill (top half, translucent cyan)
        if self._raw > 0:
            rw = max(3.0, inner_w * (self._raw / 255.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 229, 255, 140))
            p.drawRoundedRect(QRectF(x0, y0 + 1.0, rw, ih * 0.42), 2.0, 2.0)

        # Processed output fill (bottom half, crimson)
        if self._out > 0:
            ow = max(3.0, inner_w * (self._out / 255.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(COLOR_CRIMSON)
            p.drawRoundedRect(QRectF(x0, y0 + ih * 0.50, ow, ih * 0.44), 2.0, 2.0)

        # Hair-trigger threshold tick (bright amber)
        if self._hair_enabled:
            hx = x0 + inner_w * max(0.01, min(0.99, self._hair_thresh))
            p.setPen(QPen(QColor("#FFB647"), 1.8))
            p.drawLine(QPointF(hx, bar_y - 1.5), QPointF(hx, bar_y + bar_h + 1.5))

        p.end()


class TriggerButtonMonitorWidget(QFrame):
    """Compact live strip under the Stick Visualizer showing LT/RT bars + pressed button pills."""

    _BUTTON_SPECS: tuple[tuple[str, int], ...] = (
        ("A", 304),
        ("B", 305),
        ("X", 307),
        ("Y", 308),
        ("LB", 310),
        ("RB", 311),
        ("L3", 317),
        ("R3", 318),
        ("DPAD", -1),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("InputMonitorStrip")
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._raw_lt = 0
        self._out_lt = 0
        self._raw_rt = 0
        self._out_rt = 0
        self._lt_hair = (False, 0.15)
        self._rt_hair = (False, 0.15)
        self._active_buttons: frozenset[int] = frozenset()
        self._hat_active = False

    def set_state(
        self,
        raw_lt: int,
        out_lt: int,
        raw_rt: int,
        out_rt: int,
        active_buttons: tuple[int, ...],
        hat_x: int = 0,
        hat_y: int = 0,
        lt_hair: tuple[bool, float] = (False, 0.15),
        rt_hair: tuple[bool, float] = (False, 0.15),
    ) -> None:
        bset = frozenset(active_buttons)
        hat_on = bool(hat_x or hat_y or (bset & {544, 545, 546, 547}))
        if (
            raw_lt == self._raw_lt
            and out_lt == self._out_lt
            and raw_rt == self._raw_rt
            and out_rt == self._out_rt
            and bset == self._active_buttons
            and hat_on == self._hat_active
            and lt_hair == self._lt_hair
            and rt_hair == self._rt_hair
        ):
            return
        self._raw_lt = max(0, min(255, int(raw_lt)))
        self._out_lt = max(0, min(255, int(out_lt)))
        self._raw_rt = max(0, min(255, int(raw_rt)))
        self._out_rt = max(0, min(255, int(out_rt)))
        self._active_buttons = bset
        self._hat_active = hat_on
        self._lt_hair = lt_hair
        self._rt_hair = rt_hair
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        # Background frame
        p.setPen(QPen(QColor("#232734"), 1.0))
        p.setBrush(QColor("#13151C"))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 10.0, 10.0)

        # Left side: compact LT and RT dual bars
        trig_w = min(136.0, max(96.0, w * 0.27))
        pad_x = 10.0
        font_mono = QFont("JetBrains Mono", 7, QFont.Weight.Bold)
        p.setFont(font_mono)

        for idx, (lbl, raw_v, out_v, hair_cfg) in enumerate(
            (
                ("LT", self._raw_lt, self._out_lt, self._lt_hair),
                ("RT", self._raw_rt, self._out_rt, self._rt_hair),
            )
        ):
            ry = 7.0 + idx * 15.0
            p.setPen(QColor("#E8ECF5") if out_v > 0 else QColor("#69728C"))
            p.drawText(QRectF(pad_x, ry, 20.0, 11.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, lbl)

            bx = pad_x + 22.0
            bw = max(36.0, trig_w - 26.0)
            bh = 9.0
            by = ry + 1.0
            p.setPen(QPen(QColor("#202533"), 1.0))
            p.setBrush(QColor("#0B0D13"))
            p.drawRoundedRect(QRectF(bx, by, bw, bh), 3.0, 3.0)

            if raw_v > 0:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(0, 229, 255, 130))
                p.drawRoundedRect(QRectF(bx + 1.0, by + 1.0, max(2.0, (bw - 2.0) * (raw_v / 255.0)), 3.0), 1.5, 1.5)
            if out_v > 0:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(COLOR_CRIMSON)
                p.drawRoundedRect(QRectF(bx + 1.0, by + 4.5, max(2.0, (bw - 2.0) * (out_v / 255.0)), 3.5), 1.5, 1.5)
            if hair_cfg[0]:
                hx = bx + 1.0 + (bw - 2.0) * max(0.02, min(0.98, hair_cfg[1]))
                p.setPen(QPen(QColor("#FFB647"), 1.4))
                p.drawLine(QPointF(hx, by - 1.0), QPointF(hx, by + bh + 1.0))

        # Subtle vertical divider
        div_x = pad_x + trig_w + 6.0
        p.setPen(QPen(QColor("#222634"), 1.0))
        p.drawLine(QPointF(div_x, 8.0), QPointF(div_x, h - 8.0))

        # Right side: button pills
        pill_area_x = div_x + 8.0
        pill_area_w = max(80.0, w - pill_area_x - 10.0)
        n_pills = len(self._BUTTON_SPECS)
        gap = 4.0
        # Weight DPAD slightly wider
        weights = [1.45 if name == "DPAD" else 1.0 for name, _ in self._BUTTON_SPECS]
        total_w_units = sum(weights)
        unit_w = (pill_area_w - gap * (n_pills - 1)) / total_w_units

        cx = pill_area_x
        pill_h = 22.0
        pill_y = (h - pill_h) * 0.5
        for (name, code), wt in zip(self._BUTTON_SPECS, weights):
            pw = unit_w * wt
            pressed = self._hat_active if code == -1 else (code in self._active_buttons)
            r = QRectF(cx, pill_y, pw, pill_h)
            if pressed:
                p.setPen(QPen(QColor("#FF4D67"), 1.2))
                p.setBrush(QColor(255, 46, 76, 56))
                p.drawRoundedRect(r, 5.0, 5.0)
                p.setPen(QColor("#FFFFFF"))
            else:
                p.setPen(QPen(QColor("#222634"), 1.0))
                p.setBrush(QColor("#0E1016"))
                p.drawRoundedRect(r, 5.0, 5.0)
                p.setPen(QColor("#5E6780"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, name)
            cx += pw + gap

        p.end()


class TelemetrySparklineWidget(QWidget):
    """Compact 5-second rolling dual-trace sparkline for Polling Hz (green) and Latency µs (cyan)."""

    def __init__(self, max_samples: int = 120, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(46)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._hz: deque[float] = deque(maxlen=max_samples)
        self._lat: deque[float] = deque(maxlen=max_samples)

    def push_sample(self, polling_hz: float, latency_us: float) -> None:
        self._hz.append(max(0.0, float(polling_hz)))
        self._lat.append(max(0.0, float(latency_us)))
        if self.isVisible():
            self.update()

    def clear(self) -> None:
        self._hz.clear()
        self._lat.clear()
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        p.setPen(QPen(QColor("#202533"), 1.0))
        p.setBrush(QColor("#0C0E14"))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 8.0, 8.0)

        p.setFont(QFont("JetBrains Mono", 7, QFont.Weight.Bold))
        if len(self._hz) < 2:
            p.setPen(QColor("#5E6780"))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Move stick to record polling & latency graph...")
            p.end()
            return

        pad_x, pad_t, pad_b = 8.0, 14.0, 5.0
        pw = max(20.0, w - 2.0 * pad_x)
        ph = max(10.0, h - pad_t - pad_b)
        n = len(self._hz)
        max_hz = max(125.0, max(self._hz) * 1.15)
        max_lat = max(25.0, max(self._lat) * 1.25)

        hz_path = QPainterPath()
        lat_path = QPainterPath()
        for idx, (hv, lv) in enumerate(zip(self._hz, self._lat)):
            x = pad_x + (idx / float(max(1, n - 1))) * pw
            yh = pad_t + ph * (1.0 - min(1.0, hv / max_hz))
            yl = pad_t + ph * (1.0 - min(1.0, lv / max_lat))
            if idx == 0:
                hz_path.moveTo(x, yh)
                lat_path.moveTo(x, yl)
            else:
                hz_path.lineTo(x, yh)
                lat_path.lineTo(x, yl)

        p.setPen(QPen(QColor("#36E080"), 1.5))
        p.drawPath(hz_path)
        p.setPen(QPen(QColor("#00E5FF"), 1.2))
        p.drawPath(lat_path)

        p.setPen(QColor("#36E080"))
        p.drawText(QRectF(8, 2, 110, 12), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"HZ (peak {max(self._hz):.0f})")
        p.setPen(QColor("#00E5FF"))
        p.drawText(QRectF(w - 120, 2, 112, 12), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"LAT (peak {max(self._lat):.0f}µs)")
        p.end()


class CollapsibleSection(QFrame):
    """Sleek collapsible accordion section card for keeping dense settings clean."""

    def __init__(self, title: str, expanded: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self._expanded = bool(expanded)
        self.setObjectName("Card")

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        self._header_btn = QPushButton(self)
        self._header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header_btn.setFlat(True)
        self._header_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; background: transparent; "
            "color: #8E97B0; font-size: 10px; font-weight: 700; letter-spacing: 1px; padding: 2px 0px; }"
            "QPushButton:hover { color: #E8ECF5; }"
        )
        self._header_btn.clicked.connect(self.toggle)
        root.addWidget(self._header_btn)

        self._body = QWidget(self)
        self._body.setStyleSheet("background: transparent;")
        self.content_layout = QVBoxLayout(self._body)
        self.content_layout.setContentsMargins(0, 2, 0, 2)
        self.content_layout.setSpacing(8)
        root.addWidget(self._body)

        self.set_expanded(self._expanded)

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self._body.setVisible(self._expanded)
        arrow = "▾" if self._expanded else "▸"
        self._header_btn.setText(f"{arrow}  {self._title.replace('&', '&&')}")

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)
