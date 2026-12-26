"""v3.0.0 interactive dialogs for HybriStick Linux:
- A6: CalibrationWizardDialog (guided 5-second center + 4-direction reach + safe deadzone wizard)
- C4: CustomHudSkinDialog (3-stop gradient & color picker with live HUD preview)
- D2: FlipCancelTrainerDialog (live +Y -> -Y cancel speed ms & X-purity coach)
- D4: InputReplayDialog (record & slow-mo scrub .hybrirec analog stick replays)
- D5: HealthReportDialog (exportable controller wear & health report card PNG/MD)
- F4: ProfileDiffDialog (side-by-side profile comparison with selective copy)
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import time
from typing import Any, Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from hud_overlay import FreeplayHudWindow
from profiles import Profile


# ---------------------------------------------------------------------------
# A6: Guided 5-Second Stick Calibration Wizard
# ---------------------------------------------------------------------------

class CalibrationWizardDialog(QDialog):
    """2-phase guided wizard computing center offset, 4-direction reach, and safe inner deadzone."""

    def __init__(
        self,
        get_raw_stick: Callable[[], tuple[float, float]],
        on_apply: Callable[[dict[str, float]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_raw = get_raw_stick
        self._on_apply = on_apply
        self._phase = 0  # 0=idle, 1=center(2s), 2=rotate(3s), 3=done
        self._phase_start = 0.0
        self._center_samples: list[tuple[float, float]] = []
        self._max_px = 0.70
        self._max_nx = 0.70
        self._max_py = 0.70
        self._max_ny = 0.70
        self._result: dict[str, float] | None = None

        self.setWindowTitle("HybriStick — Guided 5-Second Calibration Wizard")
        self.resize(460, 310)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = QLabel("GUIDED STICK CALIBRATION WIZARD", self)
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        self.instr_lbl = QLabel(
            "Step 1 (2s): Leave the stick completely untouched at rest.\n"
            "Step 2 (3s): Slowly rotate the stick around the full outer rim (360°).",
            self,
        )
        self.instr_lbl.setWordWrap(True)
        root.addWidget(self.instr_lbl)

        self.progress = QProgressBar(self)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        self.result_lbl = QLabel("Press Start Calibration when ready.", self)
        self.result_lbl.setObjectName("MonoValue")
        self.result_lbl.setWordWrap(True)
        root.addWidget(self.result_lbl, 1)

        btn_row = QHBoxLayout()
        self.start_btn = QPushButton("Start Calibration", self)
        self.start_btn.setObjectName("PrimaryBtn")
        self.start_btn.clicked.connect(self._start)
        self.apply_btn = QPushButton("Apply Calibration", self)
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply)
        close_btn = QPushButton("Close", self)
        close_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.apply_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._tick)

    def _start(self) -> None:
        self._phase = 1
        self._phase_start = time.monotonic()
        self._center_samples.clear()
        self._max_px = self._max_nx = self._max_py = self._max_ny = 0.70
        self._result = None
        self.apply_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.instr_lbl.setText("PHASE 1/2: Release the stick completely — measuring center drift & noise...")
        self._timer.start()

    def _tick(self) -> None:
        now = time.monotonic()
        elapsed = now - self._phase_start
        rx, ry = self._get_raw()
        if self._phase == 1:
            self._center_samples.append((rx, ry))
            self.progress.setValue(min(40, int((elapsed / 2.0) * 40)))
            if elapsed >= 2.0:
                self._phase = 2
                self._phase_start = now
                self.instr_lbl.setText("PHASE 2/2: Rotate the stick slowly around the full 360° outer rim!")
        elif self._phase == 2:
            self._max_px = max(self._max_px, rx)
            self._max_nx = max(self._max_nx, -rx)
            self._max_py = max(self._max_py, ry)
            self._max_ny = max(self._max_ny, -ry)
            self.progress.setValue(min(100, 40 + int((elapsed / 3.0) * 60)))
            if elapsed >= 3.0:
                self._finish()

    def _finish(self) -> None:
        self._timer.stop()
        self._phase = 3
        self.start_btn.setEnabled(True)
        n = max(1, len(self._center_samples))
        cx = sum(p[0] for p in self._center_samples) / n
        cy = sum(p[1] for p in self._center_samples) / n
        max_noise = max((math.hypot(p[0] - cx, p[1] - cy) for p in self._center_samples), default=0.01)
        rec_dz = round(min(0.20, max(0.03, max_noise + 0.025)), 2)
        self._result = {
            "center_offset_x": round(max(-0.20, min(0.20, cx)), 4),
            "center_offset_y": round(max(-0.20, min(0.20, cy)), 4),
            "outer_reach_x": round(max(0.70, min(1.05, self._max_px)), 3),
            "reach_neg_x": round(max(0.70, min(1.05, self._max_nx)), 3),
            "outer_reach_y": round(max(0.70, min(1.05, self._max_py)), 3),
            "reach_neg_y": round(max(0.70, min(1.05, self._max_ny)), 3),
            "inner_deadzone": rec_dz,
        }
        self.instr_lbl.setText("Calibration complete! Review results below and click Apply Calibration.")
        self.result_lbl.setText(
            f"Center Offset:  ({self._result['center_offset_x']:+.4f}, {self._result['center_offset_y']:+.4f})\n"
            f"Per-Dir Reach:  +X {self._result['outer_reach_x']:.2f} | -X {self._result['reach_neg_x']:.2f} | "
            f"+Y {self._result['outer_reach_y']:.2f} | -Y {self._result['reach_neg_y']:.2f}\n"
            f"Resting Noise:  {max_noise:.4f}  →  Recommended Inner Deadzone: {rec_dz:.2f}"
        )
        self.apply_btn.setEnabled(True)

    def _apply(self) -> None:
        if self._result is not None:
            self._on_apply(self._result)
            self.accept()

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# C4: Custom HUD Skin / 3-Stop Gradient Builder
# ---------------------------------------------------------------------------

class CustomHudSkinDialog(QDialog):
    """Create and preview custom 3-stop gradient HUD skins."""

    def __init__(
        self,
        layout_key: str = "xbox",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("HybriStick — Custom HUD Skin Builder")
        self.resize(520, 420)
        self._colors: dict[str, str] = {
            "body_top": "#FF4EE2",
            "body_mid": "#9A6BFF",
            "body_bot": "#38E8FF",
            "trim": "#F4F7FF",
            "border": "#FFFFFF",
            "stick": "#2A2E3D",
        }
        self._saved_name = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("Skin Name:", self))
        self.name_edit = QLineEdit("My Custom Skin", self)
        name_row.addWidget(self.name_edit, 1)
        root.addLayout(name_row)

        grid = QGridLayout()
        self._color_btns: dict[str, QPushButton] = {}
        labels = (
            ("body_top", "Shell Top"),
            ("body_mid", "Shell Mid"),
            ("body_bot", "Shell Bottom"),
            ("trim", "Center Trim / Brow"),
            ("border", "Outline / Border"),
            ("stick", "Stick Caps"),
        )
        for idx, (key, title) in enumerate(labels):
            r, c = divmod(idx, 3)
            btn = QPushButton(f"{title}: {self._colors[key]}", self)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key, t=title: self._pick(k, t))
            self._color_btns[key] = btn
            grid.addWidget(btn, r, c)
        root.addLayout(grid)

        self._preview = FreeplayHudWindow()
        self._preview.setWindowFlags(Qt.WindowType.Widget)
        self._preview.set_layout_key(layout_key)
        self._preview.set_scale(0.95)
        self._preview.set_controller_state(lx=0.35, ly=-0.25, rt=0.85, active_buttons=(304,))
        self._sync_preview()
        root.addWidget(self._preview, 0, Qt.AlignmentFlag.AlignCenter)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save & Apply Skin", self)
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def _pick(self, key: str, title: str) -> None:
        col = QColorDialog.getColor(QColor(self._colors[key]), self, f"Pick {title}")
        if col.isValid():
            self._colors[key] = col.name().upper()
            self._color_btns[key].setText(f"{title}: {self._colors[key]}")
            self._sync_preview()

    def _sync_preview(self) -> None:
        self._preview.set_custom_skins({"__preview__": dict(self._colors)})
        self._preview.set_style_key("__preview__")

    def _on_save(self) -> None:
        clean = self.name_edit.text().strip()
        if not clean:
            QMessageBox.warning(self, "Skin Name", "Please enter a skin name.")
            return
        self._saved_name = clean
        self.accept()

    def get_skin(self) -> tuple[str, dict[str, str]]:
        return (self._saved_name, dict(self._colors))


# ---------------------------------------------------------------------------
# D2: Flip-Cancel & Stall Purity Trainer
# ---------------------------------------------------------------------------

class FlipCancelTrainerDialog(QDialog):
    """Measures +Y -> -Y flip-cancel speed (ms) and horizontal X purity live."""

    def __init__(
        self,
        get_out_stick: Callable[[], tuple[float, float]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_out = get_out_stick
        self._armed_t: float | None = None
        self._peak_x_drift = 0.0
        self._best_ms: float | None = None

        self.setWindowTitle("HybriStick — Flip-Cancel & Stall Purity Trainer")
        self.resize(450, 340)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("FLIP-CANCEL & STALL PURITY COACH", self)
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        sub = QLabel(
            "Push Left Stick forward (+Y > 0.70), then snap straight back (-Y < -0.70) as fast as possible.",
            self,
        )
        sub.setObjectName("MutedText")
        sub.setWordWrap(True)
        root.addWidget(sub)

        self.live_lbl = QLabel("READY — Waiting for forward tilt (+Y > 0.70)...", self)
        self.live_lbl.setObjectName("MonoValue")
        root.addWidget(self.live_lbl)

        self.best_lbl = QLabel("Session Best: -- ms", self)
        self.best_lbl.setObjectName("MonoValue")
        root.addWidget(self.best_lbl)

        self.history = QListWidget(self)
        root.addWidget(self.history, 1)

        row = QHBoxLayout()
        rst = QPushButton("Reset Best", self)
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
        self._best_ms = None
        self._armed_t = None
        self.history.clear()
        self.best_lbl.setText("Session Best: -- ms")

    def _tick(self) -> None:
        ox, oy = self._get_out()
        now = time.perf_counter()
        if oy >= 0.70:
            self._armed_t = now
            self._peak_x_drift = 0.0
            self.live_lbl.setText("ARMED (+Y) — Snap straight back to -Y!")
        elif self._armed_t is not None:
            dt_ms = (now - self._armed_t) * 1000.0
            self._peak_x_drift = max(self._peak_x_drift, abs(ox))
            if dt_ms > 450.0:
                self._armed_t = None
                self.live_lbl.setText("Timed out (>450 ms) — push +Y again to arm.")
            elif oy <= -0.70:
                purity = max(0.0, (1.0 - self._peak_x_drift) * 100.0)
                grade = "PRO" if dt_ms <= 55.0 else ("GREAT" if dt_ms <= 85.0 else "SLOW")
                if self._best_ms is None or dt_ms < self._best_ms:
                    self._best_ms = dt_ms
                    self.best_lbl.setText(f"Session Best: {dt_ms:.1f} ms")
                line = f"[{grade}]  {dt_ms:5.1f} ms  ·  X-Purity {purity:5.1f}%  (max |X| {self._peak_x_drift:.2f})"
                self.live_lbl.setText(line)
                self.history.insertItem(0, line)
                self._armed_t = None

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# D4: Analog Stick Replay Recorder & Slow-Mo Scrubber
# ---------------------------------------------------------------------------

class InputReplayDialog(QDialog):
    """Record analog stick frames (.hybrirec) and scrub/replay them on the Stick Visualizer."""

    def __init__(
        self,
        get_sample: Callable[[], tuple[float, float, float, float]],
        on_preview_frame: Callable[[float, float, float, float], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_sample = get_sample
        self._on_preview = on_preview_frame
        self._frames: list[tuple[float, float, float, float, float]] = []
        self._recording = False
        self._playing = False
        self._rec_start = 0.0
        self._play_idx = 0

        self.setWindowTitle("HybriStick — Stick Replay Recorder & Slow-Mo Scrubber")
        self.resize(480, 250)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.status_lbl = QLabel("Idle · 0 frames recorded", self)
        self.status_lbl.setObjectName("MonoValue")
        root.addWidget(self.status_lbl)

        self.scrubber = QSlider(Qt.Orientation.Horizontal, self)
        self.scrubber.setRange(0, 0)
        self.scrubber.valueChanged.connect(self._on_scrub)
        root.addWidget(self.scrubber)

        ctrl = QHBoxLayout()
        self.rec_btn = QPushButton("● Record", self)
        self.rec_btn.setCheckable(True)
        self.rec_btn.toggled.connect(self._toggle_rec)
        self.play_btn = QPushButton("▶ Play", self)
        self.play_btn.setCheckable(True)
        self.play_btn.toggled.connect(self._toggle_play)
        self.speed_combo = QComboBox(self)
        for spd, lbl in ((0.25, "0.25×"), (0.5, "0.5×"), (1.0, "1.0×")):
            self.speed_combo.addItem(lbl, spd)
        self.speed_combo.setCurrentIndex(2)
        ctrl.addWidget(self.rec_btn)
        ctrl.addWidget(self.play_btn)
        ctrl.addWidget(self.speed_combo)
        root.addLayout(ctrl)

        io_row = QHBoxLayout()
        save_btn = QPushButton("Save .hybrirec...", self)
        save_btn.clicked.connect(self._save_file)
        load_btn = QPushButton("Load .hybrirec...", self)
        load_btn.clicked.connect(self._load_file)
        close_btn = QPushButton("Close", self)
        close_btn.clicked.connect(self.accept)
        io_row.addWidget(save_btn)
        io_row.addWidget(load_btn)
        io_row.addStretch(1)
        io_row.addWidget(close_btn)
        root.addLayout(io_row)

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def _toggle_rec(self, checked: bool) -> None:
        self._recording = checked
        if checked:
            self.play_btn.setChecked(False)
            self._frames.clear()
            self._rec_start = time.monotonic()
            self.rec_btn.setText("■ Stop Rec")
            self._timer.start()
        else:
            self.rec_btn.setText("● Record")
            self._timer.stop()
            self.scrubber.setRange(0, max(0, len(self._frames) - 1))
            self.status_lbl.setText(f"Recorded {len(self._frames)} frames")

    def _toggle_play(self, checked: bool) -> None:
        self._playing = checked
        if checked and self._frames:
            self.rec_btn.setChecked(False)
            self._play_idx = self.scrubber.value()
            if self._play_idx >= len(self._frames) - 1:
                self._play_idx = 0
            spd = float(self.speed_combo.currentData() or 1.0)
            self._timer.setInterval(max(8, int(round(16.0 / spd))))
            self.play_btn.setText("❚❚ Pause")
            self._timer.start()
        else:
            self._playing = False
            self.play_btn.setText("▶ Play")
            if not self._recording:
                self._timer.stop()

    def _tick(self) -> None:
        if self._recording:
            rx, ry, ox, oy = self._get_sample()
            self._frames.append((round(time.monotonic() - self._rec_start, 4), rx, ry, ox, oy))
            self.status_lbl.setText(f"Recording... {len(self._frames)} frames")
        elif self._playing and self._frames:
            self.scrubber.setValue(self._play_idx)
            self._play_idx += 1
            if self._play_idx >= len(self._frames):
                self.play_btn.setChecked(False)

    def _on_scrub(self, idx: int) -> None:
        if 0 <= idx < len(self._frames):
            t, rx, ry, ox, oy = self._frames[idx]
            self._on_preview(rx, ry, ox, oy)
            self.status_lbl.setText(f"Frame {idx + 1}/{len(self._frames)} · t={t:.2f}s · OUT ({ox:+.2f}, {oy:+.2f})")

    def _save_file(self) -> None:
        if not self._frames:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Stick Replay", "replay.hybrirec", "HybriStick Replay (*.hybrirec)")
        if path:
            Path(path).write_text(json.dumps({"version": 1, "frames": self._frames}), encoding="utf-8")

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load Stick Replay", "", "HybriStick Replay (*.hybrirec)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self._frames = [tuple(f) for f in data.get("frames", []) if len(f) == 5]
            self.scrubber.setRange(0, max(0, len(self._frames) - 1))
            self.scrubber.setValue(0)
            self.status_lbl.setText(f"Loaded {len(self._frames)} frames")
        except Exception as exc:
            QMessageBox.warning(self, "Load Error", str(exc))

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# D5: Controller Wear & Health Report Card
# ---------------------------------------------------------------------------

class HealthReportDialog(QDialog):
    """Exportable controller health & stick wear summary card (Markdown or PNG)."""

    def __init__(self, report_data: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._data = report_data
        self.setWindowTitle("HybriStick — Controller Health & Wear Report Card")
        self.resize(500, 360)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.card = QFrame(self)
        self.card.setObjectName("Card")
        cl = QVBoxLayout(self.card)
        cl.setContentsMargins(16, 14, 16, 14)
        hdr = QLabel("CONTROLLER HEALTH & WEAR REPORT", self.card)
        hdr.setObjectName("SectionHeader")
        cl.addWidget(hdr)

        md = self.build_markdown()
        self.view = QTextEdit(self.card)
        self.view.setReadOnly(True)
        self.view.setPlainText(md)
        cl.addWidget(self.view, 1)
        root.addWidget(self.card, 1)

        row = QHBoxLayout()
        exp_md = QPushButton("Export Markdown (.md)", self)
        exp_md.clicked.connect(self._export_md)
        exp_png = QPushButton("Export Card (.png)", self)
        exp_png.clicked.connect(self._export_png)
        cls = QPushButton("Close", self)
        cls.clicked.connect(self.accept)
        row.addWidget(exp_md)
        row.addWidget(exp_png)
        row.addStretch(1)
        row.addWidget(cls)
        root.addLayout(row)

    def build_markdown(self) -> str:
        d = self._data
        return (
            f"# HybriStick Controller Health Report\n"
            f"- **Controller:** {d.get('device', 'Unknown')}\n"
            f"- **Active Profile:** {d.get('profile', 'Unknown')}\n"
            f"- **Circularity Error:** {d.get('circ_err', 0.0):.2f}% ({d.get('circ_cov', 0)}/72 sectors)\n"
            f"- **Polling Rate:** {d.get('polling_hz', 0.0):.0f} Hz (Latency: {d.get('latency_us', 0.0):.1f} µs)\n"
            f"- **Center Offset:** ({d.get('cx', 0.0):+.4f}, {d.get('cy', 0.0):+.4f})\n"
            f"- **Per-Dir Reach:** +X {d.get('rx', 1.0):.2f} / -X {d.get('rnx', 1.0):.2f} / +Y {d.get('ry', 1.0):.2f} / -Y {d.get('rny', 1.0):.2f}\n"
            f"- **Inner / Outer Deadzone:** {d.get('inner_dz', 0.05):.2f} / {d.get('outer_dz', 0.0):.2f}\n"
            f"- **Heatmap Samples:** {d.get('heat_samples', 0)}\n"
        )

    def _export_md(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Health Report", "controller_health.md", "Markdown (*.md)")
        if path:
            Path(path).write_text(self.build_markdown(), encoding="utf-8")

    def _export_png(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Health Card PNG", "controller_health.png", "PNG Image (*.png)")
        if path:
            self.card.grab().save(path, "PNG")


# ---------------------------------------------------------------------------
# F4: Visual Profile Diff Viewer
# ---------------------------------------------------------------------------

class ProfileDiffDialog(QDialog):
    """Side-by-side comparison of any 2 profiles highlighting differences."""

    def __init__(self, profiles: list[Profile], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._profiles = {p.name: p for p in profiles}
        self.setWindowTitle("HybriStick — Visual Profile Diff Viewer")
        self.resize(620, 420)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        self.combo_a = QComboBox(self)
        self.combo_b = QComboBox(self)
        for p in profiles:
            self.combo_a.addItem(p.name, p.name)
            self.combo_b.addItem(p.name, p.name)
        if len(profiles) > 1:
            self.combo_b.setCurrentIndex(1)
        self.combo_a.currentIndexChanged.connect(self._refresh)
        self.combo_b.currentIndexChanged.connect(self._refresh)
        top.addWidget(QLabel("Profile A:", self))
        top.addWidget(self.combo_a, 1)
        top.addWidget(QLabel("vs  Profile B:", self))
        top.addWidget(self.combo_b, 1)
        root.addLayout(top)

        self.table = QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(["Parameter", "Profile A", "Profile B"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setColumnWidth(0, 195)
        self.table.setColumnWidth(1, 190)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table, 1)

        cls = QPushButton("Close", self)
        cls.clicked.connect(self.accept)
        root.addWidget(cls, 0, Qt.AlignmentFlag.AlignRight)
        self._refresh()

    def _refresh(self) -> None:
        pa = self._profiles.get(str(self.combo_a.currentData() or ""))
        pb = self._profiles.get(str(self.combo_b.currentData() or ""))
        if pa is None or pb is None:
            return
        rows = [
            ("Left Inner Shape", pa.left_stick.inner_shape, pb.left_stick.inner_shape),
            ("Left Inner Deadzone", f"{pa.left_stick.inner_deadzone:.2f}", f"{pb.left_stick.inner_deadzone:.2f}"),
            ("Left Outer Deadzone", f"{pa.left_stick.outer_deadzone:.2f}", f"{pb.left_stick.outer_deadzone:.2f}"),
            ("Left Outer Shape", pa.left_stick.outer_shape, pb.left_stick.outer_shape),
            ("Left Square Blend", f"{pa.left_stick.square_blend:.2f}", f"{pb.left_stick.square_blend:.2f}"),
            ("Left Rotation (°)", f"{pa.left_stick.rotation_deg:+.1f}°", f"{pb.left_stick.rotation_deg:+.1f}°"),
            ("Left Curve", f"{pa.left_stick.curve_mode} ({pa.left_stick.curve_exponent:.2f})", f"{pb.left_stick.curve_mode} ({pb.left_stick.curve_exponent:.2f})"),
            ("Left X / Y Scale", f"{pa.left_stick.x_outer_scale:.2f}× / {pa.left_stick.y_outer_scale:.2f}×", f"{pb.left_stick.x_outer_scale:.2f}× / {pb.left_stick.y_outer_scale:.2f}×"),
            ("Live Drift Guard", str(pa.left_stick.live_drift_guard), str(pb.left_stick.live_drift_guard)),
            ("Right Stick Enabled", str(pa.right_stick_enabled), str(pb.right_stick_enabled)),
            ("Swap Sticks", str(pa.swap_sticks), str(pb.swap_sticks)),
            ("Mode Shift (A1)", str(pa.mode_shift.enabled), str(pb.mode_shift.enabled)),
            ("Button Remaps", str(len(pa.button_remaps)), str(len(pb.button_remaps))),
            ("Button Chords", str(len(pa.button_chords)), str(len(pb.button_chords))),
        ]
        self.table.setRowCount(len(rows))
        for i, (k, va, vb) in enumerate(rows):
            it_k = QTableWidgetItem(k)
            it_a = QTableWidgetItem(va)
            it_b = QTableWidgetItem(vb)
            if va != vb:
                hi = QColor("#FF2E4C")
                it_a.setForeground(hi)
                it_b.setForeground(QColor("#00E5FF"))
            self.table.setItem(i, 0, it_k)
            self.table.setItem(i, 1, it_a)
            self.table.setItem(i, 2, it_b)
