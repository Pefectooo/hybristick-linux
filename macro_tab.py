"""Native PyQt6 Macros tab widget for HybriStick Linux (all-in-one Game Macro Assistant)."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from macros.config import ConfigManager as MacroConfigManager
from macros.engine import MacroEngine
from macros.keymaps import display_label, normalize_token
from widgets import SegmentedControl, ToggleSwitch


def _make_section_label(text: str, parent: QWidget | None = None) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setObjectName("SectionHeader")
    return lbl


def _set_pill_state(pill: QLabel, text: str, state: str) -> None:
    pill.setText(text)
    pill.setProperty("state", state)
    pill.style().unpolish(pill)
    pill.style().polish(pill)


def _format_hotkey(tokens: list[str]) -> str:
    if not tokens:
        return "Unbound"
    return " + ".join(display_label(str(t)) for t in tokens if t)


class MacroTabWidget(QWidget):
    """All-in-one Rocket League KBM Macro control panel styled to match HybriStick Linux."""

    _capture_result_sig = pyqtSignal(str, list)
    _capture_cancelled_sig = pyqtSignal(str)
    _state_changed_sig = pyqtSignal(bool)
    _activity_sig = pyqtSignal(dict)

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
        self._delay_spins: dict[str, QSpinBox] = {}
        self._mapping_edits: dict[str, QLineEdit] = {}
        self._syncing = False

        self._capture_result_sig.connect(self._on_capture_result)
        self._capture_cancelled_sig.connect(self._on_capture_cancelled)
        self._state_changed_sig.connect(self._on_external_state_change)
        self._activity_sig.connect(self._append_activity_item)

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
        elif event_type == "state_changed":
            self._state_changed_sig.emit(bool(payload.get("listening", True)))
        elif event_type == "activity":
            self._activity_sig.emit(dict(payload))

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
        ctrl_row.setSpacing(10)
        en_lbl = QLabel("Enable Macros", head_card)
        en_lbl.setObjectName("ControlLabel")
        ctrl_row.addWidget(en_lbl)

        self.master_toggle = ToggleSwitch(head_card)
        self.master_toggle.toggled.connect(self._on_master_toggled)
        ctrl_row.addWidget(self.master_toggle)

        ctrl_row.addSpacing(8)
        self.focus_lbl = QLabel("RL Focus Only", head_card)
        self.focus_lbl.setObjectName("MutedText")
        ctrl_row.addWidget(self.focus_lbl)
        self.focus_toggle = ToggleSwitch(head_card)
        self.focus_toggle.toggled.connect(self._on_focus_only_toggled)
        ctrl_row.addWidget(self.focus_toggle)

        ctrl_row.addStretch(1)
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
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        container.setObjectName("ScrollContent")
        self._library_layout = QVBoxLayout(container)
        self._library_layout.setContentsMargins(0, 0, 2, 0)
        self._library_layout.setSpacing(6)
        scroll.setWidget(container)
        return scroll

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
        gl.addWidget(_make_section_label("ENGINE SETTINGS", gen_card))

        self.stage2_spin = self._add_int_row(gl, gen_card, "Stage 2 Window", 20, 2000, " ms")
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
        self.cond_dz_spin = QDoubleSpinBox(gen_card)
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
        layout.addWidget(gen_card)

        # Delay vars card
        self._timings_card = QFrame(container)
        self._timings_card.setObjectName("Card")
        self._timings_layout = QVBoxLayout(self._timings_card)
        self._timings_layout.setContentsMargins(14, 12, 14, 12)
        self._timings_layout.setSpacing(6)
        layout.addWidget(self._timings_card)

        reset_btn = QPushButton("Reset Macro Defaults (Exact Zip Timings)", container)
        reset_btn.setObjectName("DangerBtn")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.clicked.connect(self._on_reset_defaults)
        layout.addWidget(reset_btn)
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
        head.addWidget(_make_section_label("LIVE MACRO ACTIVITY LOG", card))
        head.addStretch(1)
        clr = QPushButton("Clear", card)
        clr.setCursor(Qt.CursorShape.PointingHandCursor)
        clr.clicked.connect(self._clear_activity)
        head.addWidget(clr)
        layout.addLayout(head)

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
        spin = QSpinBox(parent_widget)
        spin.setObjectName("ValueBadge")
        spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        spin.setRange(min_v, max_v)
        spin.setSuffix(suffix)
        spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        spin.setStyleSheet(
            "font-family: 'JetBrains Mono', monospace; font-size: 11px; font-weight: 700; "
            "background: #0D0F15; border: 1px solid #252A3A; border-radius: 6px; "
            "color: #00E5FF; padding: 2px 6px; min-width: 72px;"
        )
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

            self.stage2_spin.blockSignals(True)
            self.stage2_spin.setValue(int(settings.get("stage2_window_ms", 100)))
            self.stage2_spin.blockSignals(False)

            self.humanize_spin.blockSignals(True)
            self.humanize_spin.setValue(int(settings.get("humanize_variance_percent", 8)))
            self.humanize_spin.blockSignals(False)

            self.cond_dz_spin.blockSignals(True)
            self.cond_dz_spin.setValue(float(settings.get("stick_deadzone", 0.35)))
            self.cond_dz_spin.blockSignals(False)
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
        self._clear_layout(self._library_layout)
        self._bind_buttons.clear()
        self._enable_toggles.clear()

        macros = self._cfg.get_macros()
        for m in macros:
            mid = str(m.get("id", ""))
            name = str(m.get("name", mid))
            mtype = str(m.get("type", "simple")).upper()
            enabled = bool(m.get("enabled", False))
            hotkey = list(m.get("hotkey") or [])
            repeat = bool(m.get("stage1_repeat_while_held", False) or m.get("stage2_repeat_while_held", False))

            card = QFrame()
            card.setObjectName("Card")
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 8, 12, 8)
            row.setSpacing(8)

            toggle = ToggleSwitch(card)
            toggle.setChecked(enabled)
            toggle.toggled.connect(lambda checked, _id=mid: self._on_macro_toggled(_id, checked))
            row.addWidget(toggle)
            self._enable_toggles[mid] = toggle

            info = QVBoxLayout()
            info.setSpacing(1)
            title = QLabel(name, card)
            title.setObjectName("ControlLabel")
            info.addWidget(title)

            meta_parts = [mtype]
            if repeat:
                meta_parts.append("REPEAT")
            if m.get("humanize"):
                meta_parts.append("HUMANIZE")
            meta = QLabel(" · ".join(meta_parts), card)
            meta.setObjectName("MutedText")
            info.addWidget(meta)
            row.addLayout(info, 1)

            hk_btn = QPushButton(_format_hotkey(hotkey), card)
            hk_btn.setMinimumWidth(115)
            hk_btn.setMaximumWidth(155)
            hk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            hk_btn.setToolTip("Click to bind a gamepad button or hotkey")
            hk_btn.clicked.connect(lambda _c=False, _id=mid: self._on_bind_clicked(_id))
            row.addWidget(hk_btn)
            self._bind_buttons[mid] = hk_btn

            if hotkey:
                clr_btn = QPushButton("×", card)
                clr_btn.setObjectName("IconBtn")
                clr_btn.setToolTip("Clear hotkey")
                clr_btn.clicked.connect(lambda _c=False, _id=mid: self._on_clear_hotkey(_id))
                row.addWidget(clr_btn)

            test_btn = QPushButton("Test", card)
            test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            test_btn.clicked.connect(lambda _c=False, _id=mid: self._engine.trigger_macro_test(_id))
            row.addWidget(test_btn)

            self._library_layout.addWidget(card)

        self._library_layout.addStretch(1)

    def _rebuild_timings(self) -> None:
        self._clear_layout(self._timings_layout)
        self._delay_spins.clear()
        self._timings_layout.addWidget(
            _make_section_label("MACRO DELAY VARIABLES (EXACT MS)", self._timings_card)
        )
        delay_vars = self._cfg.get_delay_vars()
        for key, val in delay_vars.items():
            spin = self._add_int_row(self._timings_layout, self._timings_card, key, 0, 5000, " ms")
            spin.setValue(int(round(float(val))))
            spin.valueChanged.connect(lambda v, k=key: self._cfg.set_delay_var(k, int(v)))
            self._delay_spins[key] = spin

    def _rebuild_mappings(self) -> None:
        self._clear_layout(self._mappings_layout)
        self._mapping_edits.clear()
        self._mappings_layout.addWidget(
            _make_section_label("ROCKET LEAGUE KBM KEY MAPPINGS", self._mappings_layout.parentWidget())
        )
        profiles = self._cfg.get_profiles()
        rl_prof = next((p for p in profiles if p.get("id") == "rocket_league"), None)
        mappings = dict((rl_prof or {}).get("mappings") or {})
        for action, key_tok in mappings.items():
            row = QHBoxLayout()
            lbl = QLabel(action, self._mappings_layout.parentWidget())
            lbl.setObjectName("ControlLabel")
            row.addWidget(lbl, 1)
            edit = QLineEdit(str(key_tok), self._mappings_layout.parentWidget())
            edit.setMaximumWidth(140)
            edit.editingFinished.connect(
                lambda a=action, e=edit: self._on_mapping_edited(a, e.text())
            )
            row.addWidget(edit)
            self._mappings_layout.addLayout(row)
            self._mapping_edits[action] = edit

        hint = QLabel(
            "Tokens match Rocket League KBM binds (e.g. comma, period, w, s, a, d, q, e, shift, space).",
            self._mappings_layout.parentWidget(),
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

    def _on_bind_clicked(self, macro_id: str) -> None:
        if self._binding_macro_id == macro_id:
            self._binding_macro_id = None
            self._engine.cancel_capture()
            self._rebuild_library()
            return
        self._binding_macro_id = macro_id
        btn = self._bind_buttons.get(macro_id)
        if btn is not None:
            btn.setText("Press button...")
        self._engine.start_capture(macro_id, allow_combo=False)

    def _on_clear_hotkey(self, macro_id: str) -> None:
        self._cfg.update_macro(macro_id, {"hotkey": []})
        self._rebuild_library()

    def _on_capture_result(self, target: str, tokens: list) -> None:
        self._binding_macro_id = None
        if target and tokens:
            self._cfg.update_macro(target, {"hotkey": [normalize_token(t) for t in tokens]})
        self._rebuild_library()

    def _on_capture_cancelled(self, _target: str) -> None:
        self._binding_macro_id = None
        self._rebuild_library()

    def _on_mapping_edited(self, action: str, raw_key: str) -> None:
        tok = normalize_token(raw_key)
        if not tok:
            return
        profiles = self._cfg.get_profiles()
        rl_prof = next((p for p in profiles if p.get("id") == "rocket_league"), None)
        if not rl_prof:
            return
        mappings = dict(rl_prof.get("mappings") or {})
        mappings[action] = tok
        self._cfg.update_profile("rocket_league", {"mappings": mappings})

    def _on_reset_defaults(self) -> None:
        ans = QMessageBox.question(
            self,
            "Reset Macro Defaults",
            "Reset all macros, hotkeys, timings, and key mappings back to the exact defaults from game-macro-assistant-linux?",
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

    def _clear_activity(self) -> None:
        self._engine.clear_activity()
        self.activity_list.clear()
