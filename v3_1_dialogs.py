"""v3.1.0 interactive dialogs for HybriStick Linux:
- J1: SpeedflipAnalyzerDialog (live diagonal angle 25-32 deg + jump gap ms + cancel speed ms coach)
- J4: CadenceTrainerDialog (wavedash / jump / powerslide ms cadence rhythm trainer)
- J5: SessionHistoryDialog (historical polling Hz, circularity error & session log viewer)
- L1: PresetBrowserDialog (searchable curated pro preset gallery with live curve/shape summary)
- L5: LaunchOptionsHelperDialog (Steam / Heroic / Lutris launch env + hybristick-ctl generator)
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from profiles import Profile
from v3_1_services import build_pro_preset_catalog, inspect_usb_polling_status


# ---------------------------------------------------------------------------
# J1: Live Speedflip Analyzer & Timing Coach
# ---------------------------------------------------------------------------

class SpeedflipAnalyzerDialog(QDialog):
    """Grades live Speedflip attempts: diagonal angle (25°-32°), jump gap (ms), and cancel speed (ms)."""

    def __init__(
        self,
        get_state: Callable[[], tuple[float, float, tuple[int, ...]]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_state = get_state
        self._prev_jump = False
        self._jump1_t: float | None = None
        self._jump2_t: float | None = None
        self._dodge_angle: float = 0.0
        self._jump_gap_ms: float = 0.0

        self.setWindowTitle("HybriStick — Live Speedflip Analyzer & Timing Coach")
        self.resize(520, 380)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("LIVE SPEEDFLIP ANALYZER (TARGET: 25°–32° · GAP 40–90ms · CANCEL ≤ 70ms)", self)
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        self.live_lbl = QLabel("Perform a Speedflip (Jump → 30° Diagonal Dodge → Instant -Y Cancel)...", self)
        self.live_lbl.setObjectName("MonoValue")
        self.live_lbl.setWordWrap(True)
        root.addWidget(self.live_lbl)

        self.log = QListWidget(self)
        root.addWidget(self.log, 1)

        row = QHBoxLayout()
        clr = QPushButton("Clear Attempts", self)
        clr.clicked.connect(self.log.clear)
        cls = QPushButton("Close", self)
        cls.clicked.connect(self.accept)
        row.addWidget(clr)
        row.addStretch(1)
        row.addWidget(cls)
        root.addLayout(row)

        self._timer = QTimer(self)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        ox, oy, btns = self._get_state()
        jump_now = 304 in btns  # BTN_SOUTH (A / Cross)
        now = time.perf_counter()

        if jump_now and not self._prev_jump:
            if self._jump1_t is None or (now - self._jump1_t) > 0.45:
                self._jump1_t = now
                self._jump2_t = None
                self.live_lbl.setText("1st Jump detected — dodge at 25°–32° diagonal!")
            elif self._jump2_t is None:
                self._jump2_t = now
                self._jump_gap_ms = (now - self._jump1_t) * 1000.0
                # Angle off straight +Y (0° = straight forward, 30° = ideal speedflip diagonal)
                self._dodge_angle = abs(math.degrees(math.atan2(ox, max(1e-5, oy)))) if oy > 0.1 else 90.0
                self.live_lbl.setText(
                    f"Dodge @ {self._dodge_angle:.1f}° (gap {self._jump_gap_ms:.0f} ms) — pull straight -Y to cancel!"
                )
        self._prev_jump = jump_now

        if self._jump2_t is not None:
            cancel_ms = (now - self._jump2_t) * 1000.0
            if cancel_ms > 320.0:
                self._record(cancel_ms, timed_out=True)
                self._jump1_t = None
                self._jump2_t = None
            elif oy <= -0.70:
                self._record(cancel_ms, timed_out=False)
                self._jump1_t = None
                self._jump2_t = None

    def _record(self, cancel_ms: float, *, timed_out: bool) -> None:
        ang = self._dodge_angle
        gap = self._jump_gap_ms
        if timed_out:
            grade = "NO CANCEL"
        elif 22.0 <= ang <= 36.0 and 35.0 <= gap <= 110.0 and cancel_ms <= 75.0:
            grade = "PERFECT"
        elif ang < 22.0 or ang > 36.0:
            grade = "OFF-ANGLE"
        elif cancel_ms > 75.0:
            grade = "LATE CANCEL"
        else:
            grade = "GOOD"
        line = f"[{grade:<11}]  Angle: {ang:4.1f}°  ·  Jump Gap: {gap:4.0f} ms  ·  Cancel: {cancel_ms:4.0f} ms"
        self.live_lbl.setText(line)
        self.log.insertItem(0, line)

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# J4: Wavedash / Jump Cadence Rhythm Trainer
# ---------------------------------------------------------------------------

class CadenceTrainerDialog(QDialog):
    """Measures exact ms intervals between consecutive button taps (Jump / Powerslide / Boost)."""

    def __init__(
        self,
        get_buttons: Callable[[], tuple[int, ...]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_buttons = get_buttons
        self._prev_down = False
        self._last_t: float | None = None
        self._intervals: list[float] = []

        self.setWindowTitle("HybriStick — Wavedash & Jump Cadence Trainer")
        self.resize(460, 340)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.addWidget(QLabel("Track Button:", self))
        self.btn_combo = QComboBox(self)
        for code, lbl in ((304, "A / Cross (Jump)"), (305, "B / Circle (Boost)"), (307, "X / Square (Powerslide)"), (310, "LB / L1"), (311, "RB / R1")):
            self.btn_combo.addItem(lbl, code)
        top.addWidget(self.btn_combo, 1)
        root.addLayout(top)

        self.stats_lbl = QLabel("Tap the selected button repeatedly to measure cadence (ms)...", self)
        self.stats_lbl.setObjectName("MonoValue")
        root.addWidget(self.stats_lbl)

        self.log = QListWidget(self)
        root.addWidget(self.log, 1)

        row = QHBoxLayout()
        rst = QPushButton("Reset", self)
        rst.clicked.connect(self._reset)
        cls = QPushButton("Close", self)
        cls.clicked.connect(self.accept)
        row.addWidget(rst)
        row.addStretch(1)
        row.addWidget(cls)
        root.addLayout(row)

        self._timer = QTimer(self)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _reset(self) -> None:
        self._last_t = None
        self._intervals.clear()
        self.log.clear()
        self.stats_lbl.setText("Reset — tap the button to measure cadence (ms)...")

    def _tick(self) -> None:
        target = int(self.btn_combo.currentData() or 304)
        down = target in self._get_buttons()
        if down and not self._prev_down:
            now = time.perf_counter()
            if self._last_t is not None:
                dt_ms = (now - self._last_t) * 1000.0
                if dt_ms <= 2000.0:
                    self._intervals.append(dt_ms)
                    avg = sum(self._intervals[-20:]) / len(self._intervals[-20:])
                    self.stats_lbl.setText(f"Last: {dt_ms:5.1f} ms  ·  Avg (20): {avg:5.1f} ms  ·  Taps: {len(self._intervals)}")
                    self.log.insertItem(0, f"Interval #{len(self._intervals)}:  {dt_ms:6.1f} ms")
            self._last_t = now
        self._prev_down = down

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# J5: Session Telemetry History & Progress Log + H5 Polling Inspector
# ---------------------------------------------------------------------------

class SessionHistoryDialog(QDialog):
    """Displays saved session averages (J5) and live USB Polling Rate Inspector (H5)."""

    def __init__(
        self,
        sessions: list[dict[str, Any]],
        measured_hz: float,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("HybriStick — Session Telemetry History & Polling Inspector")
        self.resize(620, 420)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        pinfo = inspect_usb_polling_status(measured_hz)
        poll_lbl = QLabel(
            f"USB Polling Tier: {pinfo['tier']}  ·  usbhid.jspoll={pinfo['jspoll']}\n{pinfo['tip']}",
            self,
        )
        poll_lbl.setObjectName("MonoValue")
        poll_lbl.setWordWrap(True)
        root.addWidget(poll_lbl)

        self.table = QTableWidget(len(sessions), 5, self)
        self.table.setHorizontalHeaderLabels(["Date / Time", "Profile", "Avg Hz", "Circ Err %", "Heat Samples"])
        self.table.horizontalHeader().setStretchLastSection(True)
        for i, row in enumerate(sessions):
            self.table.setItem(i, 0, QTableWidgetItem(str(row.get("timestamp", ""))))
            self.table.setItem(i, 1, QTableWidgetItem(str(row.get("profile", ""))))
            self.table.setItem(i, 2, QTableWidgetItem(f"{float(row.get('avg_hz', 0.0)):.0f} Hz"))
            self.table.setItem(i, 3, QTableWidgetItem(f"{float(row.get('circ_err', 0.0)):.2f}%"))
            self.table.setItem(i, 4, QTableWidgetItem(str(row.get("heat_samples", 0))))
        root.addWidget(self.table, 1)

        cls = QPushButton("Close", self)
        cls.clicked.connect(self.accept)
        root.addWidget(cls, 0, Qt.AlignmentFlag.AlignRight)


# ---------------------------------------------------------------------------
# L1: Built-In Pro Preset Browser (with Live Curve / Shape Preview)
# ---------------------------------------------------------------------------

class PresetBrowserDialog(QDialog):
    """Searchable gallery of curated pro presets with 1-click Save & Apply."""

    def __init__(
        self,
        on_apply: Callable[[Profile], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_apply = on_apply
        self._catalog = build_pro_preset_catalog()
        self.setWindowTitle("HybriStick — Pro Preset Library")
        self.resize(560, 400)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("Search presets (e.g. square, dribble, freestyle, drift, fps)...")
        self.search_edit.textChanged.connect(self._filter)
        root.addWidget(self.search_edit)

        self.list_w = QListWidget(self)
        self.list_w.currentRowChanged.connect(self._on_select)
        root.addWidget(self.list_w, 1)

        self.preview_lbl = QLabel("", self)
        self.preview_lbl.setObjectName("MonoValue")
        self.preview_lbl.setWordWrap(True)
        root.addWidget(self.preview_lbl)

        row = QHBoxLayout()
        row.addStretch(1)
        cls = QPushButton("Close", self)
        cls.clicked.connect(self.reject)
        self.apply_btn = QPushButton("Save && Apply Preset", self)
        self.apply_btn.setObjectName("PrimaryBtn")
        self.apply_btn.clicked.connect(self._apply)
        row.addWidget(cls)
        row.addWidget(self.apply_btn)
        root.addLayout(row)

        self._filtered: list[Profile] = []
        self._filter("")

    def _filter(self, query: str) -> None:
        q = query.strip().lower()
        self._filtered = [p for p in self._catalog if not q or q in p.name.lower() or q in p.description.lower()]
        self.list_w.clear()
        for p in self._filtered:
            self.list_w.addItem(QListWidgetItem(f"{p.name}  —  {p.description[:68]}"))
        if self._filtered:
            self.list_w.setCurrentRow(0)

    def _on_select(self, row: int) -> None:
        if 0 <= row < len(self._filtered):
            p = self._filtered[row]
            ls = p.left_stick
            curve_txt = f"X:{ls.curve_exponent_x:.2f} / Y:{ls.curve_exponent_y:.2f}" if ls.use_separate_xy_curves else f"Exp {ls.curve_exponent:.2f}"
            self.preview_lbl.setText(
                f"{p.description}\n"
                f"Inner: {ls.inner_shape} ({ls.inner_deadzone:.2f}) · Outer: {ls.outer_shape} (sq {ls.square_blend:.2f}, odz {ls.outer_deadzone:.2f}) · Curve: {curve_txt}"
            )

    def _apply(self) -> None:
        row = self.list_w.currentRow()
        if 0 <= row < len(self._filtered):
            self._on_apply(self._filtered[row])
            self.accept()


# ---------------------------------------------------------------------------
# L5: Steam / Heroic / Lutris Launch Options Helper
# ---------------------------------------------------------------------------

class LaunchOptionsHelperDialog(QDialog):
    """Generates ready-to-paste Steam / Heroic / Lutris launch options."""

    def __init__(
        self,
        vid_pid: str,
        profile_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._vid_pid = vid_pid
        self._profile = profile_name
        self.setWindowTitle("HybriStick — Steam / Heroic / Lutris Launch Helper")
        self.resize(560, 290)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.include_ctl = QCheckBox(f"Auto-switch HybriStick profile to '{profile_name}' on game launch", self)
        self.include_ctl.setChecked(True)
        self.include_ctl.toggled.connect(self._refresh)
        root.addWidget(self.include_ctl)

        self.cmd_edit = QTextEdit(self)
        self.cmd_edit.setReadOnly(True)
        root.addWidget(self.cmd_edit, 1)

        row = QHBoxLayout()
        cp = QPushButton("Copy Launch Options", self)
        cp.setObjectName("PrimaryBtn")
        cp.clicked.connect(lambda: QApplication.clipboard().setText(self.cmd_edit.toPlainText().strip()))
        cls = QPushButton("Close", self)
        cls.clicked.connect(self.accept)
        row.addWidget(cp)
        row.addStretch(1)
        row.addWidget(cls)
        root.addLayout(row)
        self._refresh()

    def _refresh(self) -> None:
        env_parts = []
        if self._vid_pid and "/" in self._vid_pid:
            env_parts.append(f"SDL_GAMECONTROLLER_IGNORE_DEVICES={self._vid_pid}")
        env_parts.append("SDL_JOYSTICK_HIDAPI=0")
        env_str = " ".join(env_parts)
        if self.include_ctl.isChecked() and self._profile:
            safe_p = self._profile.replace('"', '\\"')
            full = f'sh -c \'hybristick-ctl profile "{safe_p}" >/dev/null 2>&1 || true; exec {env_str} "$@"\' -- %command%'
        else:
            full = f"{env_str} %command%"
        self.cmd_edit.setPlainText(full)


# ---------------------------------------------------------------------------
# N4 (v3.3.0): Per-Button Custom Glow Colors Dialog
# ---------------------------------------------------------------------------

_HUD_BUTTON_COLOR_SLOTS: tuple[tuple[str, str], ...] = (
    ("a", "A / Cross (×)"),
    ("b", "B / Circle (○)"),
    ("x", "X / Square (□)"),
    ("y", "Y / Triangle (△)"),
    ("lb", "LB / L1"),
    ("rb", "RB / R1"),
    ("lt", "LT / L2 Trigger"),
    ("rt", "RT / R2 Trigger"),
    ("l3", "L3 / Left Stick"),
    ("r3", "R3 / Right Stick"),
    ("dpad", "D-Pad"),
    ("select", "View / Share / -"),
    ("start", "Menu / Options / +"),
    ("guide", "Guide / PS / Home"),
)


class HudButtonColorsDialog(QDialog):
    """N4: Assign custom per-button glow colors for the desktop HUD and OBS overlay."""

    def __init__(
        self,
        initial_colors: dict[str, str],
        default_accent: str = "#FF2E4C",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._colors: dict[str, str] = {
            str(k).lower(): str(v) for k, v in (initial_colors or {}).items() if v
        }
        self._default_accent = default_accent or "#FF2E4C"
        self._swatches: dict[str, QPushButton] = {}

        self.setWindowTitle("HybriStick — HUD Per-Button Glow Colors")
        self.resize(540, 380)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hint = QLabel(
            "Click any button to pick a custom highlight color. Click × to revert a button back to the global HUD accent.",
            self,
        )
        hint.setWordWrap(True)
        hint.setObjectName("MutedText")
        root.addWidget(hint)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        for idx, (key, label) in enumerate(_HUD_BUTTON_COLOR_SLOTS):
            r = idx // 2
            c = (idx % 2) * 3
            lbl = QLabel(label, self)
            lbl.setObjectName("ControlLabel")
            grid.addWidget(lbl, r, c)

            btn = QPushButton(self)
            btn.setFixedWidth(92)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self._pick(k))
            self._swatches[key] = btn
            grid.addWidget(btn, r, c + 1)

            clr = QPushButton("×", self)
            clr.setObjectName("IconBtn")
            clr.setFixedSize(26, 26)
            clr.setToolTip("Revert to global HUD accent")
            clr.clicked.connect(lambda _c=False, k=key: self._clear_one(k))
            grid.addWidget(clr, r, c + 2)
        root.addLayout(grid)
        root.addStretch(1)

        row = QHBoxLayout()
        reset_btn = QPushButton("Reset All to Global Accent", self)
        reset_btn.clicked.connect(self._reset_all)
        save_btn = QPushButton("Save Colors", self)
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        row.addWidget(reset_btn)
        row.addStretch(1)
        row.addWidget(cancel_btn)
        row.addWidget(save_btn)
        root.addLayout(row)

        self._refresh_swatches()

    def _refresh_swatches(self) -> None:
        for key, btn in self._swatches.items():
            hx = self._colors.get(key)
            if hx:
                btn.setText(hx.upper())
                btn.setStyleSheet(
                    f"background: {hx}; color: #0B0C10; font-weight: 700; border: 1px solid #FFFFFF; border-radius: 6px; padding: 3px 6px;"
                )
            else:
                btn.setText("Default")
                btn.setStyleSheet(
                    f"background: #1A1E2B; color: #A6B0C8; border: 1px solid {self._default_accent}; border-radius: 6px; padding: 3px 6px;"
                )

    def _pick(self, key: str) -> None:
        cur = QColor(self._colors.get(key) or self._default_accent)
        col = QColorDialog.getColor(cur, self, f"Pick Glow Color for {key.upper()}")
        if col.isValid():
            self._colors[key] = col.name()
            self._refresh_swatches()

    def _clear_one(self, key: str) -> None:
        self._colors.pop(key, None)
        self._refresh_swatches()

    def _reset_all(self) -> None:
        self._colors.clear()
        self._refresh_swatches()

    def result_colors(self) -> dict[str, str]:
        return dict(self._colors)
