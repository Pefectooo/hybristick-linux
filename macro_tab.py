"""Native PyQt6 Macros tab widget for HybriStick Linux (all-in-one Game Macro Assistant).

Includes full support for:
- Simple (one-shot & repeat-while-held), Dual-Stage / 2-Stage (`staged`), and
  Conditional (Left Stick X vs `stick_deadzone`) macros
- Visual Stage 1 & Stage 2 step editor (`press`, `release`, `delay`, `delay_var`)
- Create, Edit, Duplicate, Delete, Search, and Type-filter macros
- Single-button & Combo hotkey capture, live input recording, and Test trigger
- Live Delay Variables (add/edit/delete), Engine Settings, Profiles, Key Mappings
- JSON Import / Export and Reset to Defaults
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QLocale, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from macros.config import ConfigManager as MacroConfigManager
from macros.engine import MacroEngine, find_hotkey_conflicts
from macros.keymaps import display_label, normalize_token
from widgets import MacroTimelineWidget, SegmentedControl, ToggleSwitch, ValueSliderRow


def _make_section_label(text: str, parent: QWidget | None = None) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setObjectName("SectionHeader")
    return lbl


def _set_pill_state(pill: QLabel, text: str, state: str) -> None:
    if pill.text() == text and pill.property("state") == state:
        return
    pill.setText(text)
    pill.setProperty("state", state)
    pill.style().unpolish(pill)
    pill.style().polish(pill)


def _set_btn_prop(btn: QPushButton, name: str, value: Any) -> None:
    if btn.property(name) == value:
        return
    btn.setProperty(name, value)
    btn.style().unpolish(btn)
    btn.style().polish(btn)


def _make_macro_badge(text: str, kind: str, parent: QWidget) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setObjectName("MacroBadge")
    lbl.setProperty("kind", kind)
    return lbl


class _SafeSpinBox(QSpinBox):
    """QSpinBox with C locale, no mid-typing spam, and scroll-area-safe wheel handling."""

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


class _SafeDoubleSpinBox(QDoubleSpinBox):
    """QDoubleSpinBox with C locale, no mid-typing spam, and scroll-area-safe wheel handling."""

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


def _format_hotkey(tokens: list[str]) -> str:
    if not tokens:
        return "Unbound"
    return " + ".join(display_label(str(t)) for t in tokens if t)


def _calc_steps_ms(steps: list[dict[str, Any]], delay_vars: dict[str, float]) -> float:
    total = 0.0
    for s in steps:
        stype = s.get("type")
        if stype == "delay":
            total += float(s.get("ms", 0) or 0)
        elif stype == "delay_var":
            vname = str(s.get("var", ""))
            total += float(delay_vars.get(vname, s.get("default_ms", 0) or 0))
    return total


def _slugify_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
    return slug or "custom_macro"


def validate_step_balance(steps: list[dict[str, Any]]) -> list[str]:
    """Return list of warning messages for unclosed key presses or orphan releases."""
    held: dict[str, int] = {}
    warnings: list[str] = []
    for s in steps or []:
        st = s.get("type")
        k = str(s.get("key", "")).strip()
        if not k:
            continue
        if st == "press":
            held[k] = held.get(k, 0) + 1
        elif st == "release":
            if held.get(k, 0) <= 0:
                warnings.append(f"Orphan release for '{k}'")
            else:
                held[k] -= 1
    for k, cnt in held.items():
        if cnt > 0:
            warnings.append(f"Unclosed press for '{k}' (missing release)")
    return warnings


class _StepsEditorWidget(QWidget):
    """Compact editable list of macro steps (`press`, `release`, `delay`, `delay_var`)."""

    stepsChanged = pyqtSignal()

    def __init__(
        self,
        title: str,
        initial_steps: list[dict[str, Any]],
        delay_var_names: list[str],
        action_keys: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._delay_var_names = delay_var_names
        self._action_keys = action_keys
        self._steps: list[dict[str, Any]] = [dict(s) for s in (initial_steps or [])]
        self._rows_container: QVBoxLayout

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.addWidget(_make_section_label(title, self))
        hdr.addStretch(1)
        self._count_lbl = QLabel("", self)
        self._count_lbl.setObjectName("MutedText")
        hdr.addWidget(self._count_lbl)

        for label, stype in (
            ("+ Press", "press"),
            ("+ Release", "release"),
            ("+ Delay", "delay"),
            ("+ Var", "delay_var"),
        ):
            btn = QPushButton(label, self)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet("padding: 3px 7px; font-size: 11px;")
            btn.clicked.connect(lambda _c=False, t=stype: self._add_step(t))
            hdr.addWidget(btn)
        root.addLayout(hdr)

        bake_row = QHBoxLayout()
        bake_row.setSpacing(4)
        b_lbl = QLabel("Bake Delays:", self)
        b_lbl.setObjectName("MutedText")
        bake_row.addWidget(b_lbl)
        for lbl, fn in (
            ("-5ms", lambda: self.shift_delays(-5)),
            ("+5ms", lambda: self.shift_delays(5)),
            ("×0.90", lambda: self.scale_delays(0.90)),
            ("×1.10", lambda: self.scale_delays(1.10)),
        ):
            bb = QPushButton(lbl, self)
            bb.setCursor(Qt.CursorShape.PointingHandCursor)
            bb.setStyleSheet("padding: 2px 6px; font-size: 10px;")
            bb.clicked.connect(lambda _c=False, _f=fn: _f())
            bake_row.addWidget(bb)
        bake_row.addStretch(1)
        self._warn_lbl = QLabel("", self)
        self._warn_lbl.setStyleSheet("color: #FFB647; font-size: 10px; font-weight: 600;")
        self._warn_lbl.setVisible(False)
        bake_row.addWidget(self._warn_lbl)
        root.addLayout(bake_row)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setMinimumHeight(140)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea { background: #0D0F15; border: 1px solid #232734; border-radius: 8px; }"
        )

        inner = QWidget()
        inner.setObjectName("ScrollContent")
        self._rows_container = QVBoxLayout(inner)
        self._rows_container.setContentsMargins(8, 8, 8, 8)
        self._rows_container.setSpacing(5)
        self._scroll.setWidget(inner)
        root.addWidget(self._scroll, 1)

        self._rebuild_rows()

    def set_steps(self, steps: list[dict[str, Any]]) -> None:
        self._steps = [dict(s) for s in (steps or [])]
        self._rebuild_rows()

    def shift_delays(self, delta_ms: int) -> None:
        for s in self._steps:
            if s.get("type") == "delay":
                s["ms"] = max(1, int(s.get("ms", 0)) + int(delta_ms))
        self._rebuild_rows()

    def scale_delays(self, factor: float) -> None:
        for s in self._steps:
            if s.get("type") == "delay":
                s["ms"] = max(1, int(round(float(s.get("ms", 0)) * factor)))
        self._rebuild_rows()

    def _update_validation_warning(self) -> None:
        warns = validate_step_balance(self._steps)
        if warns:
            self._warn_lbl.setText("⚠ " + warns[0])
            self._warn_lbl.setToolTip("\n".join(warns))
            self._warn_lbl.setVisible(True)
        else:
            self._warn_lbl.setVisible(False)

    def get_steps(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in self._steps:
            t = s.get("type", "delay")
            if t in ("press", "release"):
                key = str(s.get("key", "")).strip()
                if key:
                    out.append({"type": t, "key": key})
            elif t == "delay":
                out.append({"type": "delay", "ms": max(0, int(round(float(s.get("ms", 10) or 0))))})
            elif t == "delay_var":
                var = str(s.get("var", "")).strip()
                if var:
                    out.append(
                        {
                            "type": "delay_var",
                            "var": var,
                            "default_ms": max(0, int(round(float(s.get("default_ms", 10) or 0)))),
                        }
                    )
        return out

    def _add_step(self, stype: str) -> None:
        if stype in ("press", "release"):
            default_key = self._action_keys[0] if self._action_keys else "jump"
            self._steps.append({"type": stype, "key": default_key})
        elif stype == "delay":
            self._steps.append({"type": "delay", "ms": 10})
        elif stype == "delay_var":
            default_var = self._delay_var_names[0] if self._delay_var_names else "repeat_delay_ms"
            self._steps.append({"type": "delay_var", "var": default_var, "default_ms": 20})
        self._rebuild_rows()
        sb = self._scroll.verticalScrollBar()
        if sb is not None:
            QTimer.singleShot(0, lambda: sb.setValue(sb.maximum()))

    def _move_step(self, idx: int, delta: int) -> None:
        j = idx + delta
        if 0 <= j < len(self._steps):
            self._steps[idx], self._steps[j] = self._steps[j], self._steps[idx]
            self._rebuild_rows()

    def _remove_step(self, idx: int) -> None:
        if 0 <= idx < len(self._steps):
            self._steps.pop(idx)
            self._rebuild_rows()

    def _rebuild_rows(self) -> None:
        while self._rows_container.count():
            item = self._rows_container.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        self._count_lbl.setText(f"{len(self._steps)} steps")

        if not self._steps:
            empty = QLabel("No steps yet. Use + Press / + Release / + Delay / + Var.", self)
            empty.setObjectName("MutedText")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._rows_container.addWidget(empty)
            self._rows_container.addStretch(1)
            self.stepsChanged.emit()
            return

        accent_map = {
            "press": "#36E080",
            "release": "#FF4D67",
            "delay": "#00D4FF",
            "delay_var": "#B894FF",
        }
        for idx, step in enumerate(self._steps):
            cur_type = str(step.get("type", "delay"))
            stripe = accent_map.get(cur_type, "#5A637A")
            row_w = QFrame()
            row_w.setStyleSheet(
                f"QFrame {{ background: {'#131722' if idx % 2 == 0 else '#171B28'}; "
                f"border: 1px solid #232838; border-left: 3px solid {stripe}; border-radius: 6px; }}"
            )
            row = QHBoxLayout(row_w)
            row.setContentsMargins(8, 5, 8, 5)
            row.setSpacing(8)

            num = QLabel(f"{idx + 1:02d}", row_w)
            num.setObjectName("MutedText")
            num.setFixedWidth(22)
            num.setStyleSheet("font-family: 'JetBrains Mono', monospace; font-size: 11px; border: none; background: transparent;")
            row.addWidget(num)

            type_cb = QComboBox(row_w)
            type_cb.addItems(["press", "release", "delay", "delay_var"])
            if type_cb.findText(cur_type) >= 0:
                type_cb.setCurrentText(cur_type)
            type_cb.setFixedWidth(114)
            type_cb.currentTextChanged.connect(lambda nt, i=idx: self._on_type_changed(i, nt))
            row.addWidget(type_cb)

            if cur_type in ("press", "release"):
                key_cb = QComboBox(row_w)
                key_cb.setEditable(True)
                key_cb.addItems(self._action_keys)
                cur_key = str(step.get("key", ""))
                key_cb.setCurrentText(cur_key)
                key_cb.currentTextChanged.connect(lambda val, i=idx: self._steps[i].__setitem__("key", val.strip()))
                row.addWidget(key_cb, 1)
            elif cur_type == "delay":
                ms_spin = _SafeSpinBox(row_w)
                ms_spin.setObjectName("ValueBadge")
                ms_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
                ms_spin.setRange(0, 5000)
                ms_spin.setSuffix(" ms")
                ms_spin.setFixedWidth(110)
                ms_spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                ms_spin.setValue(int(round(float(step.get("ms", 10) or 0))))
                ms_spin.valueChanged.connect(lambda v, i=idx: self._steps[i].__setitem__("ms", int(v)))
                row.addWidget(ms_spin)
                row.addStretch(1)
            elif cur_type == "delay_var":
                var_cb = QComboBox(row_w)
                var_cb.setEditable(True)
                var_cb.addItems(self._delay_var_names)
                var_cb.setCurrentText(str(step.get("var", "")))
                var_cb.currentTextChanged.connect(lambda val, i=idx: self._steps[i].__setitem__("var", val.strip()))
                row.addWidget(var_cb, 1)

                def_spin = _SafeSpinBox(row_w)
                def_spin.setObjectName("ValueBadge")
                def_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
                def_spin.setRange(0, 5000)
                def_spin.setPrefix("def ")
                def_spin.setSuffix(" ms")
                def_spin.setFixedWidth(116)
                def_spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                def_spin.setValue(int(round(float(step.get("default_ms", 10) or 0))))
                def_spin.valueChanged.connect(lambda v, i=idx: self._steps[i].__setitem__("default_ms", int(v)))
                row.addWidget(def_spin)

            up_btn = QPushButton("↑", row_w)
            up_btn.setObjectName("IconBtn")
            up_btn.setFixedSize(28, 28)
            up_btn.setEnabled(idx > 0)
            up_btn.clicked.connect(lambda _c=False, i=idx: self._move_step(i, -1))
            row.addWidget(up_btn)

            dn_btn = QPushButton("↓", row_w)
            dn_btn.setObjectName("IconBtn")
            dn_btn.setFixedSize(28, 28)
            dn_btn.setEnabled(idx < len(self._steps) - 1)
            dn_btn.clicked.connect(lambda _c=False, i=idx: self._move_step(i, 1))
            row.addWidget(dn_btn)

            del_btn = QPushButton("×", row_w)
            del_btn.setObjectName("IconBtn")
            del_btn.setFixedSize(28, 28)
            del_btn.setMaximumWidth(24)
            del_btn.clicked.connect(lambda _c=False, i=idx: self._remove_step(i))
            row.addWidget(del_btn)

            self._rows_container.addWidget(row_w)

        self._rows_container.addStretch(1)
        self._update_validation_warning()
        self.stepsChanged.emit()

    def _on_type_changed(self, idx: int, new_type: str) -> None:
        if new_type in ("press", "release"):
            default_key = self._action_keys[0] if self._action_keys else "jump"
            self._steps[idx] = {"type": new_type, "key": self._steps[idx].get("key", default_key)}
        elif new_type == "delay":
            self._steps[idx] = {"type": "delay", "ms": int(self._steps[idx].get("ms", 10) or 10)}
        elif new_type == "delay_var":
            default_var = self._delay_var_names[0] if self._delay_var_names else "repeat_delay_ms"
            self._steps[idx] = {
                "type": "delay_var",
                "var": self._steps[idx].get("var", default_var),
                "default_ms": int(self._steps[idx].get("default_ms", 20) or 20),
            }
        self._rebuild_rows()


class MacroEditorDialog(QDialog):
    """Full editor dialog for Simple, Dual-Stage (2-Stage / `staged`), and Conditional macros."""

    def __init__(
        self,
        macro_config: MacroConfigManager,
        existing: dict[str, Any] | None = None,
        initial_steps: list[dict[str, Any]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = macro_config
        self._existing = dict(existing) if existing else None
        self.result_macro: dict[str, Any] | None = None

        self.setWindowTitle("Edit Macro" if existing else "New Macro")
        self.setMinimumSize(620, 560)
        self.setModal(True)

        delay_vars = list(self._cfg.get_delay_vars().keys())
        profiles = self._cfg.get_profiles()
        rl_prof = next((p for p in profiles if p.get("id") == "rocket_league"), None)
        action_keys = sorted(dict((rl_prof or {}).get("mappings") or {}).keys())
        for fallback in ("jump", "move_forward", "backward", "air_steer_left", "air_steer_right", "air_roll_left", "air_roll_right", "boost", "powerslide"):
            if fallback not in action_keys:
                action_keys.append(fallback)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Basic fields
        form_card = QFrame(self)
        form_card.setObjectName("Card")
        fl = QVBoxLayout(form_card)
        fl.setContentsMargins(14, 12, 14, 12)
        fl.setSpacing(8)
        fl.addWidget(_make_section_label("MACRO CONFIGURATION", form_card))

        name_row = QHBoxLayout()
        name_lbl = QLabel("Name", form_card)
        name_lbl.setMinimumWidth(88)
        name_lbl.setObjectName("ControlLabel")
        self.name_edit = QLineEdit(str((existing or {}).get("name", "")), form_card)
        self.name_edit.setPlaceholderText("e.g. Musty (2-Stage) or Custom Stall")
        name_row.addWidget(name_lbl)
        name_row.addWidget(self.name_edit, 1)
        fl.addLayout(name_row)

        meta_row = QHBoxLayout()
        type_lbl = QLabel("Macro Type", form_card)
        type_lbl.setMinimumWidth(88)
        type_lbl.setObjectName("ControlLabel")
        self.type_combo = QComboBox(form_card)
        self.type_combo.addItem("Simple (Single Stage)", "simple")
        self.type_combo.addItem("Dual-Stage (2-Stage)", "staged")
        self.type_combo.addItem("Conditional (Stick Left / Right)", "conditional")
        cur_type = str((existing or {}).get("type", "simple"))
        t_idx = self.type_combo.findData(cur_type)
        if t_idx >= 0:
            self.type_combo.setCurrentIndex(t_idx)
        self.type_combo.currentIndexChanged.connect(self._sync_type_visibility)
        meta_row.addWidget(type_lbl)
        meta_row.addWidget(self.type_combo, 1)

        prof_lbl = QLabel("Profile", form_card)
        prof_lbl.setObjectName("ControlLabel")
        self.profile_combo = QComboBox(form_card)
        for p in profiles:
            self.profile_combo.addItem(str(p.get("name", p.get("id"))), str(p.get("id")))
        cur_prof = str((existing or {}).get("profile", "rocket_league"))
        p_idx = self.profile_combo.findData(cur_prof)
        if p_idx >= 0:
            self.profile_combo.setCurrentIndex(p_idx)
        meta_row.addWidget(prof_lbl)
        meta_row.addWidget(self.profile_combo, 1)
        fl.addLayout(meta_row)

        hk_row = QHBoxLayout()
        hk_lbl = QLabel("Hotkey", form_card)
        hk_lbl.setMinimumWidth(88)
        hk_lbl.setObjectName("ControlLabel")
        cur_hk = ", ".join(str(t) for t in ((existing or {}).get("hotkey") or []))
        self.hotkey_edit = QLineEdit(cur_hk, form_card)
        self.hotkey_edit.setPlaceholderText("e.g. gamepad_rb or gamepad_lb, gamepad_x (comma-separated for combo)")
        hk_row.addWidget(hk_lbl)
        hk_row.addWidget(self.hotkey_edit, 1)
        fl.addLayout(hk_row)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(14)

        self.enabled_toggle = ToggleSwitch(form_card)
        self.enabled_toggle.setChecked(bool((existing or {}).get("enabled", True)))
        opts_row.addWidget(self.enabled_toggle)
        opts_row.addWidget(QLabel("Enabled", form_card))

        self.humanize_toggle = ToggleSwitch(form_card)
        self.humanize_toggle.setChecked(bool((existing or {}).get("humanize", False)))
        opts_row.addWidget(self.humanize_toggle)
        opts_row.addWidget(QLabel("Humanize", form_card))

        self.s1_repeat_toggle = ToggleSwitch(form_card)
        self.s1_repeat_toggle.setChecked(bool((existing or {}).get("stage1_repeat_while_held", False)))
        opts_row.addWidget(self.s1_repeat_toggle)
        self.s1_rep_lbl = QLabel("Repeat S1", form_card)
        opts_row.addWidget(self.s1_rep_lbl)

        self.s2_repeat_toggle = ToggleSwitch(form_card)
        self.s2_repeat_toggle.setChecked(bool((existing or {}).get("stage2_repeat_while_held", False)))
        opts_row.addWidget(self.s2_repeat_toggle)
        self.s2_rep_lbl = QLabel("Repeat S2", form_card)
        opts_row.addWidget(self.s2_rep_lbl)

        self.auto_boost_toggle = ToggleSwitch(form_card)
        self.auto_boost_toggle.setChecked(bool((existing or {}).get("auto_boost", False)))
        opts_row.addWidget(self.auto_boost_toggle)
        self.auto_boost_lbl = QLabel("Auto-Boost", form_card)
        opts_row.addWidget(self.auto_boost_lbl)

        self.auto_ps_toggle = ToggleSwitch(form_card)
        self.auto_ps_toggle.setChecked(bool((existing or {}).get("auto_powerslide", False)))
        opts_row.addWidget(self.auto_ps_toggle)
        self.auto_ps_lbl = QLabel("Auto-Drift", form_card)
        self.auto_ps_lbl.setToolTip("Automatically holds Powerslide through landing + 120 ms tail")
        opts_row.addWidget(self.auto_ps_lbl)

        opts_row.addStretch(1)
        fl.addLayout(opts_row)

        ov_row = QHBoxLayout()
        ov_row.setSpacing(10)
        sn_lbl = QLabel("Stick Neutralize", form_card)
        sn_lbl.setMinimumWidth(88)
        sn_lbl.setObjectName("ControlLabel")
        ov_row.addWidget(sn_lbl)
        self.suppress_ov_combo = QComboBox(form_card)
        for lbl, val in (("Inherit Global", "inherit"), ("Always On", "on"), ("Always Off", "off")):
            self.suppress_ov_combo.addItem(lbl, val)
        si = self.suppress_ov_combo.findData(str((existing or {}).get("suppress_stick", "inherit")))
        if si >= 0:
            self.suppress_ov_combo.setCurrentIndex(si)
        ov_row.addWidget(self.suppress_ov_combo, 1)

        sw_lbl = QLabel("Swallow Hotkey", form_card)
        sw_lbl.setObjectName("ControlLabel")
        ov_row.addWidget(sw_lbl)
        self.swallow_ov_combo = QComboBox(form_card)
        for lbl, val in (("Inherit Global", "inherit"), ("Always On", "on"), ("Always Off", "off")):
            self.swallow_ov_combo.addItem(lbl, val)
        wi = self.swallow_ov_combo.findData(str((existing or {}).get("swallow_button", "inherit")))
        if wi >= 0:
            self.swallow_ov_combo.setCurrentIndex(wi)
        ov_row.addWidget(self.swallow_ov_combo, 1)

        self.cooldown_lbl = QLabel("Cooldown", form_card)
        self.cooldown_lbl.setObjectName("ControlLabel")
        self.cooldown_lbl.setToolTip("Ignore accidental double-taps within this window after triggering (0 = off)")
        ov_row.addWidget(self.cooldown_lbl)
        self.cooldown_spin = _SafeSpinBox(form_card)
        self.cooldown_spin.setObjectName("ValueBadge")
        self.cooldown_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.cooldown_spin.setRange(0, 2000)
        self.cooldown_spin.setSingleStep(10)
        self.cooldown_spin.setSuffix(" ms")
        self.cooldown_spin.setFixedWidth(92)
        self.cooldown_spin.setValue(max(0, min(2000, int((existing or {}).get("cooldown_ms", 0) or 0))))
        ov_row.addWidget(self.cooldown_spin)

        trig_lbl = QLabel("Trigger", form_card)
        trig_lbl.setObjectName("ControlLabel")
        ov_row.addWidget(trig_lbl)
        self.trigger_mode_combo = QComboBox(form_card)
        for lbl, val in (("On Press", "on_press"), ("On Release", "on_release"), ("While Held", "while_held")):
            self.trigger_mode_combo.addItem(lbl, val)
        tmi = self.trigger_mode_combo.findData(str((existing or {}).get("trigger_mode", "on_press") or "on_press"))
        if tmi >= 0:
            self.trigger_mode_combo.setCurrentIndex(tmi)
        ov_row.addWidget(self.trigger_mode_combo, 1)
        fl.addLayout(ov_row)

        self.speed_scale_slider = ValueSliderRow(
            "Speed Scale",
            0.75,
            1.25,
            step=0.01,
            decimals=2,
            suffix="×",
            subtitle="1.00× = exact timings · >1.00× faster · <1.00× slower",
            default_value=1.00,
            parent=form_card,
        )
        try:
            init_scale = float((existing or {}).get("speed_scale", 1.0) or 1.0)
        except (TypeError, ValueError):
            init_scale = 1.0
        self.speed_scale_slider.set_value(max(0.75, min(1.25, init_scale)), emit=False)
        self.speed_scale_slider.valueChanged.connect(self._refresh_timeline)
        fl.addWidget(self.speed_scale_slider)

        root.addWidget(form_card)

        # Stage 1 & Stage 2 editor container
        self.stages_card = QFrame(self)
        self.stages_card.setObjectName("Card")
        sl = QVBoxLayout(self.stages_card)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(10)

        self.stage_hint = QLabel(
            "Dual-Stage (2-Stage): 1st press runs Stage 1; pressing again while Stage 1 runs "
            "(queued) or within the global Stage 2 Window (ms) runs Stage 2.",
            self.stages_card,
        )
        self.stage_hint.setObjectName("MutedText")
        self.stage_hint.setWordWrap(True)
        sl.addWidget(self.stage_hint)

        s1_init = initial_steps if initial_steps is not None else list((existing or {}).get("stage1") or [])
        self.stage1_editor = _StepsEditorWidget("STAGE 1 STEPS", s1_init, delay_vars, action_keys, self.stages_card)
        sl.addWidget(self.stage1_editor, 1)

        self.timeline = MacroTimelineWidget(self.stages_card)
        self.timeline.delayAdjusted.connect(self._on_timeline_delay_adjusted)
        sl.addWidget(self.timeline)
        self.stage1_editor.stepsChanged.connect(self._refresh_timeline)
        self._refresh_timeline()

        s2_init = list((existing or {}).get("stage2") or [])
        self.stage2_editor = _StepsEditorWidget("STAGE 2 STEPS (2-STAGE)", s2_init, delay_vars, action_keys, self.stages_card)
        sl.addWidget(self.stage2_editor, 1)
        root.addWidget(self.stages_card, 1)

        # Conditional container
        self.cond_card = QFrame(self)
        self.cond_card.setObjectName("Card")
        cl = QVBoxLayout(self.cond_card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)
        cl.addWidget(_make_section_label("CONDITIONAL STICK ROUTING (LEFT STICK X)", self.cond_card))
        cond_hint = QLabel(
            "If Left Stick X < -deadzone, runs Left Macro; otherwise runs Right Macro. "
            "Configure threshold in Timings → Conditional Stick Deadzone.",
            self.cond_card,
        )
        cond_hint.setObjectName("MutedText")
        cond_hint.setWordWrap(True)
        cl.addWidget(cond_hint)

        all_macros = self._cfg.get_macros()
        self_id = str((existing or {}).get("id", ""))
        l_row = QHBoxLayout()
        l_lbl = QLabel("Left Macro", self.cond_card)
        l_lbl.setMinimumWidth(88)
        self.left_combo = QComboBox(self.cond_card)
        self.right_combo = QComboBox(self.cond_card)
        for m in all_macros:
            mid = str(m.get("id", ""))
            if mid == self_id or m.get("type") == "conditional":
                continue
            label = f"{m.get('name', mid)} [{m.get('type', 'simple')}]"
            self.left_combo.addItem(label, mid)
            self.right_combo.addItem(label, mid)
        li = self.left_combo.findData(str((existing or {}).get("left", "")))
        if li >= 0:
            self.left_combo.setCurrentIndex(li)
        ri = self.right_combo.findData(str((existing or {}).get("right", "")))
        if ri >= 0:
            self.right_combo.setCurrentIndex(ri)

        l_row.addWidget(l_lbl)
        l_row.addWidget(self.left_combo, 1)
        cl.addLayout(l_row)

        r_row = QHBoxLayout()
        r_lbl = QLabel("Right Macro", self.cond_card)
        r_lbl.setMinimumWidth(88)
        r_row.addWidget(r_lbl)
        r_row.addWidget(self.right_combo, 1)
        cl.addLayout(r_row)
        cl.addStretch(1)
        root.addWidget(self.cond_card, 1)

        # Dialog buttons
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._sync_type_visibility()

    def _on_timeline_delay_adjusted(self, step_idx: int, new_ms: int) -> None:
        steps = self.stage1_editor.get_steps()
        if 0 <= step_idx < len(steps) and steps[step_idx].get("type") == "delay":
            steps[step_idx]["ms"] = max(1, int(new_ms))
            self.stage1_editor.set_steps(steps)
            self._refresh_timeline()

    def _refresh_timeline(self, _val=None) -> None:
        if hasattr(self, "timeline"):
            scale = self.speed_scale_slider.value() if hasattr(self, "speed_scale_slider") else 1.0
            self.timeline.set_steps(
                self.stage1_editor.get_steps(),
                self._cfg.get_delay_vars(),
                speed_scale=scale,
            )

    def _sync_type_visibility(self) -> None:
        mtype = str(self.type_combo.currentData())
        is_cond = mtype == "conditional"
        is_staged = mtype == "staged"
        self.stages_card.setVisible(not is_cond)
        self.cond_card.setVisible(is_cond)
        self.stage2_editor.setVisible(is_staged)
        self.stage_hint.setVisible(is_staged)
        self.s1_repeat_toggle.setVisible(not is_cond)
        self.s1_rep_lbl.setVisible(not is_cond)
        self.s2_repeat_toggle.setVisible(is_staged)
        self.s2_rep_lbl.setVisible(is_staged)
        self.auto_boost_toggle.setVisible(not is_cond)
        self.auto_boost_lbl.setVisible(not is_cond)
        self.auto_ps_toggle.setVisible(not is_cond)
        self.auto_ps_lbl.setVisible(not is_cond)
        self.speed_scale_slider.setVisible(not is_cond)
        self.cooldown_lbl.setVisible(not is_cond)
        self.cooldown_spin.setVisible(not is_cond)

    def _on_save(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Missing Name", "Please enter a name for the macro.")
            return

        mtype = str(self.type_combo.currentData())
        profile = str(self.profile_combo.currentData() or "rocket_league")
        hotkey = [
            normalize_token(tok.strip())
            for tok in self.hotkey_edit.text().split(",")
            if tok.strip()
        ]

        data: dict[str, Any] = {
            "id": str(self._existing.get("id")) if self._existing else _slugify_id(name),
            "name": name,
            "enabled": bool(self.enabled_toggle.isChecked()),
            "hotkey": hotkey,
            "type": mtype,
            "humanize": bool(self.humanize_toggle.isChecked()),
            "auto_boost": bool(self.auto_boost_toggle.isChecked()),
            "auto_powerslide": bool(self.auto_ps_toggle.isChecked()),
            "speed_scale": round(float(self.speed_scale_slider.value()), 3),
            "cooldown_ms": int(self.cooldown_spin.value()),
            "suppress_stick": str(self.suppress_ov_combo.currentData() or "inherit"),
            "swallow_button": str(self.swallow_ov_combo.currentData() or "inherit"),
            "trigger_mode": str(self.trigger_mode_combo.currentData() or "on_press"),
            "profile": profile,
        }

        if mtype == "conditional":
            data["left"] = str(self.left_combo.currentData() or "")
            data["right"] = str(self.right_combo.currentData() or "")
        else:
            data["stage1"] = self.stage1_editor.get_steps()
            data["stage1_repeat_while_held"] = bool(self.s1_repeat_toggle.isChecked())
            if mtype == "staged":
                data["stage2"] = self.stage2_editor.get_steps()
                data["stage2_repeat_while_held"] = bool(self.s2_repeat_toggle.isChecked())

        self.result_macro = data
        self.accept()


class MacroTabWidget(QWidget):
    """All-in-one Rocket League KBM Macro control panel styled to match HybriStick Linux."""

    active_macros_changed = pyqtSignal(list)
    speedflip_check_requested = pyqtSignal()
    profile_cycle_hotkey_captured = pyqtSignal(list)
    profile_cycle_capture_cancelled = pyqtSignal()

    _capture_result_sig = pyqtSignal(str, list)
    _capture_cancelled_sig = pyqtSignal(str)
    _record_result_sig = pyqtSignal(dict)
    _record_step_sig = pyqtSignal(int)
    _state_changed_sig = pyqtSignal(bool)
    _activity_sig = pyqtSignal(dict)
    _macro_active_sig = pyqtSignal(list, list)
    _virtual_keys_sig = pyqtSignal(list, bool)

    def __init__(
        self,
        macro_config: MacroConfigManager,
        macro_engine: MacroEngine,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = macro_config
        self._engine = macro_engine
        self._binding_macro_id: str | None = None
        self._bind_buttons: dict[str, QPushButton] = {}
        self._enable_toggles: dict[str, ToggleSwitch] = {}
        self._macro_cards: list[dict[str, Any]] = []
        self._cards_by_id: dict[str, QFrame] = {}
        self._running_macro_ids: set[str] = set()
        self._session_counts: dict[str, int] = {}
        self._library_scroll: QScrollArea | None = None
        self._empty_library_lbl: QLabel | None = None
        self._delay_spins: dict[str, QSpinBox] = {}
        self._mapping_edits: dict[str, QLineEdit] = {}
        self._syncing = False
        self._filter_mode = "all"
        self._search_text = ""
        self._selected_profile_id = "rocket_league"
        self._timings_dirty = False

        self._capture_result_sig.connect(self._on_capture_result)
        self._capture_cancelled_sig.connect(self._on_capture_cancelled)
        self._record_result_sig.connect(self._on_record_result)
        self._record_step_sig.connect(self._on_record_step)
        self._state_changed_sig.connect(self._on_external_state_change)
        self._activity_sig.connect(self._append_activity_item)
        self._macro_active_sig.connect(self._on_macro_active_changed)
        self._virtual_keys_sig.connect(self._on_virtual_keys_changed)

        self._build_ui()
        self.refresh_all()

    def handle_engine_event(self, event_type: str, payload: dict) -> None:
        """Thread-safe entrypoint invoked from MacroEngine background callbacks."""
        if event_type == "capture_result":
            self._capture_result_sig.emit(
                str(payload.get("target") or ""),
                list(payload.get("tokens") or []),
            )
        elif event_type == "capture_cancelled":
            self._capture_cancelled_sig.emit(str(payload.get("target") or ""))
        elif event_type == "record_result":
            self._record_result_sig.emit(dict(payload))
        elif event_type == "record_step":
            self._record_step_sig.emit(int(payload.get("step_count", 0)))
        elif event_type == "state_changed":
            self._state_changed_sig.emit(bool(payload.get("listening", True)))
        elif event_type == "activity":
            self._activity_sig.emit(dict(payload))
        elif event_type == "macro_active_changed":
            self._macro_active_sig.emit(
                list(payload.get("active_ids") or []),
                list(payload.get("active_names") or []),
            )
        elif event_type == "virtual_keys_changed":
            self._virtual_keys_sig.emit(
                list(payload.get("keys") or []),
                bool(payload.get("dry_run", False)),
            )

    def _on_macro_active_changed(self, active_ids: list, active_names: list) -> None:
        new_set = {str(mid) for mid in active_ids}
        changed = self._running_macro_ids ^ new_set
        self._running_macro_ids = new_set
        for mid in changed:
            card = self._cards_by_id.get(mid)
            if card is not None:
                card.setProperty("running", "true" if mid in new_set else "false")
                card.style().unpolish(card)
                card.style().polish(card)
        self.active_macros_changed.emit([str(n) for n in active_names])

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 2, 0)
        root.setSpacing(10)

        # Master header card
        head_card = QFrame(self)
        head_card.setObjectName("Card")
        hl = QVBoxLayout(head_card)
        hl.setContentsMargins(14, 12, 14, 12)
        hl.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        top_row.addWidget(_make_section_label("ROCKET LEAGUE MACROS (KBM UINPUT)", head_card))
        top_row.addStretch(1)

        self.mode_pill = QLabel("MOCK MODE", head_card)
        self.mode_pill.setObjectName("StatusPill")
        top_row.addWidget(self.mode_pill)

        self.status_pill = QLabel("ACTIVE", head_card)
        self.status_pill.setObjectName("StatusPill")
        top_row.addWidget(self.status_pill)
        hl.addLayout(top_row)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(8)
        en_lbl = QLabel("Enable Macros", head_card)
        en_lbl.setObjectName("ControlLabel")
        ctrl_row.addWidget(en_lbl)

        self.master_toggle = ToggleSwitch(head_card)
        self.master_toggle.toggled.connect(self._on_master_toggled)
        ctrl_row.addWidget(self.master_toggle)

        ctrl_row.addSpacing(6)
        self.focus_lbl = QLabel("RL Focus Only", head_card)
        self.focus_lbl.setObjectName("MutedText")
        ctrl_row.addWidget(self.focus_lbl)
        self.focus_toggle = ToggleSwitch(head_card)
        self.focus_toggle.toggled.connect(self._on_focus_only_toggled)
        ctrl_row.addWidget(self.focus_toggle)

        ctrl_row.addStretch(1)

        self.speedflip_check_btn = QPushButton("SF Check", head_card)
        self.speedflip_check_btn.setObjectName("CompactBtn")
        self.speedflip_check_btn.setMinimumWidth(74)
        self.speedflip_check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speedflip_check_btn.setToolTip("Speedflip Check — verify & auto-fix controller Speedflip readiness settings")
        self.speedflip_check_btn.clicked.connect(self.speedflip_check_requested.emit)
        ctrl_row.addWidget(self.speedflip_check_btn)

        self.record_btn = QPushButton("Record", head_card)
        self.record_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.record_btn.setToolTip("Record a new macro sequence from live inputs")
        self.record_btn.clicked.connect(self._on_toggle_recording)
        ctrl_row.addWidget(self.record_btn)

        self.new_macro_btn = QPushButton("+ New", head_card)
        self.new_macro_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_macro_btn.clicked.connect(self._on_new_macro)
        ctrl_row.addWidget(self.new_macro_btn)

        self.stop_all_btn = QPushButton("Stop All", head_card)
        self.stop_all_btn.setObjectName("DangerBtn")
        self.stop_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_all_btn.clicked.connect(self._engine.stop_all_macros)
        ctrl_row.addWidget(self.stop_all_btn)
        hl.addLayout(ctrl_row)

        if self._engine.output.warning:
            warn_lbl = QLabel(self._engine.output.warning, head_card)
            warn_lbl.setObjectName("MutedText")
            warn_lbl.setStyleSheet("color: #FFB647;")
            warn_lbl.setWordWrap(True)
            hl.addWidget(warn_lbl)

        root.addWidget(head_card)

        # Sub-tabs
        self.sub_tabs = SegmentedControl(
            [
                ("library", "Library"),
                ("timings", "Timings"),
                ("mappings", "Key Mappings"),
                ("activity", "Activity"),
            ],
            self,
        )
        self.sub_tabs.changed.connect(self._on_sub_tab_changed)
        root.addWidget(self.sub_tabs)

        self.sub_stack = QStackedWidget(self)
        self.sub_stack.addWidget(self._build_library_page())
        self.sub_stack.addWidget(self._build_timings_page())
        self.sub_stack.addWidget(self._build_mappings_page())
        self.sub_stack.addWidget(self._build_activity_page())
        root.addWidget(self.sub_stack, 1)

    def _build_library_page(self) -> QWidget:
        page = QWidget(self)
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)

        # Filter & search bar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.filter_tabs = SegmentedControl(
            [
                ("all", "All"),
                ("pinned", "★"),
                ("simple", "Simple"),
                ("staged", "2-Stage"),
                ("conditional", "Cond."),
                ("enabled", "On"),
            ],
            page,
        )
        self.filter_tabs.changed.connect(self._on_filter_changed)
        filter_row.addWidget(self.filter_tabs)

        self.search_edit = QLineEdit(page)
        self.search_edit.setPlaceholderText("Filter macros...")
        self.search_edit.setMaximumWidth(155)
        self.search_edit.textChanged.connect(self._on_search_changed)
        filter_row.addWidget(self.search_edit)

        self.import_one_btn = QPushButton("Import", page)
        self.import_one_btn.setObjectName("CompactBtn")
        self.import_one_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_one_btn.setToolTip("Import a single shared macro .json file")
        self.import_one_btn.clicked.connect(self._on_import_single_macro)
        filter_row.addWidget(self.import_one_btn)

        self.bulk_btn = QPushButton("Bulk ▾", page)
        self.bulk_btn.setObjectName("CompactBtn")
        self.bulk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bulk_menu = QMenu(self.bulk_btn)
        bulk_menu.addAction("Disable All Macros", self.bulk_disable_all)
        bulk_menu.addAction("Enable All Bound Macros", self.bulk_enable_bound)
        self.bulk_btn.setMenu(bulk_menu)
        filter_row.addWidget(self.bulk_btn)
        pl.addLayout(filter_row)

        scroll = QScrollArea(page)
        self._library_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        container.setObjectName("ScrollContent")
        self._library_layout = QVBoxLayout(container)
        self._library_layout.setContentsMargins(0, 0, 12, 0)
        self._library_layout.setSpacing(6)
        scroll.setWidget(container)
        pl.addWidget(scroll, 1)
        return page

    def _build_timings_page(self) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        container.setObjectName("ScrollContent")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(10)

        # General macro engine settings card
        gen_card = QFrame(container)
        gen_card.setObjectName("Card")
        gl = QVBoxLayout(gen_card)
        gl.setContentsMargins(14, 12, 14, 12)
        gl.setSpacing(8)
        gl.addWidget(_make_section_label("ENGINE SETTINGS (DUAL-STAGE & GENERAL)", gen_card))

        self.stage2_spin = self._add_int_row(gl, gen_card, "Stage 2 Window (2-Stage)", 20, 2000, " ms")
        self.stage2_spin.valueChanged.connect(
            lambda v: self._cfg.update_settings({"stage2_window_ms": int(v)})
        )
        self.humanize_spin = self._add_int_row(gl, gen_card, "Humanize Variance", 0, 50, " %")
        self.humanize_spin.valueChanged.connect(
            lambda v: self._cfg.update_settings({"humanize_variance_percent": int(v)})
        )
        dz_row = QHBoxLayout()
        dz_lbl = QLabel("Conditional Stick Deadzone", gen_card)
        dz_lbl.setObjectName("ControlLabel")
        dz_row.addWidget(dz_lbl, 1)
        self.cond_dz_spin = _SafeDoubleSpinBox(gen_card)
        self.cond_dz_spin.setObjectName("ValueBadge")
        self.cond_dz_spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.cond_dz_spin.setRange(0.05, 0.90)
        self.cond_dz_spin.setSingleStep(0.05)
        self.cond_dz_spin.setDecimals(2)
        self.cond_dz_spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.cond_dz_spin.valueChanged.connect(
            lambda v: self._cfg.update_settings({"stick_deadzone": round(float(v), 2)})
        )
        dz_row.addWidget(self.cond_dz_spin)
        gl.addLayout(dz_row)

        mk_row = QHBoxLayout()
        mk_lbl = QLabel("Master Toggle Key", gen_card)
        mk_lbl.setObjectName("ControlLabel")
        mk_row.addWidget(mk_lbl, 1)
        self.master_key_edit = QLineEdit(gen_card)
        self.master_key_edit.setMaximumWidth(140)
        self.master_key_edit.setPlaceholderText("f8 or gamepad_back")
        self.master_key_edit.editingFinished.connect(
            lambda: self._cfg.update_settings({"master_toggle_key": normalize_token(self.master_key_edit.text() or "f8")})
        )
        mk_row.addWidget(self.master_key_edit)
        gl.addLayout(mk_row)

        rk_row = QHBoxLayout()
        rk_lbl = QLabel("Record Hotkey", gen_card)
        rk_lbl.setObjectName("ControlLabel")
        rk_row.addWidget(rk_lbl, 1)
        self.record_key_edit = QLineEdit(gen_card)
        self.record_key_edit.setMaximumWidth(140)
        self.record_key_edit.setPlaceholderText("ctrl, shift, r")
        self.record_key_edit.editingFinished.connect(self._on_record_hotkey_edited)
        rk_row.addWidget(self.record_key_edit)
        gl.addLayout(rk_row)

        snd_row = QHBoxLayout()
        snd_lbl = QLabel("Sound Cues (Toggle Beep)", gen_card)
        snd_lbl.setObjectName("ControlLabel")
        snd_row.addWidget(snd_lbl, 1)
        self.sound_toggle = ToggleSwitch(gen_card)
        self.sound_toggle.toggled.connect(self._on_sound_toggled)
        snd_row.addWidget(self.sound_toggle)
        gl.addLayout(snd_row)

        sup_row = QHBoxLayout()
        sup_text = QVBoxLayout()
        sup_text.setSpacing(1)
        sup_lbl = QLabel("Neutralize Left Stick During Macros", gen_card)
        sup_lbl.setObjectName("ControlLabel")
        sup_sub = QLabel(
            "Zeros virtual Left Stick (0, 0) while a KBM macro runs so Speedflip/Stall work identically to keyboard.",
            gen_card,
        )
        sup_sub.setObjectName("MutedText")
        sup_sub.setWordWrap(True)
        sup_text.addWidget(sup_lbl)
        sup_text.addWidget(sup_sub)
        sup_row.addLayout(sup_text, 1)
        self.suppress_stick_toggle = ToggleSwitch(gen_card)
        self.suppress_stick_toggle.toggled.connect(self._on_suppress_stick_toggled)
        sup_row.addWidget(self.suppress_stick_toggle)
        gl.addLayout(sup_row)

        sw_row = QHBoxLayout()
        sw_text = QVBoxLayout()
        sw_text.setSpacing(1)
        sw_lbl = QLabel("Swallow Macro Hotkey Buttons", gen_card)
        sw_lbl.setObjectName("ControlLabel")
        sw_sub = QLabel(
            "Hides macro-bound gamepad buttons (e.g. RB) from the virtual pad so they don't double-fire in-game.",
            gen_card,
        )
        sw_sub.setObjectName("MutedText")
        sw_sub.setWordWrap(True)
        sw_text.addWidget(sw_lbl)
        sw_text.addWidget(sw_sub)
        sw_row.addLayout(sw_text, 1)
        self.swallow_btns_toggle = ToggleSwitch(gen_card)
        self.swallow_btns_toggle.toggled.connect(self._on_swallow_btns_toggled)
        sw_row.addWidget(self.swallow_btns_toggle)
        gl.addLayout(sw_row)

        layout.addWidget(gen_card)

        # Delay vars card
        self._timings_card = QFrame(container)
        self._timings_card.setObjectName("Card")
        self._timings_layout = QVBoxLayout(self._timings_card)
        self._timings_layout.setContentsMargins(14, 12, 14, 12)
        self._timings_layout.setSpacing(6)
        layout.addWidget(self._timings_card)

        # Config Import / Export / Reset row
        io_row = QHBoxLayout()
        io_row.setSpacing(8)
        imp_btn = QPushButton("Import macros.json", container)
        imp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        imp_btn.clicked.connect(self._on_import_json)
        io_row.addWidget(imp_btn)

        exp_btn = QPushButton("Export macros.json", container)
        exp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        exp_btn.clicked.connect(self._on_export_json)
        io_row.addWidget(exp_btn)

        reset_btn = QPushButton("Reset Defaults", container)
        reset_btn.setObjectName("DangerBtn")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.clicked.connect(self._on_reset_defaults)
        io_row.addWidget(reset_btn)
        layout.addLayout(io_row)
        layout.addStretch(1)

        scroll.setWidget(container)
        return scroll

    def _build_mappings_page(self) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        container.setObjectName("ScrollContent")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(10)

        prof_card = QFrame(container)
        prof_card.setObjectName("Card")
        pl = QHBoxLayout(prof_card)
        pl.setContentsMargins(14, 10, 14, 10)
        pl.setSpacing(8)
        pl.addWidget(_make_section_label("PROFILE", prof_card))
        self.profile_select = QComboBox(prof_card)
        self.profile_select.currentIndexChanged.connect(self._on_mapping_profile_changed)
        pl.addWidget(self.profile_select, 1)
        add_prof_btn = QPushButton("+ Add", prof_card)
        add_prof_btn.setObjectName("CompactBtn")
        add_prof_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_prof_btn.clicked.connect(self._on_add_profile)
        pl.addWidget(add_prof_btn)
        self.del_prof_btn = QPushButton("Del", prof_card)
        self.del_prof_btn.setObjectName("DangerCompactBtn")
        self.del_prof_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.del_prof_btn.setToolTip("Delete selected custom profile")
        self.del_prof_btn.clicked.connect(self._on_delete_profile)
        pl.addWidget(self.del_prof_btn)
        add_bind_btn = QPushButton("+ Key Bind", prof_card)
        add_bind_btn.setObjectName("CompactBtn")
        add_bind_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_bind_btn.clicked.connect(self._on_add_mapping_key)
        pl.addWidget(add_bind_btn)
        layout.addWidget(prof_card)

        card = QFrame(container)
        card.setObjectName("Card")
        self._mappings_layout = QVBoxLayout(card)
        self._mappings_layout.setContentsMargins(14, 12, 14, 12)
        self._mappings_layout.setSpacing(7)
        layout.addWidget(card)
        layout.addStretch(1)

        scroll.setWidget(container)
        return scroll

    def _build_activity_page(self) -> QWidget:
        card = QFrame(self)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_make_section_label("LIVE MACRO ACTIVITY LOG", card))
        head.addStretch(1)

        dr_lbl = QLabel("Dry-Run (Log Only)", card)
        dr_lbl.setObjectName("MutedText")
        head.addWidget(dr_lbl)
        self.dry_run_toggle = ToggleSwitch(card)
        self.dry_run_toggle.setChecked(self._engine.is_dry_run())
        self.dry_run_toggle.toggled.connect(self._on_dry_run_toggled)
        head.addWidget(self.dry_run_toggle)

        clr = QPushButton("Clear", card)
        clr.setObjectName("CompactBtn")
        clr.setCursor(Qt.CursorShape.PointingHandCursor)
        clr.clicked.connect(self._clear_activity)
        head.addWidget(clr)

        exp_log = QPushButton("Export (.txt)", card)
        exp_log.setObjectName("CompactBtn")
        exp_log.setCursor(Qt.CursorShape.PointingHandCursor)
        exp_log.clicked.connect(self._export_activity_log)
        head.addWidget(exp_log)
        layout.addLayout(head)

        self.session_stats_lbl = QLabel("Session: 0 macro runs", card)
        self.session_stats_lbl.setObjectName("MutedText")
        layout.addWidget(self.session_stats_lbl)

        live_row = QHBoxLayout()
        live_row.setSpacing(8)
        live_lbl = QLabel("VIRTUAL KEYS:", card)
        live_lbl.setObjectName("SectionHeader")
        live_row.addWidget(live_lbl)
        self.live_keys_pill = QLabel("Idle", card)
        self.live_keys_pill.setObjectName("StatusPill")
        live_row.addWidget(self.live_keys_pill, 1)
        layout.addLayout(live_row)

        self.activity_list = QListWidget(card)
        self.activity_list.setObjectName("ProfileList")
        layout.addWidget(self.activity_list, 1)
        return card

    def _add_int_row(
        self,
        parent_layout: QVBoxLayout,
        parent_widget: QWidget,
        label: str,
        min_v: int,
        max_v: int,
        suffix: str = "",
    ) -> QSpinBox:
        row = QHBoxLayout()
        lbl = QLabel(label, parent_widget)
        lbl.setObjectName("ControlLabel")
        row.addWidget(lbl, 1)
        spin = _SafeSpinBox(parent_widget)
        spin.setObjectName("ValueBadge")
        spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        spin.setRange(min_v, max_v)
        spin.setSuffix(suffix)
        spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(spin)
        parent_layout.addLayout(row)
        return spin

    # ------------------------------------------------------------------
    # Refresh & Population
    # ------------------------------------------------------------------

    def refresh_all(self) -> None:
        settings = self._cfg.get_settings()
        listening = bool(settings.get("listening", True))
        self._syncing = True
        try:
            self.master_toggle.blockSignals(True)
            self.master_toggle.setChecked(listening)
            self.master_toggle.blockSignals(False)

            self.focus_toggle.blockSignals(True)
            self.focus_toggle.setChecked(bool(settings.get("only_when_rl_focused", False)))
            self.focus_toggle.blockSignals(False)

            self.sound_toggle.blockSignals(True)
            self.sound_toggle.setChecked(bool(settings.get("sound_cues", True)))
            self.sound_toggle.blockSignals(False)

            self.suppress_stick_toggle.blockSignals(True)
            self.suppress_stick_toggle.setChecked(bool(settings.get("suppress_stick_during_macro", True)))
            self.suppress_stick_toggle.blockSignals(False)

            self.swallow_btns_toggle.blockSignals(True)
            self.swallow_btns_toggle.setChecked(bool(settings.get("swallow_macro_buttons", True)))
            self.swallow_btns_toggle.blockSignals(False)

            self.stage2_spin.blockSignals(True)
            self.stage2_spin.setValue(int(settings.get("stage2_window_ms", 100)))
            self.stage2_spin.blockSignals(False)

            self.humanize_spin.blockSignals(True)
            self.humanize_spin.setValue(int(settings.get("humanize_variance_percent", 8)))
            self.humanize_spin.blockSignals(False)

            self.cond_dz_spin.blockSignals(True)
            self.cond_dz_spin.setValue(float(settings.get("stick_deadzone", 0.35)))
            self.cond_dz_spin.blockSignals(False)

            self.master_key_edit.setText(str(settings.get("master_toggle_key", "f8")))
            rk = settings.get("record_hotkey", "")
            self.record_key_edit.setText(",".join(rk) if isinstance(rk, list) else str(rk or ""))
        finally:
            self._syncing = False

        if self._engine.output.is_mock:
            _set_pill_state(self.mode_pill, "MOCK KBM", "warn")
        else:
            _set_pill_state(self.mode_pill, "KBM UINPUT", "ok")

        _set_pill_state(
            self.status_pill,
            "ACTIVE" if listening else "PAUSED",
            "raw" if listening else "warn",
        )

        self._rebuild_library()
        self._rebuild_timings()
        self._rebuild_mappings()

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _rebuild_library(self) -> None:
        saved_scroll = (
            self._library_scroll.verticalScrollBar().value()
            if self._library_scroll is not None
            else 0
        )
        self._clear_layout(self._library_layout)
        self._bind_buttons.clear()
        self._enable_toggles.clear()
        self._macro_cards.clear()
        self._cards_by_id.clear()

        delay_vars = self._cfg.get_delay_vars()
        macros = sorted(
            self._cfg.get_macros(),
            key=lambda m: (0 if m.get("pinned") else 1),
        )
        conflicts = find_hotkey_conflicts(macros)
        for m in macros:
            mid = str(m.get("id", ""))
            name = str(m.get("name", mid))
            mtype = str(m.get("type", "simple")).lower()
            enabled = bool(m.get("enabled", False))
            pinned = bool(m.get("pinned", False))
            hotkey = list(m.get("hotkey") or [])

            card = QFrame()
            card.setObjectName("MacroCard")
            card.setProperty("macro_enabled", "true" if enabled else "false")
            card.setProperty("running", "true" if mid in self._running_macro_ids else "false")
            self._cards_by_id[mid] = card
            card_v = QVBoxLayout(card)
            card_v.setContentsMargins(10, 8, 10, 8)
            card_v.setSpacing(6)

            # Row 1: Toggle + Name + Type/Flag Badges + Hotkey Bind/Clear
            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(7)

            toggle = ToggleSwitch(card)
            toggle.setChecked(enabled)
            toggle.toggled.connect(lambda checked, _id=mid: self._on_macro_toggled(_id, checked))
            top_row.addWidget(toggle)
            self._enable_toggles[mid] = toggle

            pin_btn = QPushButton("★" if pinned else "☆", card)
            pin_btn.setObjectName("SmallIconBtn")
            pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            pin_btn.setToolTip("Pin / Unpin favorite macro to top of Library")
            if pinned:
                pin_btn.setStyleSheet("color: #FFB647; font-size: 13px;")
            pin_btn.clicked.connect(lambda _c=False, _id=mid, _p=pinned: self._on_toggle_pin(_id, not _p))
            top_row.addWidget(pin_btn)

            title = QLabel(name, card)
            title.setObjectName("ControlLabel")
            top_row.addWidget(title)

            if mtype == "staged":
                top_row.addWidget(_make_macro_badge("2-STAGE", "staged", card))
            elif mtype == "conditional":
                top_row.addWidget(_make_macro_badge("COND", "cond", card))
            else:
                top_row.addWidget(_make_macro_badge("SIMPLE", "simple", card))

            if m.get("stage1_repeat_while_held"):
                top_row.addWidget(_make_macro_badge("REP S1", "flag", card))
            if m.get("stage2_repeat_while_held"):
                top_row.addWidget(_make_macro_badge("REP S2", "flag", card))
            if m.get("humanize"):
                top_row.addWidget(_make_macro_badge("HUM", "flag", card))
            if m.get("auto_boost"):
                top_row.addWidget(_make_macro_badge("BOOST", "flag", card))
            if m.get("auto_powerslide"):
                top_row.addWidget(_make_macro_badge("DRIFT", "flag", card))
            try:
                sp_scale = float(m.get("speed_scale", 1.0) or 1.0)
            except (TypeError, ValueError):
                sp_scale = 1.0
            sp_scale = max(0.50, min(2.00, sp_scale))
            if abs(sp_scale - 1.0) >= 0.005:
                top_row.addWidget(_make_macro_badge(f"{sp_scale:.2f}×", "staged", card))
            cd_ms = int(m.get("cooldown_ms", 0) or 0)
            if cd_ms > 0:
                top_row.addWidget(_make_macro_badge(f"CD {cd_ms}ms", "flag", card))
            tmode = str(m.get("trigger_mode", "on_press") or "on_press").lower()
            if tmode == "on_release":
                top_row.addWidget(_make_macro_badge("RELEASE", "staged", card))
            elif tmode == "while_held":
                top_row.addWidget(_make_macro_badge("HOLD", "staged", card))
            if mid in conflicts:
                c_badge = _make_macro_badge("CONFLICT", "warn", card)
                c_badge.setToolTip("Hotkey conflicts with: " + ", ".join(conflicts[mid]))
                top_row.addWidget(c_badge)

            top_row.addStretch(1)

            hk_btn = QPushButton(_format_hotkey(hotkey), card)
            hk_btn.setObjectName("HotkeyBtn")
            hk_btn.setMinimumWidth(82)
            hk_btn.setMaximumWidth(122)
            hk_btn.setProperty("unbound", "true" if not hotkey else "false")
            hk_btn.setProperty("listening", "true" if self._binding_macro_id == mid else "false")
            if self._binding_macro_id == mid:
                hk_btn.setText("Press button...")
            hk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            hk_btn.setToolTip("Click to bind a gamepad button or key (Esc to cancel; Edit for multi-key combos)")
            hk_btn.clicked.connect(lambda _c=False, _id=mid: self._on_bind_clicked(_id))
            top_row.addWidget(hk_btn)
            self._bind_buttons[mid] = hk_btn

            if hotkey:
                clr_btn = QPushButton("×", card)
                clr_btn.setObjectName("SmallIconBtn")
                clr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                clr_btn.setToolTip("Clear hotkey")
                clr_btn.clicked.connect(lambda _c=False, _id=mid: self._on_clear_hotkey(_id))
                top_row.addWidget(clr_btn)

            card_v.addLayout(top_row)

            # Row 2: Step/Duration Summary + Action Buttons (always 100% visible, zero clipping)
            bot_row = QHBoxLayout()
            bot_row.setContentsMargins(42, 0, 0, 0)
            bot_row.setSpacing(4)

            if mtype == "staged":
                s1 = m.get("stage1") or []
                s2 = m.get("stage2") or []
                ms1 = _calc_steps_ms(s1, delay_vars) / sp_scale
                ms2 = _calc_steps_ms(s2, delay_vars) / sp_scale
                summary = f"S1: {len(s1)}·{ms1:.0f}ms | S2: {len(s2)}·{ms2:.0f}ms"
            elif mtype == "conditional":
                summary = f"L: {m.get('left', '?')} · R: {m.get('right', '?')}"
            else:
                s1 = m.get("stage1") or []
                ms1 = _calc_steps_ms(s1, delay_vars) / sp_scale
                summary = f"{len(s1)} steps · {ms1:.0f} ms"

            meta = QLabel(summary, card)
            meta.setObjectName("MutedText")
            bot_row.addWidget(meta, 1)

            _compact_pad = "padding: 3px 7px; font-size: 11px;"
            edit_btn = QPushButton("Edit", card)
            edit_btn.setObjectName("CompactBtn")
            edit_btn.setStyleSheet(_compact_pad)
            edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            edit_btn.clicked.connect(lambda _c=False, _id=mid: self._on_edit_macro(_id))
            bot_row.addWidget(edit_btn)

            dup_btn = QPushButton("Dup", card)
            dup_btn.setObjectName("CompactBtn")
            dup_btn.setStyleSheet(_compact_pad)
            dup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            dup_btn.setToolTip("Duplicate macro")
            dup_btn.clicked.connect(lambda _c=False, _id=mid: self._on_duplicate_macro(_id))
            bot_row.addWidget(dup_btn)

            share_btn = QPushButton("Share", card)
            share_btn.setObjectName("CompactBtn")
            share_btn.setStyleSheet(_compact_pad)
            share_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            share_btn.setToolTip("Export this single macro as a shareable .json file")
            share_btn.clicked.connect(lambda _c=False, _id=mid: self._on_share_macro(_id))
            bot_row.addWidget(share_btn)

            test_btn = QPushButton("Test", card)
            test_btn.setObjectName("CompactBtn")
            test_btn.setStyleSheet(_compact_pad)
            test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            test_btn.setToolTip("Run macro once to test")
            test_btn.clicked.connect(lambda _c=False, _id=mid: self._engine.trigger_macro_test(_id))
            bot_row.addWidget(test_btn)

            del_btn = QPushButton("Del", card)
            del_btn.setObjectName("DangerCompactBtn")
            del_btn.setStyleSheet(_compact_pad)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.clicked.connect(lambda _c=False, _id=mid, _n=name: self._on_delete_macro(_id, _n))
            bot_row.addWidget(del_btn)

            card_v.addLayout(bot_row)

            self._library_layout.addWidget(card)
            self._macro_cards.append(
                {
                    "id": mid,
                    "name_lower": name.lower(),
                    "id_lower": mid.lower(),
                    "type": mtype,
                    "enabled": enabled,
                    "pinned": pinned,
                    "hotkey": hotkey,
                    "card": card,
                    "meta_lbl": meta,
                }
            )

        self._empty_library_lbl = QLabel("No macros match the current filter.", self)
        self._empty_library_lbl.setObjectName("MutedText")
        self._empty_library_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_library_lbl.setVisible(False)
        self._library_layout.addWidget(self._empty_library_lbl)

        self._library_layout.addStretch(1)
        self._apply_library_filter()
        if self._library_scroll is not None and saved_scroll > 0:
            sb = self._library_scroll.verticalScrollBar()
            QTimer.singleShot(0, lambda v=saved_scroll: sb.setValue(min(v, sb.maximum())))

    def _on_toggle_pin(self, macro_id: str, pinned: bool) -> None:
        self._cfg.update_macro(macro_id, {"pinned": bool(pinned)})
        self._rebuild_library()

    def _apply_library_filter(self) -> None:
        """Instantly filter visible macro cards without tearing down/rebuilding widgets."""
        shown = 0
        q = self._search_text
        mode = self._filter_mode
        for entry in self._macro_cards:
            vis = True
            if mode == "pinned" and not entry.get("pinned", False):
                vis = False
            elif mode == "enabled" and not entry["enabled"]:
                vis = False
            elif mode in ("simple", "staged", "conditional") and entry["type"] != mode:
                vis = False
            elif q and (q not in entry["name_lower"] and q not in entry["id_lower"]):
                vis = False
            entry["card"].setVisible(vis)
            if vis:
                shown += 1
        if self._empty_library_lbl is not None:
            self._empty_library_lbl.setVisible(shown == 0)

    def _rebuild_timings(self) -> None:
        self._clear_layout(self._timings_layout)
        self._delay_spins.clear()

        hdr = QHBoxLayout()
        hdr.addWidget(_make_section_label("MACRO DELAY VARIABLES (EXACT MS)", self._timings_card))
        hdr.addStretch(1)
        add_var_btn = QPushButton("+ Add Var", self._timings_card)
        add_var_btn.setObjectName("CompactBtn")
        add_var_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_var_btn.clicked.connect(self._on_add_delay_var)
        hdr.addWidget(add_var_btn)
        self._timings_layout.addLayout(hdr)

        delay_vars = self._cfg.get_delay_vars()
        for key, val in delay_vars.items():
            row = QHBoxLayout()
            lbl = QLabel(key, self._timings_card)
            lbl.setObjectName("ControlLabel")
            row.addWidget(lbl, 1)

            spin = _SafeSpinBox(self._timings_card)
            spin.setObjectName("ValueBadge")
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            spin.setRange(0, 5000)
            spin.setSuffix(" ms")
            spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            spin.setValue(int(round(float(val))))
            spin.valueChanged.connect(lambda v, k=key: self._on_delay_var_changed(k, int(v)))
            row.addWidget(spin)
            self._delay_spins[key] = spin

            del_v = QPushButton("×", self._timings_card)
            del_v.setObjectName("SmallIconBtn")
            del_v.setCursor(Qt.CursorShape.PointingHandCursor)
            del_v.setToolTip(f"Delete timing variable '{key}'")
            del_v.clicked.connect(lambda _c=False, k=key: self._on_delete_delay_var(k))
            row.addWidget(del_v)

            self._timings_layout.addLayout(row)

    def _rebuild_mappings(self) -> None:
        profiles = self._cfg.get_profiles()
        self.profile_select.blockSignals(True)
        self.profile_select.clear()
        for p in profiles:
            pid = str(p.get("id", ""))
            self.profile_select.addItem(str(p.get("name", pid)), pid)
        sel_idx = self.profile_select.findData(self._selected_profile_id)
        if sel_idx < 0 and profiles:
            sel_idx = 0
            self._selected_profile_id = str(profiles[0].get("id", "rocket_league"))
        if sel_idx >= 0:
            self.profile_select.setCurrentIndex(sel_idx)
        self.profile_select.blockSignals(False)

        if hasattr(self, "del_prof_btn"):
            self.del_prof_btn.setEnabled(self._selected_profile_id not in ("global", "rocket_league"))

        self._clear_layout(self._mappings_layout)
        self._mapping_edits.clear()
        parent_w = self._mappings_layout.parentWidget()
        self._mappings_layout.addWidget(_make_section_label("KBM KEY MAPPINGS", parent_w))

        cur_prof = next((p for p in profiles if p.get("id") == self._selected_profile_id), None)
        mappings = dict((cur_prof or {}).get("mappings") or {})
        if not mappings:
            empty = QLabel("No key mappings in this profile yet. Click '+ Key Bind' to add one.", parent_w)
            empty.setObjectName("MutedText")
            self._mappings_layout.addWidget(empty)
        else:
            for action, key_tok in mappings.items():
                row = QHBoxLayout()
                lbl = QLabel(action, parent_w)
                lbl.setObjectName("ControlLabel")
                row.addWidget(lbl, 1)
                edit = QLineEdit(str(key_tok), parent_w)
                edit.setMaximumWidth(140)
                edit.editingFinished.connect(
                    lambda a=action, e=edit: self._on_mapping_edited(a, e.text())
                )
                row.addWidget(edit)

                del_k = QPushButton("×", parent_w)
                del_k.setObjectName("SmallIconBtn")
                del_k.setCursor(Qt.CursorShape.PointingHandCursor)
                del_k.setToolTip(f"Remove mapping '{action}'")
                del_k.clicked.connect(lambda _c=False, a=action: self._on_delete_mapping_key(a))
                row.addWidget(del_k)

                self._mappings_layout.addLayout(row)
                self._mapping_edits[action] = edit

        hint = QLabel(
            "Tokens match Rocket League KBM binds (e.g. comma, period, w, s, a, d, q, e, shift, space).",
            parent_w,
        )
        hint.setObjectName("MutedText")
        hint.setWordWrap(True)
        self._mappings_layout.addWidget(hint)

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_sub_tab_changed(self, key: str) -> None:
        order = {"library": 0, "timings": 1, "mappings": 2, "activity": 3}
        self.sub_stack.setCurrentIndex(order.get(key, 0))
        if key == "library" and self._timings_dirty:
            self._timings_dirty = False
            self._rebuild_library()

    def _on_filter_changed(self, key: str) -> None:
        self._filter_mode = key
        self._apply_library_filter()

    def _on_search_changed(self, text: str) -> None:
        self._search_text = text.strip().lower()
        self._apply_library_filter()

    def _on_delay_var_changed(self, key: str, value: int) -> None:
        self._cfg.set_delay_var(key, value)
        self._timings_dirty = True

    def _on_record_hotkey_edited(self) -> None:
        raw = self.record_key_edit.text().strip()
        tokens = [normalize_token(t) for t in raw.split(",") if t.strip()] if raw else []
        tokens = [t for t in tokens if t]
        self._cfg.update_settings({"record_hotkey": tokens})

    def _on_record_step(self, count: int) -> None:
        if self._engine.is_recording():
            self.record_btn.setText(f"Stop Rec ● ({count})")

    def _on_master_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._engine.set_listening(bool(checked), play_sound=False)
        _set_pill_state(
            self.status_pill,
            "ACTIVE" if checked else "PAUSED",
            "raw" if checked else "warn",
        )

    def _on_focus_only_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._cfg.update_settings({"only_when_rl_focused": bool(checked)})

    def _on_sound_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._cfg.update_settings({"sound_cues": bool(checked)})

    def _on_suppress_stick_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._cfg.update_settings({"suppress_stick_during_macro": bool(checked)})

    def _on_swallow_btns_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._cfg.update_settings({"swallow_macro_buttons": bool(checked)})

    def _on_external_state_change(self, listening: bool) -> None:
        self._syncing = True
        try:
            self.master_toggle.blockSignals(True)
            self.master_toggle.setChecked(listening)
            self.master_toggle.blockSignals(False)
        finally:
            self._syncing = False
        _set_pill_state(
            self.status_pill,
            "ACTIVE" if listening else "PAUSED",
            "raw" if listening else "warn",
        )

    def _on_macro_toggled(self, macro_id: str, enabled: bool) -> None:
        self._cfg.toggle_macro(macro_id, enabled=bool(enabled))
        has_hk = False
        for entry in self._macro_cards:
            if entry["id"] == macro_id:
                entry["enabled"] = bool(enabled)
                has_hk = bool(entry["hotkey"])
                card = entry["card"]
                card.setProperty("macro_enabled", "true" if enabled else "false")
                card.style().unpolish(card)
                card.style().polish(card)
                break
        if has_hk:
            QTimer.singleShot(0, self._rebuild_library)
        elif self._filter_mode == "enabled":
            self._apply_library_filter()

    def _on_new_macro(self) -> None:
        dlg = MacroEditorDialog(self._cfg, existing=None, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_macro:
            self._cfg.add_macro(dlg.result_macro)
            self._rebuild_library()

    def _on_edit_macro(self, macro_id: str) -> None:
        existing = self._cfg.get_macro(macro_id)
        if not existing:
            return
        dlg = MacroEditorDialog(self._cfg, existing=existing, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_macro:
            payload = dict(dlg.result_macro)
            payload.pop("id", None)
            self._cfg.update_macro(macro_id, payload)
            self._rebuild_library()

    def _on_duplicate_macro(self, macro_id: str) -> None:
        existing = self._cfg.get_macro(macro_id)
        if not existing:
            return
        clone = json.loads(json.dumps(existing))
        clone["id"] = f"{macro_id}_copy"
        clone["name"] = f"{existing.get('name', macro_id)} (Copy)"
        clone["enabled"] = False
        clone["hotkey"] = []
        self._cfg.add_macro(clone)
        self._rebuild_library()

    def _on_delete_macro(self, macro_id: str, name: str) -> None:
        ans = QMessageBox.question(
            self,
            "Delete Macro",
            f"Delete macro '{name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._cfg.delete_macro(macro_id)
        self._rebuild_library()

    def _on_toggle_recording(self) -> None:
        if self._engine.is_recording():
            self._engine.stop_recording()
            self.record_btn.setText("Record")
        else:
            self._engine.start_recording()
            self.record_btn.setText("Stop Rec ●")

    def _on_record_result(self, payload: dict) -> None:
        self.record_btn.setText("Record")
        steps = list(payload.get("steps") or [])
        if not steps:
            return
        dlg = MacroEditorDialog(self._cfg, existing=None, initial_steps=steps, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_macro:
            self._cfg.add_macro(dlg.result_macro)
            self._rebuild_library()

    def _on_bind_clicked(self, macro_id: str) -> None:
        prev_id = self._binding_macro_id
        if prev_id == macro_id:
            self._binding_macro_id = None
            self._engine.cancel_capture()
            self._rebuild_library()
            return
        if prev_id is not None:
            prev_btn = self._bind_buttons.get(prev_id)
            prev_entry = next((e for e in self._macro_cards if e["id"] == prev_id), None)
            if prev_btn is not None and prev_entry is not None:
                prev_btn.setText(_format_hotkey(prev_entry["hotkey"]))
                _set_btn_prop(prev_btn, "listening", "false")
        self._binding_macro_id = macro_id
        btn = self._bind_buttons.get(macro_id)
        if btn is not None:
            btn.setText("Press button...")
            _set_btn_prop(btn, "listening", "true")
        self._engine.start_capture(macro_id, allow_combo=True)

    def _on_clear_hotkey(self, macro_id: str) -> None:
        if self._binding_macro_id == macro_id:
            self._binding_macro_id = None
            self._engine.cancel_capture()
        self._cfg.update_macro(macro_id, {"hotkey": []})
        self._rebuild_library()

    def _on_capture_result(self, target: str, tokens: list) -> None:
        if target == "profile_cycle_hotkey":
            self.profile_cycle_hotkey_captured.emit([normalize_token(t) for t in tokens])
            return
        self._binding_macro_id = None
        if target and tokens:
            self._cfg.update_macro(target, {"hotkey": [normalize_token(t) for t in tokens]})
        self._rebuild_library()

    def _on_capture_cancelled(self, target: str) -> None:
        if target == "profile_cycle_hotkey":
            self.profile_cycle_capture_cancelled.emit()
            return
        self._binding_macro_id = None
        self._rebuild_library()

    def _on_add_delay_var(self) -> None:
        name, ok = QInputDialog.getText(self, "New Timing Variable", "Variable name (e.g. my_delay_ms):")
        if not ok or not name.strip():
            return
        key = _slugify_id(name)
        self._cfg.set_delay_var(key, 50)
        self._rebuild_timings()

    def _on_delete_delay_var(self, key: str) -> None:
        self._cfg.delete_delay_var(key)
        self._rebuild_timings()

    def _on_mapping_profile_changed(self, _idx: int) -> None:
        pid = self.profile_select.currentData()
        if pid:
            self._selected_profile_id = str(pid)
            self._rebuild_mappings()

    def _on_add_profile(self) -> None:
        name, ok = QInputDialog.getText(self, "New Macro Profile", "Profile name:")
        if not ok or not name.strip():
            return
        prof = self._cfg.add_profile({"name": name.strip(), "exes": [], "mappings": {}})
        self._selected_profile_id = str(prof.get("id", self._selected_profile_id))
        self._rebuild_mappings()

    def _on_delete_profile(self) -> None:
        if self._selected_profile_id in ("global", "rocket_league"):
            return
        ans = QMessageBox.question(
            self,
            "Delete Macro Profile",
            f"Delete macro profile '{self._selected_profile_id}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._cfg.delete_profile(self._selected_profile_id):
            self._selected_profile_id = "rocket_league"
            self._rebuild_mappings()

    def _on_delete_mapping_key(self, action: str) -> None:
        profiles = self._cfg.get_profiles()
        prof = next((p for p in profiles if p.get("id") == self._selected_profile_id), None)
        if not prof:
            return
        mappings = dict(prof.get("mappings") or {})
        if action in mappings:
            del mappings[action]
            self._cfg.update_profile(self._selected_profile_id, {"mappings": mappings})
            self._rebuild_mappings()

    def _on_add_mapping_key(self) -> None:
        action, ok = QInputDialog.getText(self, "New Key Binding", "Action name (e.g. air_roll_right):")
        if not ok or not action.strip():
            return
        key_tok, ok2 = QInputDialog.getText(self, "Key Token", f"Keyboard key token for '{action.strip()}':")
        if not ok2 or not key_tok.strip():
            return
        self._on_mapping_edited(_slugify_id(action), key_tok)
        self._rebuild_mappings()

    def _on_mapping_edited(self, action: str, raw_key: str) -> None:
        tok = normalize_token(raw_key)
        if not tok:
            return
        profiles = self._cfg.get_profiles()
        prof = next((p for p in profiles if p.get("id") == self._selected_profile_id), None)
        if not prof:
            return
        mappings = dict(prof.get("mappings") or {})
        mappings[action] = tok
        self._cfg.update_profile(self._selected_profile_id, {"mappings": mappings})

    def _on_import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import macros.json", "", "JSON Files (*.json)")
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            self._cfg.import_config(raw)
            self.refresh_all()
        except Exception as exc:
            QMessageBox.critical(self, "Import Failed", f"Could not import JSON:\n{exc}")

    def _on_export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export macros.json", "macros.json", "JSON Files (*.json)")
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(self._cfg.snapshot(), indent=2), encoding="utf-8")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", f"Could not export JSON:\n{exc}")

    def _on_reset_defaults(self) -> None:
        ans = QMessageBox.question(
            self,
            "Reset Macro Defaults",
            "Reset all macros, hotkeys, timings, and key mappings back to the built-in defaults?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._cfg.reset_to_defaults()
        self.refresh_all()

    def _append_activity_item(self, entry: dict) -> None:
        ts = entry.get("timestamp", "")
        msg = entry.get("message", "")
        detail = entry.get("detail", "")
        text = f"[{ts}]  {msg}" + (f"  ({detail})" if detail else "")
        self.activity_list.insertItem(0, QListWidgetItem(text))
        while self.activity_list.count() > 120:
            self.activity_list.takeItem(self.activity_list.count() - 1)
        if entry.get("kind") == "macro" and msg.startswith("Ran "):
            mname = msg[4:].split(" (Stage", 1)[0].strip()
            if mname:
                self._session_counts[mname] = self._session_counts.get(mname, 0) + 1
                self._update_session_stats_label()

    def _update_session_stats_label(self) -> None:
        if not hasattr(self, "session_stats_lbl"):
            return
        total = sum(self._session_counts.values())
        if total == 0:
            self.session_stats_lbl.setText("Session: 0 macro runs")
            return
        top_name, top_cnt = max(self._session_counts.items(), key=lambda kv: kv[1])
        self.session_stats_lbl.setText(f"Session: {total} runs  ·  Top: {top_name} ({top_cnt})")

    def _clear_activity(self) -> None:
        self._engine.clear_activity()
        self.activity_list.clear()
        self._session_counts.clear()
        self._update_session_stats_label()

    def _export_activity_log(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Activity Log", "hybristick-activity.txt", "Text Files (*.txt)")
        if not path:
            return
        lines = [self.activity_list.item(i).text() for i in range(self.activity_list.count())]
        try:
            Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))

    def _on_dry_run_toggled(self, checked: bool) -> None:
        self._engine.set_dry_run(bool(checked))

    def _on_virtual_keys_changed(self, keys: list, dry_run: bool) -> None:
        if not hasattr(self, "live_keys_pill"):
            return
        if keys:
            prefix = "[DRY-RUN] " if dry_run else ""
            text = prefix + "  +  ".join(display_label(str(k)) for k in keys)
            _set_pill_state(self.live_keys_pill, text, "warn" if dry_run else "ok")
        else:
            _set_pill_state(
                self.live_keys_pill,
                "DRY-RUN Idle (no keys sent)" if dry_run else "Idle",
                "warn" if dry_run else "",
            )

    def _on_share_macro(self, macro_id: str) -> None:
        macro = self._cfg.get_macro(macro_id)
        if not macro:
            return
        all_vars = self._cfg.get_delay_vars()
        ref_vars: dict[str, Any] = {}
        for stage_key in ("stage1", "stage2"):
            for step in macro.get(stage_key) or []:
                if step.get("type") == "delay_var":
                    vn = str(step.get("var", ""))
                    if vn in all_vars:
                        ref_vars[vn] = all_vars[vn]
        payload = {"hybristick_macro_share": 1, "macro": macro, "delay_vars": ref_vars}
        default_name = f"{_slugify_id(str(macro.get('name', macro_id)))}.json"
        path, _ = QFileDialog.getSaveFileName(self, "Share Macro JSON", default_name, "JSON Files (*.json)")
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except Exception as exc:
            QMessageBox.warning(self, "Share Failed", str(exc))

    def _on_import_single_macro(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Shared Macro JSON", "", "JSON Files (*.json)")
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Invalid macro JSON file.")
            macro = dict(raw["macro"]) if "macro" in raw and isinstance(raw["macro"], dict) else dict(raw)
            if "name" not in macro:
                raise ValueError("Missing macro 'name' field.")
            base_id = str(macro.get("id") or _slugify_id(str(macro["name"])))
            new_id = base_id
            idx = 2
            while self._cfg.get_macro(new_id) is not None:
                new_id = f"{base_id}_{idx}"
                idx += 1
            macro["id"] = new_id
            if isinstance(raw.get("delay_vars"), dict):
                existing_vars = self._cfg.get_delay_vars()
                for k, v in raw["delay_vars"].items():
                    if k not in existing_vars:
                        self._cfg.set_delay_var(str(k), int(round(float(v))))
            self._cfg.add_macro(macro)
            self.refresh_all()
        except Exception as exc:
            QMessageBox.warning(self, "Import Macro Failed", str(exc))

    def bulk_disable_all(self) -> None:
        for m in self._cfg.get_macros():
            if m.get("enabled"):
                self._cfg.update_macro(str(m["id"]), {"enabled": False})
        self._rebuild_library()

    def bulk_enable_bound(self) -> None:
        for m in self._cfg.get_macros():
            has_hk = bool(m.get("hotkey"))
            if bool(m.get("enabled")) != has_hk:
                self._cfg.update_macro(str(m["id"]), {"enabled": has_hk})
        self._rebuild_library()
