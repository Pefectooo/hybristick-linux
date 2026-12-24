"""Custom antialiased PyQt6 widgets for HybriStick Linux."""

from __future__ import annotations

from collections import deque
import math
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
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


class ToggleSwitch(QAbstractButton):
    """Modern pill-shaped toggle switch replacing default checkboxes."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(44, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        return QSize(44, 24)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        radius = rect.height() * 0.5
        checked = self.isChecked()
        enabled = self.isEnabled()

        if checked and enabled:
            p.setPen(QPen(QColor(255, 46, 76, 110), 2.5))
            p.setBrush(QColor("#FF2E4C"))
        elif checked and not enabled:
            p.setPen(QPen(QColor("#434A5F"), 1.0))
            p.setBrush(QColor("#6E2D38"))
        elif enabled:
            p.setPen(QPen(QColor("#31384B"), 1.0))
            p.setBrush(QColor("#202431"))
        else:
            p.setPen(QPen(QColor("#222633"), 1.0))
            p.setBrush(QColor("#171A22"))

        p.drawRoundedRect(rect, radius, radius)

        knob_d = rect.height() - 6.0
        kx = rect.right() - knob_d - 3.0 if checked else rect.left() + 3.0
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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._min = float(min_val)
        self._max = float(max_val)
        self._step = float(step)
        self._scale = max(1, int(round(1.0 / self._step)))
        self._value = self._min

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 2)
        root.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("ControlLabel")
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

        self.slider = QSlider(Qt.Orientation.Horizontal, self)
        self.slider.setMinimum(int(round(self._min * self._scale)))
        self.slider.setMaximum(int(round(self._max * self._scale)))
        self.slider.setSingleStep(1)
        self.slider.setPageStep(max(1, self._scale // 10))
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        controls.addWidget(self.slider, 1)

        self.spinbox = QDoubleSpinBox(self)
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

    def set_value(self, text: str, color: str | None = None) -> None:
        self._value.setText(text)
        if color:
            self._value.setStyleSheet(f"color: {color};")
        else:
            self._value.setStyleSheet("")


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
        self._trail: deque[tuple[float, float]] = deque(maxlen=22)

        self._dragging = False
        self._pinned = False
        self._sim_x = 0.0
        self._sim_y = 0.0
        self._rebuild_geometry()

    def set_config(self, cfg: StickConfig) -> None:
        self._config = cfg
        self._rebuild_geometry()
        self.update()

    def _rebuild_geometry(self) -> None:
        self._inner_poly = compute_inner_deadzone_center_polygon(self._config, 24)
        self._outer_poly = compute_outer_boundary_polygon(self._config, 180)
        self._axial_hw = get_axial_strip_halfwidth(self._config)
        self._boost_r = compute_boost_zone_inner_radius(self._config)

    def set_state(self, raw_x: float, raw_y: float, out_x: float, out_y: float) -> None:
        self._raw_x = raw_x
        self._raw_y = raw_y
        self._out_x = out_x
        self._out_y = out_y

        # Update trail smoothly so it fades when returning to rest.
        if (
            not self._trail
            or math.hypot(out_x - self._trail[-1][0], out_y - self._trail[-1][1]) > 0.0025
        ):
            self._trail.append((out_x, out_y))
        elif len(self._trail) > 1:
            self._trail.popleft()
        self.update()

    def clear_trail(self) -> None:
        self._trail.clear()
        self.update()

    def is_simulating(self) -> bool:
        return self._dragging or self._pinned

    def simulated_raw(self) -> tuple[float, float]:
        return (self._sim_x, self._sim_y)

    def _plot_rect(self) -> QRectF:
        top_pad = 38.0
        bot_pad = 26.0
        side_pad = 28.0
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

        # Axes crosshairs & faint cyan 45° diagonal guides.
        p.setPen(QPen(QColor("#252C3D"), 1.0))
        p.drawLine(QPointF(rect.left(), center.y()), QPointF(rect.right(), center.y()))
        p.drawLine(QPointF(center.x(), rect.top()), QPointF(center.x(), rect.bottom()))

        diag_pen = QPen(QColor(0, 229, 255, 42), 1.0, Qt.PenStyle.DashLine)
        p.setPen(diag_pen)
        p.drawLine(rect.topLeft(), rect.bottomRight())
        p.drawLine(rect.topRight(), rect.bottomLeft())

        # Construct outer hybrid boundary path once for both boost shading and glow outline.
        outer_path = QPainterPath()
        if self._outer_poly:
            poly = QPolygonF([self._to_px(x, y, rect) for x, y in self._outer_poly])
            outer_path.addPolygon(poly)
            outer_path.closeSubpath()

        # Diagonal boost zone fill (between inner boost radius circle and outer polygon).
        if self._boost_r is not None and not outer_path.isEmpty() and self._boost_r < 0.999:
            boost_path = QPainterPath()
            boost_path.setFillRule(Qt.FillRule.OddEvenFill)
            boost_path.addPath(outer_path)
            if self._boost_r > 0.01:
                br = half * self._boost_r
                boost_path.addEllipse(center, br, br)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 46, 76, 20))
            p.drawPath(boost_path)

            # Inner boost start dashed ring.
            if self._boost_r > 0.02:
                br = half * self._boost_r
                p.setPen(QPen(QColor(255, 46, 76, 65), 1.0, Qt.PenStyle.DotLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(center, br, br)

        # Glowing outer hybrid boundary curve.
        if not outer_path.isEmpty():
            p.setBrush(QColor(255, 46, 76, 10))
            p.setPen(QPen(QColor(255, 46, 76, 48), 5.0))
            p.drawPath(outer_path)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor("#FF2E4C"), 2.0))
            p.drawPath(outer_path)

        # Axial cross snap strips (for Cross or Hybrid inner deadzone).
        if self._axial_hw > 1e-4:
            strip_px = self._axial_hw * half
            p.setPen(QPen(QColor(0, 229, 255, 45), 1.0))
            p.setBrush(QColor(0, 229, 255, 22))
            p.drawRect(QRectF(rect.left(), center.y() - strip_px, rect.width(), 2.0 * strip_px))
            p.drawRect(QRectF(center.x() - strip_px, rect.top(), 2.0 * strip_px, rect.height()))

        # Central inner deadzone polygon.
        if self._inner_poly:
            dz_poly = QPolygonF([self._to_px(x, y, rect) for x, y in self._inner_poly])
            p.setBrush(QColor(0, 229, 255, 34))
            p.setPen(QPen(QColor(0, 229, 255, 165), 1.5))
            p.drawPolygon(dz_poly)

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

                raw_r = math.hypot(self._raw_x, self._raw_y)
                in_rim = raw_r > self._config.cardinal_snap_threshold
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
                        p.setBrush(QColor(0, 229, 255, 62))
                        p.setPen(QPen(QColor(0, 229, 255, 215), 1.4))
                    else:
                        p.setBrush(QColor(0, 229, 255, 28))
                        p.setPen(QPen(QColor(0, 229, 255, 130), 1.1))
                    p.drawPath(_annular_sector_path(start_deg, span_deg))

        # Axis & legend labels.
        label_font = QFont("JetBrains Mono", 8)
        label_font.setBold(True)
        p.setFont(label_font)
        p.setPen(QColor("#5C647C"))
        leg_y = max(4.0, rect.top() - 28.0)
        p.drawText(QRectF(center.x() - 18, leg_y, 36, 14), Qt.AlignmentFlag.AlignCenter, "+Y")
        p.drawText(QRectF(center.x() - 18, rect.bottom() + 10, 36, 14), Qt.AlignmentFlag.AlignCenter, "-Y")
        p.drawText(QRectF(rect.left() - 26, center.y() - 7, 20, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "-X")
        p.drawText(QRectF(rect.right() + 6, center.y() - 7, 20, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "+X")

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

        # Legend & interactive hint placed cleanly above the plot frame (never overlapped by corner dots).
        leg_font = QFont("JetBrains Mono", 8)
        leg_font.setBold(True)
        p.setFont(leg_font)
        leg_y = max(4.0, rect.top() - 28.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(COLOR_CYAN)
        p.drawEllipse(QPointF(rect.left() + 4, leg_y + 7), 3.5, 3.5)
        p.setPen(QColor("#8C96B0"))
        p.drawText(QRectF(rect.left() + 12, leg_y, 44, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "RAW")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(COLOR_CRIMSON)
        p.drawEllipse(QPointF(rect.left() + 52, leg_y + 7), 3.5, 3.5)
        p.setPen(QColor("#8C96B0"))
        p.drawText(QRectF(rect.left() + 60, leg_y, 44, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "OUT")

        hint_text = "PINNED (R-CLICK CLEAR)" if self._pinned else "DRAG TO TEST"
        p.setPen(QColor("#00E5FF") if self._pinned else QColor("#59627B"))
        p.drawText(
            QRectF(rect.right() - 160, leg_y, 160, 14),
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
        self._live_in = 0.0
        self._live_out = 0.0
        self._hover_idx: int | None = None
        self._drag_idx: int | None = None

    def set_config(self, cfg: StickConfig) -> None:
        self._config = cfg
        self._lut = build_curve_lut(cfg, 129)
        self.update()

    def set_operating_point(self, in_mag: float, out_mag: float) -> None:
        im = max(0.0, min(1.0, in_mag))
        om = max(0.0, min(1.0, out_mag))
        if abs(im - self._live_in) > 0.002 or abs(om - self._live_out) > 0.002:
            self._live_in = im
            self._live_out = om
            self.update()

    def _plot_rect(self) -> QRectF:
        return QRectF(42.0, 16.0, max(120.0, self.width() - 60.0), max(120.0, self.height() - 48.0))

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
            p.drawText(QRectF(2, gy - 7, 34, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{frac:.2f}")

        # Axis titles.
        axis_font = QFont("Inter", 8)
        axis_font.setBold(True)
        p.setFont(axis_font)
        p.setPen(QColor("#7A8299"))
        p.drawText(QRectF(rect.left(), self.height() - 16, rect.width(), 14), Qt.AlignmentFlag.AlignCenter, "INPUT MAGNITUDE")

        # 1:1 linear dashed reference line.
        p.setPen(QPen(QColor(0, 229, 255, 70), 1.3, Qt.PenStyle.DashLine))
        p.drawLine(self._to_px(0.0, 0.0, rect), self._to_px(1.0, 1.0, rect))

        # Sample curve path.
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

        # Draggable control nodes.
        nodes = self._active_nodes()
        is_custom = self._config.curve_mode == "custom"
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
