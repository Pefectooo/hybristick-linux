"""Main PyQt6 desktop window and system tray integration for HybriStick Linux."""

from __future__ import annotations

from dataclasses import replace
import json
import math
import os
from pathlib import Path
import threading
import urllib.request

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QCloseEvent, QHideEvent, QKeyEvent, QKeySequence, QShortcut, QShowEvent
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QSystemTrayIcon,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from input_worker import (
    GamepadInfo,
    InputWorker,
    VIRTUAL_BUTTON_CODES,
    button_code_name,
    list_gamepads,
    BTN_DISABLED,
    VIRTUAL_IDENTITIES,
    read_controller_battery,
)
from v3_dialogs import (
    CalibrationWizardDialog,
    CustomHudSkinDialog,
    FlipCancelTrainerDialog,
    HealthReportDialog,
    InputReplayDialog,
    ProfileDiffDialog,
)
from v3_services import (
    NATIVE_GAMEPAD_MACROS,
    ObsOverlayServer,
    RemoteControlServer,
    sync_controller_lightbar,
)
from dialogs import (
    CommandPaletteDialog,
    HealthDoctorDialog,
    ReleaseUpdatesDialog,
    ShortcutsDialog,
    SpeedflipReadinessDialog,
)
from hud_overlay import (
    FreeplayHudWindow,
    HUD_LAYOUTS,
    HUD_STYLES,
    RadialProfileWheelWindow,
    StatusPillHudWindow,
    ensure_kde_hud_always_on_top_rule,
)
from v3_1_dialogs import (
    CadenceTrainerDialog,
    HudButtonColorsDialog,
    LaunchOptionsHelperDialog,
    PresetBrowserDialog,
    SessionHistoryDialog,
    SpeedflipAnalyzerDialog,
)
from v3_1_services import (
    SessionHistoryStore,
    clamp_rect_to_screens,
    export_profile_to_gist,
    get_app_logger,
    import_profile_from_gist,
    send_desktop_notification,
)
from macros.config import sync_autostart_entry
from macros.keymaps import display_label as macro_display_label
from macros.window_detect import ActiveProfileDetector, match_window_pattern
from math_engine import (
    ButtonChordConfig,
    DEFAULT_CURVE_POINTS,
    ModeShiftConfig,
    PipelineConfig,
    StallSuppressorConfig,
    StickConfig,
    StickProcessor,
    TriggerConfig,
    build_curve_lut,
    compute_post_deadzone_magnitude,
    eval_curve_lut,
)
from profiles import (
    Profile,
    ProfileManager,
    decode_profile_share_code,
    encode_profile_share_code,
    is_autostart_enabled,
    set_autostart_enabled,
)
from widgets import (
    ACCENT_THEMES,
    SURFACE_THEMES,
    CollapsibleSection,
    ResponseCurveWidget,
    SegmentedControl,
    StatusDot,
    StickVisualizerWidget,
    TelemetryBadge,
    TelemetrySparklineWidget,
    ToastBanner,
    ToggleSwitch,
    TriggerBarWidget,
    TriggerButtonMonitorWidget,
    ValueSliderRow,
    create_app_icon,
    set_accent_theme,
)

APP_VERSION = "3.3.2"
APP_DIR = Path(__file__).resolve().parent
ICON_PATH = APP_DIR / "assets" / "hybristick-linux.svg"
CHEVRON_PATH = APP_DIR / "assets" / "chevron-down.svg"
STYLE_PATH = APP_DIR / "style.qss"


def format_proton_launch_env(vendor: int, product: int) -> str:
    """Format the Proton/SDL launch env string that hides the physical pad from winebus/SDL."""
    return f"SDL_GAMECONTROLLER_IGNORE_DEVICES=0x{vendor:04x}/0x{product:04x} SDL_JOYSTICK_HIDAPI=0"


def load_stylesheet(accent_key: str = "crimson", surface_key: str = "obsidian") -> str:
    """Read style.qss, resolve asset paths, and apply accent + surface palettes (L3)."""
    primary, light = set_accent_theme(accent_key)
    if not STYLE_PATH.exists():
        return ""
    css = STYLE_PATH.read_text(encoding="utf-8").replace("__CHEVRON_PATH__", CHEVRON_PATH.as_posix())
    if accent_key != "crimson":
        r = int(primary[1:3], 16)
        g = int(primary[3:5], 16)
        b = int(primary[5:7], 16)
        css = (
            css.replace("#FF2E4C", primary)
            .replace("#ff2e4c", primary)
            .replace("#FF4D67", light)
            .replace("#ff4d67", light)
            .replace("rgba(255, 46, 76,", f"rgba({r}, {g}, {b},")
        )
    if surface_key in SURFACE_THEMES and surface_key != "obsidian":
        _lbl, win_bg, card_bg, bdr = SURFACE_THEMES[surface_key]
        css = (
            css.replace("#0B0C10", win_bg)
            .replace("#0b0c10", win_bg)
            .replace("#0B0D12", win_bg)
            .replace("#0D0F15", win_bg)
            .replace("#0F1117", win_bg)
            .replace("#101219", card_bg)
            .replace("#12151E", card_bg)
            .replace("#13151C", card_bg)
            .replace("#151822", card_bg)
            .replace("#232734", bdr)
            .replace("#252A38", bdr)
        )
    return css


def _make_divider(parent: QWidget | None = None) -> QFrame:
    div = QFrame(parent)
    div.setObjectName("SubDivider")
    div.setFrameShape(QFrame.Shape.HLine)
    return div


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


_QT_KEY_TO_TOKEN: dict[int, str] = {
    Qt.Key.Key_Escape: "esc",
    Qt.Key.Key_Tab: "tab",
    Qt.Key.Key_Backspace: "backspace",
    Qt.Key.Key_Return: "enter",
    Qt.Key.Key_Enter: "enter",
    Qt.Key.Key_Insert: "insert",
    Qt.Key.Key_Delete: "delete",
    Qt.Key.Key_Home: "home",
    Qt.Key.Key_End: "end",
    Qt.Key.Key_PageUp: "pageup",
    Qt.Key.Key_PageDown: "pagedown",
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Down: "down",
    Qt.Key.Key_Shift: "shift",
    Qt.Key.Key_Control: "ctrl",
    Qt.Key.Key_Alt: "alt",
    Qt.Key.Key_Meta: "super",
    Qt.Key.Key_CapsLock: "capslock",
    Qt.Key.Key_Space: "space",
    Qt.Key.Key_Comma: "comma",
    Qt.Key.Key_Period: "period",
    Qt.Key.Key_Slash: "slash",
    Qt.Key.Key_Semicolon: "semicolon",
    Qt.Key.Key_Apostrophe: "apostrophe",
    Qt.Key.Key_Minus: "minus",
    Qt.Key.Key_Equal: "equal",
    Qt.Key.Key_BracketLeft: "leftbracket",
    Qt.Key.Key_BracketRight: "rightbracket",
    Qt.Key.Key_Backslash: "backslash",
    Qt.Key.Key_QuoteLeft: "grave",
}


def _qt_key_to_macro_token(key: int) -> str:
    if key in _QT_KEY_TO_TOKEN:
        return _QT_KEY_TO_TOKEN[key]
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        return chr(ord("a") + (key - Qt.Key.Key_A))
    if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        return chr(ord("0") + (key - Qt.Key.Key_0))
    if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F12:
        return f"f{1 + (key - Qt.Key.Key_F1)}"
    return ""


class MainWindow(QMainWindow):
    """Balanced 2-column HybriDynamiX-inspired desktop UI for HybriStick Linux."""

    _update_check_sig = pyqtSignal(str, str)
    _profile_cycle_sig = pyqtSignal()

    def __init__(
        self,
        worker: InputWorker,
        profile_manager: ProfileManager,
        *,
        macro_config=None,
        macro_engine=None,
        enable_tray: bool = True,
        start_minimized: bool = False,
    ) -> None:
        super().__init__()
        self._worker = worker
        self._profiles = profile_manager
        self._macro_config = macro_config
        self._macro_engine = macro_engine
        self.macro_tab = None
        self._settings = self._profiles.load_settings()

        self._app_icon = create_app_icon(ICON_PATH)
        self.setWindowTitle("HybriStick Linux")
        self.setWindowIcon(self._app_icon)
        self.setMinimumSize(1020, 680)
        self.resize(1140, 740)

        self._editing_stick = "left"  # "left" | "right"
        self._editing_trigger = "lt"  # "lt" | "rt"
        self._left_cfg = StickConfig()
        self._right_cfg = StickConfig()
        self._right_enabled = False
        self._stall_cfg = StallSuppressorConfig()
        self._lt_cfg = TriggerConfig()
        self._rt_cfg = TriggerConfig()
        self._button_remaps: dict[int, int] = {}
        self._mode_shift_cfg: ModeShiftConfig = ModeShiftConfig()
        self._button_chords: list[ButtonChordConfig] = []
        self._match_window: str = ""
        self._swap_sticks: bool = False
        self._obs_server: ObsOverlayServer = ObsOverlayServer(port=int(self._settings.get("obs_server_port", 47890) or 47890))
        self._ctl_server: RemoteControlServer | None = None
        self._worker2: InputWorker | None = None
        self._worker.set_chord_callback(self._on_worker_chord_triggered)
        self._worker.set_virtual_identity(str(self._settings.get("virtual_identity") or "xbox_one"))
        self._binding_stall_btn = False
        self._current_profile_name = ""
        self._active = True
        self._exclusive_grab = bool(self._settings.get("exclusive_grab", True))
        self._minimize_to_tray = bool(self._settings.get("minimize_to_tray", True))
        self._autostart_enabled = bool(self._settings.get("autostart", False))
        self._auto_switch_enabled = bool(self._settings.get("auto_switch_profiles", False))
        self._remember_profile_per_device = bool(self._settings.get("remember_profile_per_device", True))
        self._device_profiles: dict[str, str] = dict(self._settings.get("device_profiles") or {})
        self._accent_theme: str = str(self._settings.get("accent_theme") or "crimson")
        self._surface_theme: str = str(self._settings.get("surface_theme") or "obsidian")
        self._status_pill: StatusPillHudWindow | None = None
        self._session_store = SessionHistoryStore()
        self._logger = get_app_logger()
        self._shutting_down = False
        self._saved_diag_visible = False
        self._profile_cycle_hotkey: list[str] = list(self._settings.get("profile_cycle_hotkey") or [])
        self._auto_switched_from_default = False
        self._ab_active = False
        self._ab_saved_slot_a: Profile | None = None
        self._ab_saved_dirty = False
        self._hud: FreeplayHudWindow | None = None
        self._radial_wheel: RadialProfileWheelWindow | None = None
        self._radial_wheel_active: bool = False
        self._low_batt_notified: bool = False
        self._active_macro_label = ""
        self._window_probe = ActiveProfileDetector(lambda: [], lambda _a: None)
        self._hz_min = 0.0
        self._hz_max = 0.0
        self._hz_sum = 0.0
        self._hz_count = 0
        self._low_battery_notified = False
        self._mini_mode = False
        self._saved_normal_size = None
        self._tray_notified = False
        self._force_quit = False
        self._syncing_controls = False

        # Dedicated UI-side processor & cached LUT for mouse drag-to-test preview & curve dot.
        self._sim_proc = StickProcessor()
        self._sim_active = False
        self._sim_raw_x = 0.0
        self._sim_raw_y = 0.0
        self._active_lut: tuple[float, ...] = build_curve_lut(self._left_cfg)
        self._profile_dirty = False
        self._last_master_label = ""
        self._last_status_msg = ""
        self._last_status_err = False
        self._manual_device_override = False
        self._known_dev_input_entries: frozenset[str] = self._scan_dev_input_entries()

        self._tray: QSystemTrayIcon | None = None
        self._tray_active_action: QAction | None = None
        self._tray_profile_menu: QMenu | None = None
        self._detected_devices: dict[str, GamepadInfo] = {}
        self._copy_feedback_timer = QTimer(self)
        self._copy_feedback_timer.setSingleShot(True)
        self._copy_feedback_timer.setInterval(3000)
        self._copy_feedback_timer.timeout.connect(self._clear_proton_feedback)

        self._profile_feedback_timer = QTimer(self)
        self._profile_feedback_timer.setSingleShot(True)
        self._profile_feedback_timer.setInterval(2500)
        self._profile_feedback_timer.timeout.connect(self._clear_profile_feedback)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setInterval(2800)
        self._toast_timer.timeout.connect(self._hide_toast)
        self._update_check_sig.connect(self._on_update_check_result)
        self._profile_cycle_sig.connect(self.cycle_next_profile)

        # Undo / Redo state for profile tuning edits.
        self._undo_stack: list[Profile] = []
        self._redo_stack: list[Profile] = []
        self._in_undo_redo = False
        self._undo_coalesce_timer = QTimer(self)
        self._undo_coalesce_timer.setSingleShot(True)
        self._undo_coalesce_timer.setInterval(350)
        self._undo_coalesce_timer.timeout.connect(self._commit_undo_snapshot)

        self._build_ui()
        # Load any saved custom HUD skins (C4) into style selector
        for skey in sorted((self._settings.get("hud_custom_skins") or {}).keys()):
            if self.hud_style_combo.findData(skey) < 0:
                self.hud_style_combo.addItem(f"★ {skey.replace('custom:', '')}", skey)
        cur_st = str(self._settings.get("hud_style") or "obsidian")
        sti = self.hud_style_combo.findData(cur_st)
        if sti >= 0:
            self.hud_style_combo.setCurrentIndex(sti)
        if enable_tray:
            try:
                self._ctl_server = RemoteControlServer(self._handle_ctl_request)
                self._ctl_server.start()
            except Exception:
                self._ctl_server = None
        if bool(self._settings.get("obs_server_enabled", False)):
            try:
                self._obs_server.start()
            except Exception:
                pass
        self._setup_shortcuts()
        self.apply_accent_theme(self._accent_theme, persist=False)
        self._load_initial_profile()
        self._restore_window_state()
        self._refresh_controllers(select_saved=True)
        self._apply_pipeline_to_worker()
        self._sync_profile_cycle_hotkey()

        # Per-game Auto-Profile Switcher timer (1.2s interval, stays active in tray when enabled).
        self._auto_switch_timer = QTimer(self)
        self._auto_switch_timer.setInterval(1200)
        self._auto_switch_timer.timeout.connect(self._check_auto_profile_switch)
        if self._auto_switch_enabled:
            self._auto_switch_timer.start()

        if enable_tray:
            self._setup_tray()

        # High-FPS (~83 FPS) UI snapshot polling timer decoupled from input thread.
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(12)
        self._ui_timer.timeout.connect(self._on_ui_tick)
        self._ui_timer.start()

        # Lightweight non-blocking hotplug watcher (stays active in tray for seamless auto-reconnect).
        self._hotplug_timer = QTimer(self)
        self._hotplug_timer.setInterval(1500)
        self._hotplug_timer.timeout.connect(self._check_hotplug)
        self._hotplug_timer.start()

        # Gentle 15-second wireless controller battery monitor (/sys/class/power_supply).
        self._battery_timer = QTimer(self)
        self._battery_timer.setInterval(15000)
        self._battery_timer.timeout.connect(self._update_battery_pill)
        self._battery_timer.start()
        self._update_battery_pill()

        # Forward Qt key events to MacroEngine during live capture/recording.
        app = QApplication.instance()
        if app is not None and self._macro_engine is not None:
            app.installEventFilter(self)

        if start_minimized and self._tray is not None and self._tray.isVisible():
            self.hide()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("CentralRoot")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(12)

        root.addWidget(self._build_header_bar())

        self.toast_banner = ToastBanner(central)
        root.addWidget(self.toast_banner)

        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(12)

        left_col = self._build_left_column()
        self._right_panel = QWidget(central)
        right_col = self._build_right_column()
        self._right_panel.setLayout(right_col)
        columns.addLayout(left_col, 45)
        columns.addWidget(self._right_panel, 55)
        root.addLayout(columns, 1)

    def _build_header_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("HeaderBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        # Brand emblem + title + version badge (strictly fixed size, tightly grouped).
        icon_lbl = QLabel(bar)
        icon_lbl.setPixmap(self._app_icon.pixmap(24, 24))
        icon_lbl.setFixedSize(26, 26)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon_lbl)

        self._brand_title_lbl = QLabel("HYBRISTICK", bar)
        self._brand_title_lbl.setObjectName("BrandTitle")
        self._brand_title_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(self._brand_title_lbl)

        self._brand_badge_lbl = QLabel(f"v{APP_VERSION}", bar)
        self._brand_badge_lbl.setObjectName("BrandBadge")
        self._brand_badge_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(self._brand_badge_lbl)

        layout.addSpacing(4)

        # Status dot + Controller selector dropdown + Refresh button.
        self.status_dot = StatusDot(10, bar)
        self.status_dot.setToolTip("Controller connection status")
        layout.addWidget(self.status_dot)

        self.device_combo = QComboBox(bar)
        self.device_combo.setFixedHeight(32)
        self.device_combo.setMinimumWidth(95)
        self.device_combo.setMaximumWidth(265)
        self.device_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.device_combo.setMinimumContentsLength(6)
        self.device_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.device_combo.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.device_combo.setToolTip("Select physical gamepad (/dev/input/event*)")
        self.device_combo.currentIndexChanged.connect(self._on_device_selected)
        layout.addWidget(self.device_combo, 3)

        self.refresh_btn = QPushButton("↻", bar)
        self.refresh_btn.setObjectName("IconBtn")
        self.refresh_btn.setFixedSize(32, 32)
        self.refresh_btn.setToolTip("Rescan connected controllers")
        self.refresh_btn.clicked.connect(lambda: self._refresh_controllers(select_saved=False))
        layout.addWidget(self.refresh_btn)

        self.battery_pill = QLabel("", bar)
        self.battery_pill.setObjectName("StatusPill")
        self.battery_pill.setFixedHeight(26)
        self.battery_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.battery_pill.setVisible(False)
        layout.addWidget(self.battery_pill)

        # Flexible spacer keeps left & right groups cleanly separated at all window widths.
        layout.addStretch(1)

        # Profile quick-selector pill.
        prof_lbl = QLabel("PROFILE", bar)
        prof_lbl.setObjectName("SectionHeader")
        prof_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(prof_lbl)

        self.header_profile_combo = QComboBox(bar)
        self.header_profile_combo.setFixedHeight(32)
        self.header_profile_combo.setMinimumWidth(95)
        self.header_profile_combo.setMaximumWidth(275)
        self.header_profile_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.header_profile_combo.setMinimumContentsLength(6)
        self.header_profile_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header_profile_combo.setToolTip("Quick-switch active profile")
        self.header_profile_combo.currentIndexChanged.connect(self._on_header_profile_changed)
        layout.addWidget(self.header_profile_combo, 3)

        # Master active/grabbed toggle button.
        self.master_btn = QPushButton("ACTIVE / GRABBED", bar)
        self.master_btn.setObjectName("MasterToggle")
        self.master_btn.setCheckable(True)
        self.master_btn.setChecked(True)
        self.master_btn.setFixedHeight(32)
        self.master_btn.setMinimumWidth(128)
        self.master_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.master_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.master_btn.clicked.connect(self._on_master_toggled)
        layout.addWidget(self.master_btn)

        # Uniform 32px action buttons: HUD, Mini, ?, Tray.
        self.hud_btn = QPushButton("HUD", bar)
        self.hud_btn.setObjectName("CompactBtn")
        self.hud_btn.setCheckable(True)
        self.hud_btn.setFixedSize(48, 32)
        self.hud_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hud_btn.setToolTip("Toggle live vector Gamepad HUD overlay (right-click HUD to change controller/style)")
        self.hud_btn.toggled.connect(self._on_hud_toggled)
        layout.addWidget(self.hud_btn)

        self.mini_btn = QPushButton("Mini", bar)
        self.mini_btn.setObjectName("CompactBtn")
        self.mini_btn.setCheckable(True)
        self.mini_btn.setFixedSize(48, 32)
        self.mini_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mini_btn.setToolTip("Toggle compact always-on-top telemetry monitor")
        self.mini_btn.toggled.connect(self._on_mini_mode_toggled)
        layout.addWidget(self.mini_btn)

        self.help_btn = QPushButton("?", bar)
        self.help_btn.setObjectName("IconBtn")
        self.help_btn.setFixedSize(32, 32)
        self.help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.help_btn.setToolTip("Keyboard shortcuts & tips (Ctrl+K for Command Palette)")
        self.help_btn.clicked.connect(self._open_shortcuts_dialog)
        layout.addWidget(self.help_btn)

        self.tray_btn = QPushButton("▾", bar)
        self.tray_btn.setObjectName("IconBtn")
        self.tray_btn.setFixedSize(32, 32)
        self.tray_btn.setToolTip("Minimize to system tray")
        self.tray_btn.clicked.connect(self._hide_to_tray_or_minimize)
        layout.addWidget(self.tray_btn)

        self._header_hide_in_mini = [
            self._brand_title_lbl,
            self._brand_badge_lbl,
            prof_lbl,
            self.header_profile_combo,
            self.refresh_btn,
            self.device_combo,
            self.hud_btn,
            self.help_btn,
        ]
        return bar

    def _build_left_column(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        # Top card: Live 2D Stick Visualizer.
        vis_card = QFrame(self)
        vis_card.setObjectName("Card")
        vis_layout = QVBoxLayout(vis_card)
        vis_layout.setContentsMargins(14, 12, 14, 14)
        vis_layout.setSpacing(10)

        vis_head = QHBoxLayout()
        vis_head.setSpacing(6)
        self._vis_title_lbl = _make_section_label("LIVE STICK VISUALIZER", vis_card)
        vis_head.addWidget(self._vis_title_lbl)
        vis_head.addStretch(1)

        self.ghost_btn = QPushButton("Ghost", vis_card)
        self.ghost_btn.setObjectName("CompactBtn")
        self.ghost_btn.setCheckable(True)
        self.ghost_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ghost_btn.setToolTip("Overlay unmodified raw circle and live peak physical reach ring")
        self.ghost_btn.toggled.connect(self._on_ghost_toggled)
        vis_head.addWidget(self.ghost_btn)

        self.reset_peak_btn = QPushButton("Reset Peak", vis_card)
        self.reset_peak_btn.setObjectName("CompactBtn")
        self.reset_peak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_peak_btn.setVisible(False)
        self.reset_peak_btn.clicked.connect(self._on_reset_peak_reach)
        vis_head.addWidget(self.reset_peak_btn)

        self.diag_btn = QPushButton("Diag", vis_card)
        self.diag_btn.setObjectName("CompactBtn")
        self.diag_btn.setCheckable(True)
        self.diag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.diag_btn.setToolTip("360° Stick Circularity Error % & Polling Stability Diagnostics")
        self.diag_btn.toggled.connect(self._on_diag_toggled)
        vis_head.addWidget(self.diag_btn)

        self.stick_selector = SegmentedControl(
            [("left", "Left Stick"), ("right", "Right Stick")],
            vis_card,
        )
        self.stick_selector.setFixedWidth(186)
        self.stick_selector.changed.connect(self._on_stick_selected)
        vis_head.addWidget(self.stick_selector)
        vis_layout.addLayout(vis_head)

        self.visualizer = StickVisualizerWidget(vis_card)
        self.visualizer.simulated_raw_changed.connect(self._on_simulated_raw)
        vis_layout.addWidget(self.visualizer, 1)

        # Inline Stick Circularity & Polling Diagnostics bar (visible when Diag is ON).
        self.diag_bar = QFrame(vis_card)
        self.diag_bar.setObjectName("TelemetryBadge")
        diag_l = QHBoxLayout(self.diag_bar)
        diag_l.setContentsMargins(10, 5, 10, 5)
        diag_l.setSpacing(10)
        self.diag_err_lbl = QLabel("CIRC ERR: -- (0/72)", self.diag_bar)
        self.diag_err_lbl.setObjectName("MonoValue")
        self.diag_ang_lbl = QLabel("ANG: --°", self.diag_bar)
        self.diag_ang_lbl.setObjectName("MonoValue")
        self.diag_drift_lbl = QLabel("DRIFT: 0.000", self.diag_bar)
        self.diag_drift_lbl.setObjectName("MonoValue")
        self.diag_hz_lbl = QLabel("HZ: -- / -- / --", self.diag_bar)
        self.diag_hz_lbl.setObjectName("MonoValue")
        self.heatmap_btn = QPushButton("Heat", self.diag_bar)
        self.heatmap_btn.setObjectName("CompactBtn")
        self.heatmap_btn.setCheckable(True)
        self.heatmap_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.heatmap_btn.setToolTip("Toggle live stick input heatmap overlay")
        self.heatmap_btn.toggled.connect(self._on_heatmap_toggled)
        diag_reset_btn = QPushButton("Reset", self.diag_bar)
        diag_reset_btn.setObjectName("CompactBtn")
        diag_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        diag_reset_btn.clicked.connect(self._on_reset_diag)
        diag_l.addWidget(self.diag_err_lbl)
        diag_l.addWidget(self.diag_ang_lbl)
        diag_l.addWidget(self.diag_drift_lbl)
        diag_l.addWidget(self.diag_hz_lbl, 1)
        diag_l.addWidget(self.heatmap_btn)
        diag_l.addWidget(diag_reset_btn)
        self.diag_bar.setVisible(False)
        vis_layout.addWidget(self.diag_bar)

        # v3.0.0 Training Lab & Replay quick bar (visible when Diag is toggled on)
        self.lab_bar = QFrame(vis_card)
        self.lab_bar.setObjectName("TelemetryBadge")
        lab_l = QHBoxLayout(self.lab_bar)
        lab_l.setContentsMargins(10, 4, 10, 4)
        lab_l.setSpacing(6)
        lab_lbl = QLabel("LAB:", self.lab_bar)
        lab_lbl.setObjectName("MutedText")
        lab_l.addWidget(lab_lbl)
        self.btn_flip_trainer = QPushButton("Flip-Cancel Coach", self.lab_bar)
        self.btn_flip_trainer.setObjectName("CompactBtn")
        self.btn_flip_trainer.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_flip_trainer.clicked.connect(self._open_flip_cancel_trainer)
        self.btn_replay_rec = QPushButton("Stick Replay", self.lab_bar)
        self.btn_replay_rec.setObjectName("CompactBtn")
        self.btn_replay_rec.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_replay_rec.clicked.connect(self._open_input_replay)
        self.btn_health_report = QPushButton("Wear Report", self.lab_bar)
        self.btn_health_report.setObjectName("CompactBtn")
        self.btn_health_report.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_health_report.clicked.connect(self._open_health_report)
        self.btn_sf_analyzer = QPushButton("Speedflip", self.lab_bar)
        self.btn_sf_analyzer.setObjectName("CompactBtn")
        self.btn_sf_analyzer.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sf_analyzer.clicked.connect(self._open_speedflip_analyzer)
        self.btn_cadence = QPushButton("Cadence", self.lab_bar)
        self.btn_cadence.setObjectName("CompactBtn")
        self.btn_cadence.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cadence.clicked.connect(self._open_cadence_trainer)
        self.btn_sess_hist = QPushButton("History", self.lab_bar)
        self.btn_sess_hist.setObjectName("CompactBtn")
        self.btn_sess_hist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sess_hist.clicked.connect(self._open_session_history)
        lab_l.addWidget(self.btn_flip_trainer)
        lab_l.addWidget(self.btn_sf_analyzer)
        lab_l.addWidget(self.btn_cadence)
        lab_l.addWidget(self.btn_replay_rec)
        lab_l.addWidget(self.btn_health_report)
        lab_l.addWidget(self.btn_sess_hist)
        lab_l.addStretch(1)
        self.lab_bar.setVisible(False)
        vis_layout.addWidget(self.lab_bar)

        self.sparkline = TelemetrySparklineWidget(parent=vis_card)
        self.sparkline.setVisible(False)
        vis_layout.addWidget(self.sparkline)

        # Error / status hint bar under visualizer.
        self.status_message_lbl = QLabel("No physical controller detected — drag visualizer to preview curves.", vis_card)
        self.status_message_lbl.setObjectName("MutedText")
        self.status_message_lbl.setWordWrap(True)
        self.status_message_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vis_layout.addWidget(self.status_message_lbl)

        col.addWidget(vis_card, 1)

        # Compact Live Trigger & Button Monitor strip.
        self.input_monitor = TriggerButtonMonitorWidget(self)
        col.addWidget(self.input_monitor, 0)

        # Bottom card: Compact Live Telemetry Strip.
        tele_card = QFrame(self)
        tele_card.setObjectName("TelemetryStrip")
        tele_layout = QHBoxLayout(tele_card)
        tele_layout.setContentsMargins(10, 10, 10, 10)
        tele_layout.setSpacing(8)

        self.badge_raw = TelemetryBadge("RAW X / Y", "+0.00, +0.00", tele_card)
        self.badge_out = TelemetryBadge("OUT X / Y", "+0.00, +0.00", tele_card)
        self.badge_mag = TelemetryBadge("MAGNITUDE", "0.000", tele_card)
        self.badge_hz = TelemetryBadge("POLLING", "0 Hz", tele_card)
        self.badge_lat = TelemetryBadge("LATENCY", "0 µs", tele_card)

        for badge in (
            self.badge_raw,
            self.badge_out,
            self.badge_mag,
            self.badge_hz,
            self.badge_lat,
        ):
            tele_layout.addWidget(badge)

        col.addWidget(tele_card, 0)
        return col

    def _build_right_column(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        # Segmented pill tab bar.
        self.tab_bar = SegmentedControl(
            [
                ("deadzone", "Deadzone && Shape"),
                ("curve", "Response Curve"),
                ("smoothing", "Smoothing && Axes"),
                ("macros", "Macros"),
                ("profiles", "Profiles"),
            ],
            self,
            button_object_name="TabPill",
        )
        self.tab_bar.changed.connect(self._on_tab_changed)
        col.addWidget(self.tab_bar)

        # Right stick enable toggle banner (visible only while editing Right Stick on tabs 0-2).
        self.right_stick_banner = QFrame(self)
        self.right_stick_banner.setObjectName("RightStickBanner")
        rb_layout = QHBoxLayout(self.right_stick_banner)
        rb_layout.setContentsMargins(14, 9, 14, 9)
        rb_layout.setSpacing(10)

        rb_text = QVBoxLayout()
        rb_text.setSpacing(1)
        rb_title = QLabel("Right Stick Processing", self.right_stick_banner)
        rb_title.setObjectName("ControlLabel")
        rb_sub = QLabel(
            "When disabled, Right Stick passes straight through unmodified.",
            self.right_stick_banner,
        )
        rb_sub.setObjectName("MutedText")
        rb_text.addWidget(rb_title)
        rb_text.addWidget(rb_sub)
        rb_layout.addLayout(rb_text, 1)

        self.right_enable_toggle = ToggleSwitch(self.right_stick_banner)
        self.right_enable_toggle.toggled.connect(self._on_right_stick_enabled_toggled)
        rb_layout.addWidget(self.right_enable_toggle)
        self.right_stick_banner.setVisible(False)
        col.addWidget(self.right_stick_banner)

        # Stacked content pages.
        self.tab_stack = QStackedWidget(self)
        self.tab_stack.addWidget(self._wrap_scroll(self._build_deadzone_tab()))
        self.tab_stack.addWidget(self._wrap_scroll(self._build_curve_tab()))
        self.tab_stack.addWidget(self._wrap_scroll(self._build_smoothing_tab()))
        if self._macro_config is not None and self._macro_engine is not None:
            from macro_tab import MacroTabWidget

            self.macro_tab = MacroTabWidget(self._macro_config, self._macro_engine, self)
            self.macro_tab.active_macros_changed.connect(self._on_active_macros_changed)
            self.macro_tab.speedflip_check_requested.connect(self._open_speedflip_readiness_dialog)
            self.macro_tab.profile_cycle_hotkey_captured.connect(self._on_profile_cycle_hotkey_captured)
            self.macro_tab.profile_cycle_capture_cancelled.connect(self._on_profile_cycle_capture_cancelled)
            self.tab_stack.addWidget(self.macro_tab)
        else:
            empty_macros = QWidget(self)
            self.tab_stack.addWidget(empty_macros)
        self.tab_stack.addWidget(self._wrap_scroll(self._build_profiles_tab()))
        col.addWidget(self.tab_stack, 1)

        return col

    def _wrap_scroll(self, content: QWidget) -> QScrollArea:
        area = QScrollArea(self)
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content.setObjectName("ScrollContent")
        area.setWidget(content)
        return area

    def _build_deadzone_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(12)

        # Inner deadzone card.
        inner_card = QFrame(page)
        inner_card.setObjectName("Card")
        il = QVBoxLayout(inner_card)
        il.setContentsMargins(16, 14, 16, 14)
        il.setSpacing(10)

        il.addWidget(_make_section_label("INNER DEADZONE SHAPING", inner_card))
        self.inner_shape_seg = SegmentedControl(
            [("circle", "Circle"), ("cross", "Cross (Axial)"), ("hybrid", "Hybrid")],
            inner_card,
        )
        self.inner_shape_seg.changed.connect(self._on_control_changed)
        il.addWidget(self.inner_shape_seg)

        self.inner_dz_slider = ValueSliderRow(
            "Inner Deadzone Radius",
            0.00,
            0.30,
            step=0.01,
            decimals=2,
            subtitle="Smoothly rescaled from 0.0 at edge",
            default_value=0.05,
            parent=inner_card,
        )
        self.inner_dz_slider.valueChanged.connect(self._on_control_changed)
        il.addWidget(self.inner_dz_slider)

        self.inner_blend_slider = ValueSliderRow(
            "Radial ↔ Axial Blend",
            0.00,
            1.00,
            step=0.01,
            decimals=2,
            subtitle="0.00 Circle  ·  1.00 Cross",
            default_value=0.00,
            parent=inner_card,
        )
        self.inner_blend_slider.valueChanged.connect(self._on_control_changed)
        il.addWidget(self.inner_blend_slider)

        self.anti_dz_slider = ValueSliderRow(
            "Anti-Deadzone (In-Game Compensation)",
            0.00,
            0.25,
            step=0.01,
            decimals=2,
            subtitle="Compensates Rocket League's minimum deadzone",
            default_value=0.00,
            parent=inner_card,
        )
        self.anti_dz_slider.valueChanged.connect(self._on_control_changed)
        il.addWidget(self.anti_dz_slider)

        self._inner_card = inner_card
        layout.addWidget(inner_card)

        # Stick center drift & outer reach calibration card.
        cal_card = QFrame(page)
        cal_card.setObjectName("Card")
        cal_l = QVBoxLayout(cal_card)
        cal_l.setContentsMargins(16, 13, 16, 13)
        cal_l.setSpacing(8)

        cal_head = QHBoxLayout()
        cal_head.addWidget(_make_section_label("STICK DRIFT & REACH CALIBRATION", cal_card))
        cal_head.addStretch(1)
        self.cal_status_pill = QLabel("DEFAULT", cal_card)
        self.cal_status_pill.setObjectName("StatusPill")
        _set_pill_state(self.cal_status_pill, "DEFAULT", "")
        cal_head.addWidget(self.cal_status_pill)
        cal_l.addLayout(cal_head)

        cal_btns = QHBoxLayout()
        cal_btns.setSpacing(8)
        self.btn_cal_center = QPushButton("Calibrate Center", cal_card)
        self.btn_cal_center.setObjectName("CompactBtn")
        self.btn_cal_center.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cal_center.setToolTip("Capture current resting stick position as zero center")
        self.btn_cal_center.clicked.connect(self._on_calibrate_center)
        cal_btns.addWidget(self.btn_cal_center)

        self.btn_cal_reach = QPushButton("Calibrate Reach (From Peak)", cal_card)
        self.btn_cal_reach.setObjectName("CompactBtn")
        self.btn_cal_reach.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cal_reach.setToolTip("Rotate stick in a full circle first, then click to normalize outer reach")
        self.btn_cal_reach.clicked.connect(self._on_calibrate_reach)
        cal_btns.addWidget(self.btn_cal_reach)

        self.btn_cal_reset = QPushButton("Reset Cal", cal_card)
        self.btn_cal_reset.setObjectName("CompactBtn")
        self.btn_cal_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cal_reset.clicked.connect(self._on_reset_calibration)
        cal_btns.addWidget(self.btn_cal_reset)

        self.btn_cal_wizard = QPushButton("5s Wizard...", cal_card)
        self.btn_cal_wizard.setObjectName("CompactBtn")
        self.btn_cal_wizard.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cal_wizard.setToolTip("Guided 5-second center, 4-direction reach, and safe deadzone wizard")
        self.btn_cal_wizard.clicked.connect(self._open_calibration_wizard)
        cal_btns.addWidget(self.btn_cal_wizard)
        cal_l.addLayout(cal_btns)

        dg_row = QHBoxLayout()
        dg_lbl = QLabel("Live Drift Guard (Auto-Zero Micro-Drift)", cal_card)
        dg_lbl.setObjectName("ControlLabel")
        dg_row.addWidget(dg_lbl, 1)
        self.drift_guard_toggle = ToggleSwitch(cal_card)
        self.drift_guard_toggle.setToolTip("Silently tracks and cancels slow resting stick drift after 1.5s still")
        self.drift_guard_toggle.toggled.connect(self._on_control_changed)
        dg_row.addWidget(self.drift_guard_toggle)
        cal_l.addLayout(dg_row)

        self.cal_summary_lbl = QLabel("Center offset: (+0.000, +0.000)  ·  Outer reach: (1.00, 1.00)", cal_card)
        self.cal_summary_lbl.setObjectName("MutedText")
        cal_l.addWidget(self.cal_summary_lbl)

        self._cal_card = cal_card
        layout.addWidget(cal_card)

        # Outer boundary shaping card.
        outer_card = QFrame(page)
        outer_card.setObjectName("Card")
        ol = QVBoxLayout(outer_card)
        ol.setContentsMargins(16, 14, 16, 14)
        ol.setSpacing(10)

        ol.addWidget(_make_section_label("OUTER BOUNDARY SHAPING (CIRCLE → SQUARE)", outer_card))
        self.outer_shape_seg = SegmentedControl(
            [("circle", "Circle"), ("square", "Square"), ("hybrid", "Hybrid")],
            outer_card,
        )
        self.outer_shape_seg.changed.connect(self._on_control_changed)
        ol.addWidget(self.outer_shape_seg)

        self.sq_blend_slider = ValueSliderRow(
            "Square Blend",
            0.00,
            1.00,
            step=0.01,
            decimals=2,
            subtitle="1.00 reaches (±1.0, ±1.0) at 45°",
            default_value=0.00,
            parent=outer_card,
        )
        self.sq_blend_slider.valueChanged.connect(self._on_control_changed)
        ol.addWidget(self.sq_blend_slider)

        self.sq_width_slider = ValueSliderRow(
            "Square Edge Width",
            0.05,
            1.00,
            step=0.01,
            decimals=2,
            subtitle="Width of diagonal boost rim zone",
            default_value=0.35,
            parent=outer_card,
        )
        self.sq_width_slider.valueChanged.connect(self._on_control_changed)
        ol.addWidget(self.sq_width_slider)

        self.outer_dz_slider = ValueSliderRow(
            "Outer Deadzone",
            0.00,
            0.50,
            step=0.01,
            decimals=2,
            subtitle="Reaches 100% output early (e.g. 0.10 saturates at 90% tilt)",
            default_value=0.00,
            parent=outer_card,
        )
        self.outer_dz_slider.valueChanged.connect(self._on_control_changed)
        ol.addWidget(self.outer_dz_slider)

        self._outer_card = outer_card
        layout.addWidget(outer_card)

        # Virtual output & exclusive grab card.
        grab_card = QFrame(page)
        grab_card.setObjectName("Card")
        gl = QVBoxLayout(grab_card)
        gl.setContentsMargins(16, 13, 16, 13)
        gl.setSpacing(8)

        gl_head = QHBoxLayout()
        gl_head.addWidget(_make_section_label("VIRTUAL CONTROLLER & EVIOCGRAB", grab_card))
        gl_head.addStretch(1)
        self.uinput_pill = QLabel("UINPUT: STANDBY", grab_card)
        self.uinput_pill.setObjectName("StatusPill")
        gl_head.addWidget(self.uinput_pill)
        gl.addLayout(gl_head)

        gl_row = QHBoxLayout()
        gl_text = QVBoxLayout()
        gl_text.setSpacing(1)
        gt = QLabel("Exclusive Grab (Hide Physical Gamepad)", grab_card)
        gt.setObjectName("ControlLabel")
        gs = QLabel(
            "Prevents double-input in Steam/Proton/Rocket League by exposing only the virtual Xbox One pad.",
            grab_card,
        )
        gs.setObjectName("MutedText")
        gs.setWordWrap(True)
        gl_text.addWidget(gt)
        gl_text.addWidget(gs)
        gl_row.addLayout(gl_text, 1)

        self.grab_toggle = ToggleSwitch(grab_card)
        self.grab_toggle.setChecked(self._exclusive_grab)
        self.grab_toggle.toggled.connect(self._on_grab_toggled)
        gl_row.addWidget(self.grab_toggle)
        gl.addLayout(gl_row)

        gl.addWidget(_make_divider(grab_card))

        proton_row = QHBoxLayout()
        proton_row.setSpacing(8)
        p_lbl = QLabel("Proton / Heroic Single-Player Fix", grab_card)
        p_lbl.setObjectName("ControlLabel")
        proton_row.addWidget(p_lbl)

        self.vid_pid_pill = QLabel("NO DEVICE", grab_card)
        self.vid_pid_pill.setObjectName("StatusPill")
        _set_pill_state(self.vid_pid_pill, "NO DEVICE", "")
        proton_row.addWidget(self.vid_pid_pill)

        proton_row.addStretch(1)

        self.copy_proton_btn = QPushButton("Copy Proton Launch Env", grab_card)
        self.copy_proton_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_proton_btn.setEnabled(False)
        self.copy_proton_btn.setToolTip(
            "Copies SDL_GAMECONTROLLER_IGNORE_DEVICES=0xVID/0xPID SDL_JOYSTICK_HIDAPI=0"
        )
        self.copy_proton_btn.clicked.connect(self._on_copy_proton_env)
        proton_row.addWidget(self.copy_proton_btn)
        gl.addLayout(proton_row)

        self.proton_copy_feedback = QLabel("", grab_card)
        self.proton_copy_feedback.setObjectName("MutedText")
        self.proton_copy_feedback.setStyleSheet("color: #00E5FF; font-weight: 600;")
        self.proton_copy_feedback.setVisible(False)
        gl.addWidget(self.proton_copy_feedback)

        layout.addWidget(grab_card)
        layout.addStretch(1)
        return page

    def _build_curve_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(12)

        card = QFrame(page)
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(_make_section_label("RESPONSE CURVE EDITOR", card))
        head.addStretch(1)
        self.curve_mode_seg = SegmentedControl(
            [("power", "Power"), ("custom", "Custom Bezier")],
            card,
        )
        self.curve_mode_seg.setFixedWidth(210)
        self.curve_mode_seg.changed.connect(self._on_control_changed)
        head.addWidget(self.curve_mode_seg)
        cl.addLayout(head)

        self.curve_widget = ResponseCurveWidget(card)
        self.curve_widget.points_changed.connect(self._on_curve_points_dragged)
        cl.addWidget(self.curve_widget, 1)

        ab_row = QHBoxLayout()
        ab_row.setSpacing(6)
        ab_lbl = QLabel("A/B Quick-Compare", card)
        ab_lbl.setObjectName("ControlLabel")
        ab_row.addWidget(ab_lbl)
        self.ab_target_combo = QComboBox(card)
        self.ab_target_combo.setMinimumWidth(160)
        self.ab_target_combo.currentIndexChanged.connect(self._on_ab_target_changed)
        ab_row.addWidget(self.ab_target_combo, 1)
        self.ab_toggle_btn = QPushButton("A/B: Slot A (Live)", card)
        self.ab_toggle_btn.setObjectName("CompactBtn")
        self.ab_toggle_btn.setCheckable(True)
        self.ab_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ab_toggle_btn.setToolTip("Toggle between your live tune (Slot A) and comparison profile (Slot B)")
        self.ab_toggle_btn.toggled.connect(self._on_ab_compare_toggled)
        ab_row.addWidget(self.ab_toggle_btn)
        cl.addLayout(ab_row)

        self.curve_exp_slider = ValueSliderRow(
            "Exponent / Power",
            0.25,
            3.00,
            step=0.01,
            decimals=2,
            subtitle="< 1.0 Snappy  ·  1.0 Linear  ·  > 1.0 Precise",
            default_value=1.00,
            parent=card,
        )
        self.curve_exp_slider.valueChanged.connect(self._on_curve_exponent_changed)
        cl.addWidget(self.curve_exp_slider)

        # G2: Per-Axis Independent X/Y Response Curves
        sep_xy_row = QHBoxLayout()
        sep_xy_lbl = QLabel("Separate X / Y Response Curves (G2)", card)
        sep_xy_lbl.setObjectName("ControlLabel")
        sep_xy_row.addWidget(sep_xy_lbl, 1)
        self.sep_xy_curve_toggle = ToggleSwitch(card)
        self.sep_xy_curve_toggle.setToolTip("Tune horizontal steering (X) and vertical aerial pitch (Y) with independent exponents")
        self.sep_xy_curve_toggle.toggled.connect(self._on_control_changed)
        sep_xy_row.addWidget(self.sep_xy_curve_toggle)
        cl.addLayout(sep_xy_row)

        self.curve_exp_x_slider = ValueSliderRow(
            "X-Axis Curve Exponent", 0.25, 3.00, step=0.01, decimals=2, default_value=1.00, parent=card
        )
        self.curve_exp_x_slider.valueChanged.connect(self._on_control_changed)
        cl.addWidget(self.curve_exp_x_slider)

        self.curve_exp_y_slider = ValueSliderRow(
            "Y-Axis Curve Exponent", 0.25, 3.00, step=0.01, decimals=2, default_value=1.00, parent=card
        )
        self.curve_exp_y_slider.valueChanged.connect(self._on_control_changed)
        cl.addWidget(self.curve_exp_y_slider)

        cl.addWidget(_make_divider(card))

        preset_lbl = _make_section_label("QUICK CURVE PRESETS", card)
        cl.addWidget(preset_lbl)

        presets_row = QHBoxLayout()
        presets_row.setSpacing(8)
        for label, cb in (
            ("Linear 1.00", lambda: self._apply_power_preset(1.00)),
            ("Precision 1.25", lambda: self._apply_power_preset(1.25)),
            ("Dynamic S", self._apply_dynamic_s_curve),
            ("Snappy 0.80", lambda: self._apply_power_preset(0.80)),
            ("Reset Linear", self._reset_curve_linear),
        ):
            btn = QPushButton(label, card)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(cb)
            presets_row.addWidget(btn)
        cl.addLayout(presets_row)

        tip = QLabel(
            "Drag any control node directly on the graph to sculpt a smooth monotone cubic Hermite response curve.",
            card,
        )
        tip.setObjectName("MutedText")
        tip.setWordWrap(True)
        cl.addWidget(tip)

        self._curve_card = card
        layout.addWidget(card, 1)
        return page

    def _build_smoothing_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(12)

        # Independent X / Y outer scaling card.
        axis_card = QFrame(page)
        axis_card.setObjectName("Card")
        al = QVBoxLayout(axis_card)
        al.setContentsMargins(16, 14, 16, 14)
        al.setSpacing(10)

        a_head = QHBoxLayout()
        a_head.addWidget(_make_section_label("AXIS SCALING & ORIENTATION", axis_card))
        a_head.addStretch(1)
        self.copy_lr_btn = QPushButton("Copy L → R", axis_card)
        self.copy_lr_btn.setObjectName("CompactBtn")
        self.copy_lr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_lr_btn.setToolTip("Copy all Left Stick tuning settings to Right Stick")
        self.copy_lr_btn.clicked.connect(self._on_copy_left_to_right)
        a_head.addWidget(self.copy_lr_btn)
        reset_xy = QPushButton("Reset 1.00×", axis_card)
        reset_xy.setObjectName("CompactBtn")
        reset_xy.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_xy.clicked.connect(self._reset_axis_scales)
        a_head.addWidget(reset_xy)
        al.addLayout(a_head)

        self.x_scale_slider = ValueSliderRow(
            "X-Axis Outer Scale",
            0.50,
            1.50,
            step=0.01,
            decimals=2,
            suffix="×",
            subtitle="Ground steer & horizontal control",
            default_value=1.00,
            parent=axis_card,
        )
        self.x_scale_slider.valueChanged.connect(self._on_control_changed)
        al.addWidget(self.x_scale_slider)

        self.y_scale_slider = ValueSliderRow(
            "Y-Axis Outer Scale",
            0.50,
            1.50,
            step=0.01,
            decimals=2,
            suffix="×",
            subtitle="Aerial pitch & vertical speed",
            default_value=1.00,
            parent=axis_card,
        )
        self.y_scale_slider.valueChanged.connect(self._on_control_changed)
        al.addWidget(self.y_scale_slider)

        self.rotation_slider = ValueSliderRow(
            "Angular Rotation Offset",
            -15.0,
            15.0,
            step=0.5,
            decimals=1,
            suffix="°",
            subtitle="Aligns thumb push angle so forward flips & cancels stay straight (0°)",
            default_value=0.0,
            parent=axis_card,
        )
        self.rotation_slider.valueChanged.connect(self._on_control_changed)
        al.addWidget(self.rotation_slider)

        asym_row = QHBoxLayout()
        asym_row.setSpacing(6)
        asym_lbl = QLabel("Dir Sens (+X / -X / +Y / -Y)", axis_card)
        asym_lbl.setObjectName("MutedText")
        asym_row.addWidget(asym_lbl, 1)
        self.sens_px_spin = QDoubleSpinBox(axis_card)
        self.sens_nx_spin = QDoubleSpinBox(axis_card)
        self.sens_py_spin = QDoubleSpinBox(axis_card)
        self.sens_ny_spin = QDoubleSpinBox(axis_card)
        for sp in (self.sens_px_spin, self.sens_nx_spin, self.sens_py_spin, self.sens_ny_spin):
            sp.setRange(0.50, 1.50)
            sp.setSingleStep(0.02)
            sp.setDecimals(2)
            sp.setValue(1.00)
            sp.setFixedWidth(56)
            sp.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
            sp.valueChanged.connect(self._on_control_changed)
            asym_row.addWidget(sp)
        al.addLayout(asym_row)

        inv_row = QHBoxLayout()
        inv_row.setSpacing(10)
        ix_lbl = QLabel("Invert X", axis_card)
        ix_lbl.setObjectName("ControlLabel")
        self.invert_x_toggle = ToggleSwitch(axis_card)
        self.invert_x_toggle.toggled.connect(self._on_control_changed)
        iy_lbl = QLabel("Invert Y", axis_card)
        iy_lbl.setObjectName("ControlLabel")
        self.invert_y_toggle = ToggleSwitch(axis_card)
        self.invert_y_toggle.toggled.connect(self._on_control_changed)
        sw_lbl = QLabel("Swap L ↔ R (Southpaw)", axis_card)
        sw_lbl.setObjectName("ControlLabel")
        self.swap_sticks_toggle = ToggleSwitch(axis_card)
        self.swap_sticks_toggle.toggled.connect(self._on_swap_sticks_toggled)
        inv_row.addWidget(ix_lbl)
        inv_row.addWidget(self.invert_x_toggle)
        inv_row.addSpacing(8)
        inv_row.addWidget(iy_lbl)
        inv_row.addWidget(self.invert_y_toggle)
        inv_row.addStretch(1)
        inv_row.addWidget(sw_lbl)
        inv_row.addWidget(self.swap_sticks_toggle)
        al.addLayout(inv_row)

        self._axis_card = axis_card
        layout.addWidget(axis_card)

        # Diagonal stability card.
        diag_card = QFrame(page)
        diag_card.setObjectName("Card")
        dl = QVBoxLayout(diag_card)
        dl.setContentsMargins(16, 14, 16, 14)
        dl.setSpacing(10)

        dl.addWidget(_make_section_label("DIAGONAL STABILITY", diag_card))
        self.diag_stab_slider = ValueSliderRow(
            "45° Diagonal Lock Assist",
            0.00,
            1.00,
            step=0.01,
            decimals=2,
            subtitle="Subtle rim-weighted pull toward 45° for clean flips/aerials",
            default_value=0.00,
            parent=diag_card,
        )
        self.diag_stab_slider.valueChanged.connect(self._on_control_changed)
        dl.addWidget(self.diag_stab_slider)

        self._diag_card = diag_card
        layout.addWidget(diag_card)

        # Cardinal axis snap card (Stall & Flip Cancel).
        snap_card = QFrame(page)
        snap_card.setObjectName("Card")
        snl = QVBoxLayout(snap_card)
        snl.setContentsMargins(16, 14, 16, 14)
        snl.setSpacing(10)

        sn_head = QHBoxLayout()
        sn_head.addWidget(_make_section_label("CARDINAL AXIS SNAP (STALL & FLIP CANCEL)", snap_card))
        sn_head.addStretch(1)
        self.cardinal_snap_pill = QLabel("OFF", snap_card)
        self.cardinal_snap_pill.setObjectName("StatusPill")
        _set_pill_state(self.cardinal_snap_pill, "OFF", "")
        sn_head.addWidget(self.cardinal_snap_pill)
        snl.addLayout(sn_head)

        sn_toggle_row = QHBoxLayout()
        sn_text = QVBoxLayout()
        sn_text.setSpacing(1)
        sn_title = QLabel("Enable Cardinal Axis Snap", snap_card)
        sn_title.setObjectName("ControlLabel")
        sn_sub = QLabel(
            "Snaps near-cardinal rim inputs cleanly to 0.00; keeps center dribbling raw",
            snap_card,
        )
        sn_sub.setObjectName("MutedText")
        sn_sub.setWordWrap(True)
        sn_text.addWidget(sn_title)
        sn_text.addWidget(sn_sub)
        sn_toggle_row.addLayout(sn_text, 1)

        self.cardinal_snap_toggle = ToggleSwitch(snap_card)
        self.cardinal_snap_toggle.setChecked(False)
        self.cardinal_snap_toggle.toggled.connect(self._on_control_changed)
        sn_toggle_row.addWidget(self.cardinal_snap_toggle)
        snl.addLayout(sn_toggle_row)

        self.cardinal_thresh_slider = ValueSliderRow(
            "Activation Threshold",
            0.50,
            0.95,
            step=0.01,
            decimals=2,
            subtitle="Smooth 0.05 ramp-in above threshold; center untouched",
            default_value=0.85,
            parent=snap_card,
        )
        self.cardinal_thresh_slider.valueChanged.connect(self._on_control_changed)
        snl.addWidget(self.cardinal_thresh_slider)

        self.cardinal_h_slider = ValueSliderRow(
            "Horizontal Snap Angle (Stall Assist)",
            0.0,
            15.0,
            step=0.5,
            decimals=1,
            suffix="°",
            subtitle="Snaps Y → 0.00 within ±angle of Left/Right",
            default_value=5.0,
            parent=snap_card,
        )
        self.cardinal_h_slider.valueChanged.connect(self._on_control_changed)
        snl.addWidget(self.cardinal_h_slider)

        self.cardinal_v_slider = ValueSliderRow(
            "Vertical Snap Angle (Flip Cancel Assist)",
            0.0,
            15.0,
            step=0.5,
            decimals=1,
            suffix="°",
            subtitle="Snaps X → 0.00 within ±angle of Up/Down",
            default_value=3.0,
            parent=snap_card,
        )
        self.cardinal_v_slider.valueChanged.connect(self._on_control_changed)
        snl.addWidget(self.cardinal_v_slider)

        self._cardinal_card = snap_card
        layout.addWidget(snap_card)

        # Stall Bind Y-Axis Suppressor (Auto-Level) card.
        stall_card = QFrame(page)
        stall_card.setObjectName("Card")
        stl = QVBoxLayout(stall_card)
        stl.setContentsMargins(16, 14, 16, 14)
        stl.setSpacing(10)

        st_head = QHBoxLayout()
        st_head.addWidget(_make_section_label("STALL BIND Y-AXIS SUPPRESSOR (AUTO-LEVEL)", stall_card))
        st_head.addStretch(1)
        self.stall_status_pill = QLabel("OFF", stall_card)
        self.stall_status_pill.setObjectName("StatusPill")
        _set_pill_state(self.stall_status_pill, "OFF", "")
        st_head.addWidget(self.stall_status_pill)
        stl.addLayout(st_head)

        st_toggle_row = QHBoxLayout()
        st_text = QVBoxLayout()
        st_text.setSpacing(1)
        st_title = QLabel("Enable Stall Y-Suppressor", stall_card)
        st_title.setObjectName("ControlLabel")
        st_sub = QLabel(
            "Suppresses Left Stick Y (or X & Y) the instant your stall macro button is pressed.",
            stall_card,
        )
        st_sub.setObjectName("MutedText")
        st_sub.setWordWrap(True)
        st_text.addWidget(st_title)
        st_text.addWidget(st_sub)
        st_toggle_row.addLayout(st_text, 1)

        self.stall_enable_toggle = ToggleSwitch(stall_card)
        self.stall_enable_toggle.setChecked(False)
        self.stall_enable_toggle.toggled.connect(self._on_stall_control_changed)
        st_toggle_row.addWidget(self.stall_enable_toggle)
        stl.addLayout(st_toggle_row)

        bind_row = QHBoxLayout()
        bind_row.setSpacing(8)
        bind_lbl = QLabel("Bind Button", stall_card)
        bind_lbl.setObjectName("ControlLabel")
        bind_row.addWidget(bind_lbl)

        self.stall_bind_btn = QPushButton("Click to Bind Gamepad Button...", stall_card)
        self.stall_bind_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stall_bind_btn.clicked.connect(self._on_stall_bind_clicked)
        bind_row.addWidget(self.stall_bind_btn, 1)

        self.stall_clear_btn = QPushButton("Clear", stall_card)
        self.stall_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stall_clear_btn.clicked.connect(self._on_stall_clear_clicked)
        bind_row.addWidget(self.stall_clear_btn)
        stl.addLayout(bind_row)

        self.stall_mode_seg = SegmentedControl(
            [("y_only", "Y-Axis Only (Heli Mode)"), ("xy", "Both X && Y (Pure KBM Stall)")],
            stall_card,
        )
        self.stall_mode_seg.changed.connect(self._on_stall_control_changed)
        stl.addWidget(self.stall_mode_seg)

        self.stall_duration_slider = ValueSliderRow(
            "Duration",
            20,
            150,
            step=1,
            decimals=0,
            suffix=" ms",
            subtitle="Minimum pulse window on trigger press",
            default_value=50.0,
            parent=stall_card,
        )
        self.stall_duration_slider.set_value(50, emit=False)
        self.stall_duration_slider.valueChanged.connect(self._on_stall_control_changed)
        stl.addWidget(self.stall_duration_slider)

        held_row = QHBoxLayout()
        held_lbl = QLabel("Active While Held", stall_card)
        held_lbl.setObjectName("ControlLabel")
        held_sub = QLabel("(keeps suppressing while held, min Duration ms floor)", stall_card)
        held_sub.setObjectName("MutedText")
        held_row.addWidget(held_lbl)
        held_row.addWidget(held_sub, 1)
        self.stall_held_toggle = ToggleSwitch(stall_card)
        self.stall_held_toggle.setChecked(False)
        self.stall_held_toggle.toggled.connect(self._on_stall_control_changed)
        held_row.addWidget(self.stall_held_toggle)
        stl.addLayout(held_row)

        swallow_row = QHBoxLayout()
        sw_lbl = QLabel("Swallow Button from Virtual Pad", stall_card)
        sw_lbl.setObjectName("ControlLabel")
        sw_sub = QLabel("(prevents in-game action on the bound button)", stall_card)
        sw_sub.setObjectName("MutedText")
        swallow_row.addWidget(sw_lbl)
        swallow_row.addWidget(sw_sub, 1)
        self.stall_swallow_toggle = ToggleSwitch(stall_card)
        self.stall_swallow_toggle.setChecked(False)
        self.stall_swallow_toggle.toggled.connect(self._on_stall_control_changed)
        swallow_row.addWidget(self.stall_swallow_toggle)
        stl.addLayout(swallow_row)

        self._stall_card = stall_card
        layout.addWidget(stall_card)

        # Selective smoothing card.
        sm_card = QFrame(page)
        sm_card.setObjectName("Card")
        sl = QVBoxLayout(sm_card)
        sl.setContentsMargins(16, 14, 16, 14)
        sl.setSpacing(10)

        s_head = QHBoxLayout()
        s_head.addWidget(_make_section_label("SELECTIVE SIGNAL SMOOTHING", sm_card))
        s_head.addStretch(1)
        self.smoothing_pill = QLabel("ZERO-LAG RAW", sm_card)
        self.smoothing_pill.setObjectName("StatusPill")
        _set_pill_state(self.smoothing_pill, "ZERO-LAG RAW", "raw")
        s_head.addWidget(self.smoothing_pill)
        sl.addLayout(s_head)

        self.center_smooth_slider = ValueSliderRow(
            "Center Smoothing",
            0.00,
            1.00,
            step=0.01,
            decimals=2,
            subtitle="Default 0.00 bypasses filter completely",
            default_value=0.00,
            parent=sm_card,
        )
        self.center_smooth_slider.valueChanged.connect(self._on_control_changed)
        sl.addWidget(self.center_smooth_slider)

        self.outer_smooth_slider = ValueSliderRow(
            "Outer Edge Smoothing",
            0.00,
            1.00,
            step=0.01,
            decimals=2,
            subtitle="Dampens jitter near the outer gate",
            default_value=0.00,
            parent=sm_card,
        )
        self.outer_smooth_slider.valueChanged.connect(self._on_control_changed)
        sl.addWidget(self.outer_smooth_slider)

        sl.addWidget(_make_divider(sm_card))
        sb_row = QHBoxLayout()
        sb_lbl = QLabel("Anti-Snapback Filter (Spring-Rebound Guard)", sm_card)
        sb_lbl.setObjectName("ControlLabel")
        sb_lbl.setToolTip("Blocks brief opposite-direction spring bounce spikes when releasing a full stick tilt")
        sb_row.addWidget(sb_lbl, 1)
        self.anti_snapback_toggle = ToggleSwitch(sm_card)
        self.anti_snapback_toggle.toggled.connect(self._on_control_changed)
        sb_row.addWidget(self.anti_snapback_toggle)
        sl.addLayout(sb_row)

        self.anti_snapback_ms_slider = ValueSliderRow(
            "Snapback Blank Window",
            10.0,
            60.0,
            step=1.0,
            decimals=0,
            suffix=" ms",
            subtitle="Suppresses opposite bounce spikes right after rapid release",
            default_value=28.0,
            parent=sm_card,
        )
        self.anti_snapback_ms_slider.valueChanged.connect(self._on_control_changed)
        sl.addWidget(self.anti_snapback_ms_slider)

        self.anti_snapback_thresh_slider = ValueSliderRow(
            "Max Rebound Spike",
            0.15,
            0.65,
            step=0.01,
            decimals=2,
            subtitle="Deflections above this pass through immediately (intentional opposite flick)",
            default_value=0.38,
            parent=sm_card,
        )
        self.anti_snapback_thresh_slider.valueChanged.connect(self._on_control_changed)
        sl.addWidget(self.anti_snapback_thresh_slider)

        self._smoothing_card = sm_card
        layout.addWidget(sm_card)

        # Trigger tuning (LT / RT) card.
        trig_card = QFrame(page)
        trig_card.setObjectName("Card")
        tl = QVBoxLayout(trig_card)
        tl.setContentsMargins(16, 14, 16, 14)
        tl.setSpacing(8)

        t_head = QHBoxLayout()
        t_head.addWidget(_make_section_label("TRIGGER TUNING (LT / RT)", trig_card))
        t_head.addStretch(1)
        self.trig_live_pill = QLabel("LT 0% · RT 0%", trig_card)
        self.trig_live_pill.setObjectName("StatusPill")
        t_head.addWidget(self.trig_live_pill)
        tl.addLayout(t_head)

        self.trig_seg = SegmentedControl(
            [("lt", "Left Trigger (LT)"), ("rt", "Right Trigger (RT)")],
            trig_card,
        )
        self.trig_seg.changed.connect(self._on_trigger_selected)
        tl.addWidget(self.trig_seg)

        self.trig_bar = TriggerBarWidget(trig_card)
        tl.addWidget(self.trig_bar)

        self.trig_in_dz = ValueSliderRow(
            "Inner Deadzone", 0.00, 0.45, step=0.01, decimals=2, default_value=0.00, parent=trig_card
        )
        self.trig_in_dz.valueChanged.connect(self._on_trigger_changed)
        tl.addWidget(self.trig_in_dz)

        self.trig_out_dz = ValueSliderRow(
            "Outer Deadzone", 0.00, 0.45, step=0.01, decimals=2, default_value=0.00, parent=trig_card
        )
        self.trig_out_dz.valueChanged.connect(self._on_trigger_changed)
        tl.addWidget(self.trig_out_dz)

        tcal_row = QHBoxLayout()
        self.btn_cal_trig_max = QPushButton("Calibrate Trigger Max (Hold Full Squeeze)", trig_card)
        self.btn_cal_trig_max.setObjectName("CompactBtn")
        self.btn_cal_trig_max.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cal_trig_max.setToolTip("Hold LT/RT fully squeezed and click so worn triggers reach true 100% (255/255)")
        self.btn_cal_trig_max.clicked.connect(self._on_calibrate_trigger_max)
        tcal_row.addWidget(self.btn_cal_trig_max)
        tcal_row.addStretch(1)
        tl.addLayout(tcal_row)

        hair_row = QHBoxLayout()
        hair_lbl = QLabel("Hair-Trigger Mode (Instant 100% at Threshold)", trig_card)
        hair_lbl.setObjectName("ControlLabel")
        hair_row.addWidget(hair_lbl, 1)
        self.trig_hair_toggle = ToggleSwitch(trig_card)
        self.trig_hair_toggle.toggled.connect(self._on_trigger_changed)
        hair_row.addWidget(self.trig_hair_toggle)
        tl.addLayout(hair_row)

        self.trig_hair_thresh = ValueSliderRow(
            "Hair-Trigger Threshold", 0.02, 0.90, step=0.01, decimals=2, default_value=0.15, parent=trig_card
        )
        self.trig_hair_thresh.valueChanged.connect(self._on_trigger_changed)
        tl.addWidget(self.trig_hair_thresh)

        self.trig_curve_exp = ValueSliderRow(
            "Trigger Curve Exponent", 0.25, 3.00, step=0.05, decimals=2, default_value=1.00, parent=trig_card
        )
        self.trig_curve_exp.valueChanged.connect(self._on_trigger_changed)
        tl.addWidget(self.trig_curve_exp)
        layout.addWidget(trig_card)

        # Button remapper card.
        remap_card = QFrame(page)
        remap_card.setObjectName("Card")
        rl = QVBoxLayout(remap_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(8)
        rl.addWidget(_make_section_label("VIRTUAL PAD BUTTON REMAPPER", remap_card))

        add_rm_row = QHBoxLayout()
        add_rm_row.setSpacing(6)
        self.remap_src_combo = QComboBox(remap_card)
        self.remap_dst_combo = QComboBox(remap_card)
        for code in VIRTUAL_BUTTON_CODES:
            bname = button_code_name(code)
            self.remap_src_combo.addItem(bname, code)
            self.remap_dst_combo.addItem(bname, code)
        self.remap_dst_combo.addItem("Disabled (Swallow)", BTN_DISABLED)
        add_rm_row.addWidget(self.remap_src_combo, 1)
        arrow_lbl = QLabel("→", remap_card)
        arrow_lbl.setObjectName("MutedText")
        add_rm_row.addWidget(arrow_lbl)
        add_rm_row.addWidget(self.remap_dst_combo, 1)
        add_rm_btn = QPushButton("+ Map", remap_card)
        add_rm_btn.setObjectName("CompactBtn")
        add_rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_rm_btn.clicked.connect(self._on_add_button_remap)
        add_rm_row.addWidget(add_rm_btn)
        rl.addLayout(add_rm_row)

        self._remap_rows_layout = QVBoxLayout()
        self._remap_rows_layout.setSpacing(4)
        rl.addLayout(self._remap_rows_layout)
        layout.addWidget(remap_card)

        # A1: Dual-Layer Action Set (Mode Shift) card
        ms_card = QFrame(page)
        ms_card.setObjectName("Card")
        msl = QVBoxLayout(ms_card)
        msl.setContentsMargins(16, 13, 16, 13)
        msl.setSpacing(8)
        ms_head = QHBoxLayout()
        ms_head.addWidget(_make_section_label("DUAL-LAYER MODE SHIFT (HOLD BUTTON)", ms_card))
        ms_head.addStretch(1)
        self.mode_shift_toggle = ToggleSwitch(ms_card)
        self.mode_shift_toggle.toggled.connect(self._on_mode_shift_changed)
        ms_head.addWidget(self.mode_shift_toggle)
        msl.addLayout(ms_head)

        ms_row = QHBoxLayout()
        ms_row.addWidget(QLabel("Hold Button", ms_card))
        self.mode_shift_btn_combo = QComboBox(ms_card)
        for code in VIRTUAL_BUTTON_CODES:
            self.mode_shift_btn_combo.addItem(button_code_name(code), code)
        self.mode_shift_btn_combo.currentIndexChanged.connect(self._on_mode_shift_changed)
        ms_row.addWidget(self.mode_shift_btn_combo, 1)
        msl.addLayout(ms_row)

        self.ms_curve_slider = ValueSliderRow(
            "Shift Layer Curve Exp",
            0.30,
            3.00,
            step=0.05,
            decimals=2,
            subtitle="Secondary Left Stick response curve while Shift button is held",
            default_value=1.35,
            parent=ms_card,
        )
        self.ms_curve_slider.valueChanged.connect(self._on_mode_shift_changed)
        msl.addWidget(self.ms_curve_slider)

        self.ms_diag_slider = ValueSliderRow(
            "Shift Layer Diagonal Stability",
            0.00,
            1.00,
            step=0.05,
            decimals=2,
            subtitle="Secondary diagonal stability while Shift button is held",
            default_value=0.35,
            parent=ms_card,
        )
        self.ms_diag_slider.valueChanged.connect(self._on_mode_shift_changed)
        msl.addWidget(self.ms_diag_slider)
        layout.addWidget(ms_card)

        # B1: Button Chords & E1: Native Virtual Gamepad Macros card
        chord_card = QFrame(page)
        chord_card.setObjectName("Card")
        chl = QVBoxLayout(chord_card)
        chl.setContentsMargins(16, 13, 16, 13)
        chl.setSpacing(8)
        chl.addWidget(_make_section_label("BUTTON CHORDS (2-BUTTON COMBOS) & NATIVE GAMEPAD MACROS", chord_card))

        ch_add = QHBoxLayout()
        ch_add.setSpacing(5)
        self.chord_a_combo = QComboBox(chord_card)
        self.chord_b_combo = QComboBox(chord_card)
        for code in VIRTUAL_BUTTON_CODES:
            bn = button_code_name(code)
            self.chord_a_combo.addItem(bn, code)
            self.chord_b_combo.addItem(bn, code)
        self.chord_act_combo = QComboBox(chord_card)
        for atype, aval, label in (
            ("hud", "", "Toggle HUD"),
            ("profile", "", "Cycle Profile"),
            ("macro", "native_speedflip_right", "Native Speedflip R"),
            ("macro", "native_speedflip_left", "Native Speedflip L"),
            ("macro", "native_halfflip", "Native Half-Flip"),
        ):
            self.chord_act_combo.addItem(label, (atype, aval))
        add_ch_btn = QPushButton("+ Chord", chord_card)
        add_ch_btn.setObjectName("CompactBtn")
        add_ch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_ch_btn.clicked.connect(self._on_add_button_chord)
        ch_add.addWidget(self.chord_a_combo, 1)
        ch_add.addWidget(QLabel("+", chord_card))
        ch_add.addWidget(self.chord_b_combo, 1)
        ch_add.addWidget(self.chord_act_combo, 1)
        ch_add.addWidget(add_ch_btn)
        chl.addLayout(ch_add)

        self._chord_rows_layout = QVBoxLayout()
        self._chord_rows_layout.setSpacing(4)
        chl.addLayout(self._chord_rows_layout)

        gm_row = QHBoxLayout()
        gm_row.setSpacing(6)
        gm_row.addWidget(QLabel("Test Native Virtual Pad Macro:", chord_card))
        for mid, (mlabel, _fn) in NATIVE_GAMEPAD_MACROS.items():
            b = QPushButton(mlabel.replace("Native Gamepad ", ""), chord_card)
            b.setObjectName("CompactBtn")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, m=mid: self._trigger_native_gamepad_macro(m))
            gm_row.addWidget(b)
        chl.addLayout(gm_row)
        layout.addWidget(chord_card)

        layout.addStretch(1)
        return page

    def _build_profiles_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(12)

        card = QFrame(page)
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)

        cl.addWidget(_make_section_label("SAVED TUNING PROFILES", card))

        self.profile_list = QListWidget(card)
        self.profile_list.setObjectName("ProfileList")
        self.profile_list.setMinimumHeight(210)
        self.profile_list.currentItemChanged.connect(self._on_profile_list_selection)
        self.profile_list.itemDoubleClicked.connect(lambda _item: self._load_selected_profile())
        cl.addWidget(self.profile_list, 1)

        self.profile_desc_lbl = QLabel("", card)
        self.profile_desc_lbl.setObjectName("MutedText")
        self.profile_desc_lbl.setWordWrap(True)
        cl.addWidget(self.profile_desc_lbl)

        mw_row = QHBoxLayout()
        mw_row.setSpacing(8)
        mw_lbl = QLabel("Linked Game Match", card)
        mw_lbl.setObjectName("ControlLabel")
        mw_row.addWidget(mw_lbl)
        self.match_window_edit = QLineEdit(card)
        self.match_window_edit.setPlaceholderText("e.g. rocketleague, cs2 (for Auto-Switch)")
        self.match_window_edit.textEdited.connect(self._on_match_window_edited)
        mw_row.addWidget(self.match_window_edit, 1)
        cl.addLayout(mw_row)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.btn_prof_load = QPushButton("Load", card)
        self.btn_prof_load.setObjectName("PrimaryBtn")
        self.btn_prof_load.clicked.connect(self._load_selected_profile)
        self.btn_prof_save = QPushButton("Save", card)
        self.btn_prof_save.clicked.connect(self._save_current_profile)
        self.btn_prof_revert = QPushButton("Revert", card)
        self.btn_prof_revert.setToolTip("Discard unsaved changes and reload this profile")
        self.btn_prof_revert.setEnabled(False)
        self.btn_prof_revert.clicked.connect(self._revert_current_profile)
        self.btn_prof_save_as = QPushButton("Save As...", card)
        self.btn_prof_save_as.clicked.connect(self._save_profile_as)
        for btn in (self.btn_prof_load, self.btn_prof_save, self.btn_prof_revert, self.btn_prof_save_as):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            row1.addWidget(btn)
        cl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.btn_prof_clone = QPushButton("Clone", card)
        self.btn_prof_clone.setToolTip("Duplicate selected profile as '<Name> (Copy)'")
        self.btn_prof_clone.clicked.connect(self._clone_selected_profile)
        self.btn_prof_rename = QPushButton("Rename", card)
        self.btn_prof_rename.clicked.connect(self._rename_selected_profile)
        self.btn_prof_default = QPushButton("Set Default", card)
        self.btn_prof_default.clicked.connect(self._set_selected_default)
        self.btn_prof_delete = QPushButton("Delete", card)
        self.btn_prof_delete.setObjectName("DangerBtn")
        self.btn_prof_delete.clicked.connect(self._delete_selected_profile)
        for btn in (self.btn_prof_clone, self.btn_prof_rename, self.btn_prof_default, self.btn_prof_delete):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            row2.addWidget(btn)
        cl.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.btn_prof_import = QPushButton("Import Profile...", card)
        self.btn_prof_import.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prof_import.clicked.connect(self._import_profile_json)
        row3.addWidget(self.btn_prof_import)
        self.btn_prof_export = QPushButton("Export Profile...", card)
        self.btn_prof_export.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prof_export.clicked.connect(self._export_profile_json)
        row3.addWidget(self.btn_prof_export)
        self.btn_backup_zip = QPushButton("Backup All (.zip)", card)
        self.btn_backup_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_backup_zip.setToolTip("Export all profiles, settings.json, and macros.json into one .zip")
        self.btn_backup_zip.clicked.connect(self._export_backup_zip)
        row3.addWidget(self.btn_backup_zip)
        self.btn_restore_zip = QPushButton("Restore (.zip)", card)
        self.btn_restore_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restore_zip.setToolTip("Restore profiles, settings, and macros from a backup .zip")
        self.btn_restore_zip.clicked.connect(self._import_backup_zip)
        row3.addWidget(self.btn_restore_zip)
        cl.addLayout(row3)

        row4 = QHBoxLayout()
        row4.setSpacing(8)
        self.btn_prof_share_code = QPushButton("Copy Share Code", card)
        self.btn_prof_share_code.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prof_share_code.setToolTip("Copy a compact HYBRI1:... code for this profile to share in Discord")
        self.btn_prof_share_code.clicked.connect(self._copy_profile_share_code)
        row4.addWidget(self.btn_prof_share_code)
        self.btn_prof_import_code = QPushButton("Import Share Code...", card)
        self.btn_prof_import_code.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prof_import_code.setToolTip("Paste a HYBRI1:... profile share code")
        self.btn_prof_import_code.clicked.connect(self._import_profile_share_code)
        row4.addWidget(self.btn_prof_import_code)
        self.btn_prof_diff = QPushButton("Diff Profiles...", card)
        self.btn_prof_diff.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prof_diff.setToolTip("Side-by-side comparison of any two profiles")
        self.btn_prof_diff.clicked.connect(self._open_profile_diff)
        row4.addWidget(self.btn_prof_diff)
        cl.addLayout(row4)

        row5 = QHBoxLayout()
        row5.setSpacing(8)
        self.btn_preset_browser = QPushButton("Pro Presets...", card)
        self.btn_preset_browser.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preset_browser.clicked.connect(self._open_preset_browser)
        self.btn_gist_push = QPushButton("Push Gist", card)
        self.btn_gist_push.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_gist_push.clicked.connect(self._export_profile_gist)
        self.btn_gist_pull = QPushButton("Import Gist...", card)
        self.btn_gist_pull.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_gist_pull.clicked.connect(self._import_profile_gist)
        self.btn_launch_helper = QPushButton("Launch Helper...", card)
        self.btn_launch_helper.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_launch_helper.clicked.connect(self._open_launch_helper)
        for b in (self.btn_preset_browser, self.btn_gist_push, self.btn_gist_pull, self.btn_launch_helper):
            row5.addWidget(b)
        cl.addLayout(row5)

        self.profile_feedback_lbl = QLabel("", card)
        self.profile_feedback_lbl.setObjectName("MutedText")
        self.profile_feedback_lbl.setStyleSheet("color: #36E080; font-weight: 600;")
        self.profile_feedback_lbl.setVisible(False)
        cl.addWidget(self.profile_feedback_lbl)

        layout.addWidget(card, 1)

        # Collapsible Settings Sections (v3.3.2) for clean, uncluttered Profiles tab.
        self.sec_appearance = CollapsibleSection("APPEARANCE & STARTUP", expanded=False, parent=page)
        pl = self.sec_appearance.content_layout
        pref_card = self.sec_appearance

        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        th_lbl = QLabel("Accent & Surface Theme", pref_card)
        th_lbl.setObjectName("ControlLabel")
        theme_row.addWidget(th_lbl, 1)
        self.accent_combo = QComboBox(pref_card)
        for key, (label, _p, _l) in ACCENT_THEMES.items():
            self.accent_combo.addItem(label, key)
        ti = self.accent_combo.findData(self._accent_theme)
        if ti >= 0:
            self.accent_combo.setCurrentIndex(ti)
        self.accent_combo.currentIndexChanged.connect(self._on_accent_theme_changed)
        theme_row.addWidget(self.accent_combo)
        self.surface_combo = QComboBox(pref_card)
        for skey, (slbl, _w, _c, _b) in SURFACE_THEMES.items():
            self.surface_combo.addItem(slbl, skey)
        sti = self.surface_combo.findData(self._surface_theme)
        if sti >= 0:
            self.surface_combo.setCurrentIndex(sti)
        self.surface_combo.currentIndexChanged.connect(self._on_surface_theme_changed)
        theme_row.addWidget(self.surface_combo)
        pl.addLayout(theme_row)

        tray_row = QHBoxLayout()
        t_lbl = QLabel("Minimize to System Tray on Close", pref_card)
        t_lbl.setObjectName("ControlLabel")
        tray_row.addWidget(t_lbl, 1)
        self.tray_close_toggle = ToggleSwitch(pref_card)
        self.tray_close_toggle.setChecked(self._minimize_to_tray)
        self.tray_close_toggle.toggled.connect(self._on_minimize_to_tray_toggled)
        tray_row.addWidget(self.tray_close_toggle)
        pl.addLayout(tray_row)
        layout.addWidget(self.sec_appearance)

        self.sec_hud = CollapsibleSection("GAMEPAD HUD & STREAMING", expanded=True, parent=page)
        pl = self.sec_hud.content_layout
        pref_card = self.sec_hud

        hud_row = QHBoxLayout()
        hud_row.setSpacing(6)
        hud_lbl = QLabel("Gamepad HUD Overlay", pref_card)
        hud_lbl.setObjectName("ControlLabel")
        hud_row.addWidget(hud_lbl, 1)
        self.hud_layout_combo = QComboBox(pref_card)
        for key, label in HUD_LAYOUTS:
            self.hud_layout_combo.addItem(label, key)
        li = self.hud_layout_combo.findData(str(self._settings.get("hud_layout") or "ps5"))
        if li >= 0:
            self.hud_layout_combo.setCurrentIndex(li)
        self.hud_layout_combo.currentIndexChanged.connect(self._on_hud_settings_combo_changed)
        hud_row.addWidget(self.hud_layout_combo)

        self.hud_style_combo = QComboBox(pref_card)
        for key, label in HUD_STYLES:
            self.hud_style_combo.addItem(label, key)
        si = self.hud_style_combo.findData(str(self._settings.get("hud_style") or "obsidian"))
        if si >= 0:
            self.hud_style_combo.setCurrentIndex(si)
        self.hud_style_combo.currentIndexChanged.connect(self._on_hud_settings_combo_changed)
        hud_row.addWidget(self.hud_style_combo)

        self.hud_scale_combo = QComboBox(pref_card)
        for val, label in ((0.75, "75%"), (1.0, "100%"), (1.25, "125%")):
            self.hud_scale_combo.addItem(label, val)
        cur_sc = float(self._settings.get("hud_scale") or 1.0)
        best_sc = min(range(self.hud_scale_combo.count()), key=lambda i: abs(float(self.hud_scale_combo.itemData(i)) - cur_sc))
        self.hud_scale_combo.setCurrentIndex(best_sc)
        self.hud_scale_combo.currentIndexChanged.connect(self._on_hud_settings_combo_changed)
        hud_row.addWidget(self.hud_scale_combo)
        pl.addLayout(hud_row)

        hud_lock_row = QHBoxLayout()
        hl_lbl = QLabel("Lock HUD Click-Through (Uncheck here to unlock & drag)", pref_card)
        hl_lbl.setObjectName("ControlLabel")
        hud_lock_row.addWidget(hl_lbl, 1)
        self.hud_reset_pos_btn = QPushButton("Reset Pos", pref_card)
        self.hud_reset_pos_btn.setObjectName("CompactBtn")
        self.hud_reset_pos_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hud_reset_pos_btn.setToolTip("Reset Gamepad HUD back to default bottom-right position")
        self.hud_reset_pos_btn.clicked.connect(self._on_reset_hud_pos)
        hud_lock_row.addWidget(self.hud_reset_pos_btn)
        self.hud_lock_toggle = ToggleSwitch(pref_card)
        self.hud_lock_toggle.setChecked(bool(self._settings.get("hud_click_through", False)))
        self.hud_lock_toggle.toggled.connect(self._on_hud_lock_toggled)
        hud_lock_row.addWidget(self.hud_lock_toggle)
        pl.addLayout(hud_lock_row)

        hud_vis_row = QHBoxLayout()
        hud_vis_row.setSpacing(6)
        ho_lbl = QLabel("HUD Highlight & Opacity", pref_card)
        ho_lbl.setObjectName("ControlLabel")
        hud_vis_row.addWidget(ho_lbl, 1)
        self.hud_accent_combo = QComboBox(pref_card)
        for label, hex_val in (
            ("Match App Theme", ""),
            ("Pure White", "#FFFFFF"),
            ("Electric Cyan", "#00D4FF"),
            ("Neon Rose", "#FF2E4C"),
            ("Emerald", "#10B981"),
            ("Solar Amber", "#F59E0B"),
        ):
            self.hud_accent_combo.addItem(label, hex_val)
        cur_ha = str(self._settings.get("hud_custom_accent") or "")
        hai = self.hud_accent_combo.findData(cur_ha)
        if hai >= 0:
            self.hud_accent_combo.setCurrentIndex(hai)
        self.hud_accent_combo.currentIndexChanged.connect(self._on_hud_accent_changed)
        hud_vis_row.addWidget(self.hud_accent_combo)
        pl.addLayout(hud_vis_row)

        self.hud_opacity_slider = ValueSliderRow(
            "HUD Opacity",
            0.35,
            1.00,
            step=0.05,
            decimals=2,
            subtitle="Lower opacity keeps distant cars & boost pads visible",
            default_value=1.00,
            parent=pref_card,
        )
        self.hud_opacity_slider.set_value(float(self._settings.get("hud_opacity", 1.0)), emit=False)
        self.hud_opacity_slider.valueChanged.connect(self._on_hud_opacity_changed)
        pl.addWidget(self.hud_opacity_slider)

        # C2, C3, C4: HUD Trails, IPS Counter & Custom Skin Builder
        hud_v3_row = QHBoxLayout()
        hud_v3_row.setSpacing(8)
        hud_v3_row.addWidget(QLabel("HUD Stick Trails", pref_card))
        self.hud_trails_toggle = ToggleSwitch(pref_card)
        self.hud_trails_toggle.setChecked(bool(self._settings.get("hud_show_trails", False)))
        self.hud_trails_toggle.toggled.connect(self._on_hud_trails_toggled)
        hud_v3_row.addWidget(self.hud_trails_toggle)
        hud_v3_row.addWidget(QLabel("IPS Counter", pref_card))
        self.hud_ips_toggle = ToggleSwitch(pref_card)
        self.hud_ips_toggle.setChecked(bool(self._settings.get("hud_show_ips", False)))
        self.hud_ips_toggle.toggled.connect(self._on_hud_ips_toggled)
        hud_v3_row.addWidget(self.hud_ips_toggle)
        hud_v3_row.addStretch(1)
        self.hud_custom_skin_btn = QPushButton("Custom Skin...", pref_card)
        self.hud_custom_skin_btn.setObjectName("CompactBtn")
        self.hud_custom_skin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hud_custom_skin_btn.clicked.connect(self._open_custom_hud_skin)
        hud_v3_row.addWidget(self.hud_custom_skin_btn)
        pl.addLayout(hud_v3_row)

        # I4, I5, L2: Center Logo, Animated Ripples, Status Pill HUD
        hud_v31_row = QHBoxLayout()
        hud_v31_row.setSpacing(8)
        hud_v31_row.addWidget(QLabel("Press Ripples", pref_card))
        self.hud_ripples_toggle = ToggleSwitch(pref_card)
        self.hud_ripples_toggle.setChecked(bool(self._settings.get("hud_anim_ripples", False)))
        self.hud_ripples_toggle.toggled.connect(self._on_hud_ripples_toggled)
        hud_v31_row.addWidget(self.hud_ripples_toggle)
        hud_v31_row.addWidget(QLabel("Status Pill", pref_card))
        self.status_pill_toggle = ToggleSwitch(pref_card)
        self.status_pill_toggle.toggled.connect(self._on_status_pill_toggled)
        hud_v31_row.addWidget(self.status_pill_toggle)
        hud_v31_row.addStretch(1)
        self.hud_logo_btn = QPushButton("Center Logo...", pref_card)
        self.hud_logo_btn.setObjectName("CompactBtn")
        self.hud_logo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hud_logo_btn.clicked.connect(self._on_pick_hud_logo)
        hud_v31_row.addWidget(self.hud_logo_btn)
        self.hud_btn_colors_btn = QPushButton("Button Colors...", pref_card)
        self.hud_btn_colors_btn.setObjectName("CompactBtn")
        self.hud_btn_colors_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hud_btn_colors_btn.setToolTip("Assign custom glow colors per button/trigger on the HUD & OBS overlay")
        self.hud_btn_colors_btn.clicked.connect(self._open_hud_button_colors)
        hud_v31_row.addWidget(self.hud_btn_colors_btn)
        pl.addLayout(hud_v31_row)

        # N5: HUD Auto-Hide on Idle & Game-Focus Only Mode
        hud_n5_row = QHBoxLayout()
        hud_n5_row.setSpacing(6)
        hud_n5_row.addWidget(QLabel("Auto-Hide HUD Idle", pref_card))
        self.hud_idle_spin = QSpinBox(pref_card)
        self.hud_idle_spin.setObjectName("ValueBadge")
        self.hud_idle_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.hud_idle_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hud_idle_spin.setRange(0, 60)
        self.hud_idle_spin.setSuffix(" s")
        self.hud_idle_spin.setSpecialValueText("Off")
        self.hud_idle_spin.setFixedWidth(64)
        self.hud_idle_spin.setValue(max(0, min(60, int(self._settings.get("hud_idle_hide_s", 0) or 0))))
        self.hud_idle_spin.valueChanged.connect(self._on_hud_idle_hide_changed)
        hud_n5_row.addWidget(self.hud_idle_spin)
        hud_n5_row.addWidget(QLabel("Game-Focus Only", pref_card))
        self.hud_focus_only_toggle = ToggleSwitch(pref_card)
        self.hud_focus_only_toggle.setChecked(bool(self._settings.get("hud_focus_only", False)))
        self.hud_focus_only_toggle.toggled.connect(self._on_hud_focus_only_toggled)
        hud_n5_row.addWidget(self.hud_focus_only_toggle)
        self.hud_focus_edit = QLineEdit(str(self._settings.get("hud_focus_keywords") or "rocket league,rocketleague"), pref_card)
        self.hud_focus_edit.setPlaceholderText("Window keywords (comma-separated)")
        self.hud_focus_edit.textChanged.connect(self._on_hud_focus_keywords_changed)
        hud_n5_row.addWidget(self.hud_focus_edit, 1)
        pl.addLayout(hud_n5_row)
        layout.addWidget(self.sec_hud)

        self.sec_hardware = CollapsibleSection("HARDWARE, PROFILES & CONTROLS", expanded=False, parent=page)
        pl = self.sec_hardware.content_layout
        pref_card = self.sec_hardware

        # Q4 + Q5: Desktop Notifications & In-Game Radial Profile Wheel
        q45_row = QHBoxLayout()
        q45_row.setSpacing(8)
        q45_row.addWidget(QLabel("Desktop Alerts", pref_card))
        self.desktop_notify_toggle = ToggleSwitch(pref_card)
        self.desktop_notify_toggle.setChecked(bool(self._settings.get("desktop_notifications", False)))
        self.desktop_notify_toggle.toggled.connect(self._on_desktop_notify_toggled)
        q45_row.addWidget(self.desktop_notify_toggle)
        q45_row.addWidget(QLabel("Radial Wheel", pref_card))
        self.radial_wheel_toggle = ToggleSwitch(pref_card)
        self.radial_wheel_toggle.setChecked(bool(self._settings.get("radial_wheel_enabled", True)))
        self.radial_wheel_toggle.toggled.connect(self._on_radial_wheel_toggled)
        q45_row.addWidget(self.radial_wheel_toggle)
        self.radial_chord_combo = QComboBox(pref_card)
        for key, lbl in (
            ("view_lb", "View + LB"),
            ("view_rb", "View + RB"),
            ("l3_r3", "L3 + R3"),
            ("view_menu", "View + Menu"),
        ):
            self.radial_chord_combo.addItem(lbl, key)
        rci = self.radial_chord_combo.findData(str(self._settings.get("radial_wheel_chord") or "view_lb"))
        if rci >= 0:
            self.radial_chord_combo.setCurrentIndex(rci)
        self.radial_chord_combo.currentIndexChanged.connect(self._on_radial_chord_changed)
        q45_row.addWidget(self.radial_chord_combo)
        q45_row.addStretch(1)
        pl.addLayout(q45_row)

        asw_row = QHBoxLayout()
        asw_lbl = QLabel("Auto-Switch Profiles by Focused Game", pref_card)
        asw_lbl.setObjectName("ControlLabel")
        asw_row.addWidget(asw_lbl, 1)
        self.auto_switch_toggle = ToggleSwitch(pref_card)
        self.auto_switch_toggle.setChecked(self._auto_switch_enabled)
        self.auto_switch_toggle.toggled.connect(self._on_auto_switch_toggled)
        asw_row.addWidget(self.auto_switch_toggle)
        pl.addLayout(asw_row)

        devp_row = QHBoxLayout()
        devp_lbl = QLabel("Remember Profile Per Controller (VID:PID)", pref_card)
        devp_lbl.setObjectName("ControlLabel")
        devp_row.addWidget(devp_lbl, 1)
        self.dev_profile_toggle = ToggleSwitch(pref_card)
        self.dev_profile_toggle.setChecked(self._remember_profile_per_device)
        self.dev_profile_toggle.toggled.connect(self._on_remember_device_profile_toggled)
        devp_row.addWidget(self.dev_profile_toggle)
        pl.addLayout(devp_row)

        # B6: Virtual Controller Identity + C5: LED Lightbar Sync
        id_row = QHBoxLayout()
        id_row.setSpacing(8)
        id_row.addWidget(QLabel("Virtual Pad Identity", pref_card))
        self.virt_id_combo = QComboBox(pref_card)
        for key, label in (("xbox_one", "Xbox One"), ("xbox_360", "Xbox 360"), ("ds4", "DualShock 4")):
            self.virt_id_combo.addItem(label, key)
        vi = self.virt_id_combo.findData(str(self._settings.get("virtual_identity") or "xbox_one"))
        if vi >= 0:
            self.virt_id_combo.setCurrentIndex(vi)
        self.virt_id_combo.currentIndexChanged.connect(self._on_virtual_identity_changed)
        id_row.addWidget(self.virt_id_combo)
        id_row.addStretch(1)
        id_row.addWidget(QLabel("PS LED Sync", pref_card))
        self.led_sync_toggle = ToggleSwitch(pref_card)
        self.led_sync_toggle.setChecked(bool(self._settings.get("led_lightbar_sync", True)))
        self.led_sync_toggle.toggled.connect(self._on_led_sync_toggled)
        id_row.addWidget(self.led_sync_toggle)
        pl.addLayout(id_row)

        # C6: OBS Browser Source Server
        obs_row = QHBoxLayout()
        obs_row.setSpacing(6)
        obs_row.addWidget(QLabel("OBS Browser Source Overlay", pref_card))
        self.obs_toggle = ToggleSwitch(pref_card)
        self.obs_toggle.setChecked(bool(self._settings.get("obs_server_enabled", False)))
        self.obs_toggle.toggled.connect(self._on_obs_server_toggled)
        obs_row.addWidget(self.obs_toggle)
        self.obs_url_lbl = QLabel(self._obs_server.url, pref_card)
        self.obs_url_lbl.setObjectName("MonoValue")
        obs_row.addWidget(self.obs_url_lbl, 1)
        obs_copy = QPushButton("Copy URL", pref_card)
        obs_copy.setObjectName("CompactBtn")
        obs_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        obs_copy.clicked.connect(lambda: (QApplication.clipboard().setText(self._obs_server.url), self.show_toast("Copied OBS Browser Source URL!", "ok")))
        obs_row.addWidget(obs_copy)
        pl.addLayout(obs_row)

        # F1: Second Controller Slot (Multi-Controller)
        p2_row = QHBoxLayout()
        p2_row.setSpacing(6)
        p2_row.addWidget(QLabel("Second Controller (Pad 2)", pref_card))
        self.pad2_combo = QComboBox(pref_card)
        self.pad2_combo.addItem("Disabled", "")
        self.pad2_combo.currentIndexChanged.connect(self._on_pad2_changed)
        p2_row.addWidget(self.pad2_combo, 1)
        pl.addLayout(p2_row)

        haptic_row = QHBoxLayout()
        hap_lbl = QLabel("Haptic Rumble Pulse on Profile Switch", pref_card)
        hap_lbl.setObjectName("ControlLabel")
        haptic_row.addWidget(hap_lbl, 1)
        self.haptic_pulse_toggle = ToggleSwitch(pref_card)
        self.haptic_pulse_toggle.setChecked(bool(self._settings.get("haptic_profile_pulse", True)))
        self.haptic_pulse_toggle.toggled.connect(self._on_haptic_pulse_toggled)
        haptic_row.addWidget(self.haptic_pulse_toggle)
        pl.addLayout(haptic_row)

        auto_row = QHBoxLayout()
        auto_lbl = QLabel("Launch on Login (Autostart) & Start Minimized", pref_card)
        auto_lbl.setObjectName("ControlLabel")
        auto_row.addWidget(auto_lbl, 1)
        self.autostart_toggle = ToggleSwitch(pref_card)
        self.autostart_toggle.setChecked(is_autostart_enabled())
        self.autostart_toggle.setToolTip("Automatically start HybriStick Linux when you log in")
        self.autostart_toggle.toggled.connect(self._on_autostart_toggled)
        auto_row.addWidget(self.autostart_toggle)
        sm_lbl = QLabel("Min", pref_card)
        sm_lbl.setObjectName("MutedText")
        auto_row.addWidget(sm_lbl)
        self.start_min_toggle = ToggleSwitch(pref_card)
        self.start_min_toggle.setChecked(bool(self._settings.get("start_minimized", False)))
        self.start_min_toggle.setToolTip("Start silently minimized to the system tray")
        self.start_min_toggle.toggled.connect(self._on_start_minimized_toggled)
        auto_row.addWidget(self.start_min_toggle)
        pl.addLayout(auto_row)

        cyc_row = QHBoxLayout()
        cyc_row.setSpacing(6)
        cyc_lbl = QLabel("In-Game Profile Cycle Hotkey", pref_card)
        cyc_lbl.setObjectName("ControlLabel")
        cyc_row.addWidget(cyc_lbl, 1)
        self.cycle_hk_btn = QPushButton(self._format_cycle_hotkey(), pref_card)
        self.cycle_hk_btn.setObjectName("HotkeyBtn")
        self.cycle_hk_btn.setMinimumWidth(110)
        self.cycle_hk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cycle_hk_btn.setToolTip("Bind a gamepad combo or key to cycle profiles in-game (Esc to cancel)")
        self.cycle_hk_btn.clicked.connect(self._on_bind_profile_cycle_hotkey)
        cyc_row.addWidget(self.cycle_hk_btn)
        self.cycle_hk_clr_btn = QPushButton("×", pref_card)
        self.cycle_hk_clr_btn.setObjectName("SmallIconBtn")
        self.cycle_hk_clr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cycle_hk_clr_btn.setToolTip("Clear cycle hotkey")
        self.cycle_hk_clr_btn.clicked.connect(self._on_clear_profile_cycle_hotkey)
        cyc_row.addWidget(self.cycle_hk_clr_btn)
        pl.addLayout(cyc_row)

        upd_row = QHBoxLayout()
        ver_lbl = QLabel(f"HybriStick Linux  v{APP_VERSION}", pref_card)
        ver_lbl.setObjectName("MutedText")
        upd_row.addWidget(ver_lbl, 1)
        self.check_update_btn = QPushButton("Updates && Changelog", pref_card)
        self.check_update_btn.setObjectName("CompactBtn")
        self.check_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_update_btn.clicked.connect(self._on_check_updates)
        upd_row.addWidget(self.check_update_btn)
        pl.addLayout(upd_row)

        path_lbl = QLabel(f"Profiles directory: {self._profiles.profiles_dir}", pref_card)
        path_lbl.setObjectName("MutedText")
        path_lbl.setWordWrap(True)
        pl.addWidget(path_lbl)

        layout.addWidget(self.sec_hardware)
        return page

    # ------------------------------------------------------------------
    # System Tray
    # ------------------------------------------------------------------

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        tray = QSystemTrayIcon(self._app_icon, self)
        tray.setToolTip("HybriStick Linux")

        menu = QMenu(self)
        show_action = QAction("Show / Hide Window", menu)
        show_action.triggered.connect(self._toggle_window_visibility)
        menu.addAction(show_action)

        active_action = QAction("Active / Grab Controller", menu)
        active_action.setCheckable(True)
        active_action.setChecked(self._active)
        active_action.triggered.connect(self._on_tray_active_toggled)
        menu.addAction(active_action)

        menu.addSeparator()
        tray_hud_toggle = QAction("Toggle Gamepad HUD", menu)
        tray_hud_toggle.triggered.connect(lambda: self.hud_btn.toggle())
        menu.addAction(tray_hud_toggle)
        self._tray_hud_lock_action = QAction(
            "Unlock HUD Click-Through" if self._settings.get("hud_click_through", False) else "Lock HUD Click-Through",
            menu,
        )
        self._tray_hud_lock_action.triggered.connect(self.toggle_hud_click_through)
        menu.addAction(self._tray_hud_lock_action)

        self._tray_hud_style_menu = QMenu("HUD Style", menu)
        self._rebuild_tray_hud_styles()
        menu.addMenu(self._tray_hud_style_menu)

        prof_menu = QMenu("Switch Profile", menu)
        menu.addMenu(prof_menu)
        menu.addSeparator()

        quit_action = QAction("Quit (Ungrab && Exit)", menu)
        quit_action.triggered.connect(self.quit_application)
        menu.addAction(quit_action)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()

        self._tray = tray
        self._tray_active_action = active_action
        self._tray_profile_menu = prof_menu
        self._rebuild_tray_profiles()

    def _rebuild_tray_profiles(self) -> None:
        if self._tray_profile_menu is None:
            return
        self._tray_profile_menu.clear()
        for prof in self._profiles.list_profiles():
            act = QAction(prof.name, self._tray_profile_menu)
            act.setCheckable(True)
            act.setChecked(prof.name == self._current_profile_name)
            act.triggered.connect(lambda _checked=False, n=prof.name: self.load_profile_by_name(n))
            self._tray_profile_menu.addAction(act)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._toggle_window_visibility()

    def _toggle_window_visibility(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _hide_to_tray_or_minimize(self) -> None:
        if self._tray is not None and self._tray.isVisible():
            self.hide()
        else:
            self.showMinimized()

    def _on_tray_active_toggled(self, checked: bool) -> None:
        self.master_btn.setChecked(checked)
        self._on_master_toggled(checked)

    def _rebuild_tray_hud_styles(self) -> None:
        if not hasattr(self, "_tray_hud_style_menu"):
            return
        self._tray_hud_style_menu.clear()
        for skey, slabel in HUD_STYLES:
            sa = QAction(slabel, self._tray_hud_style_menu)
            sa.triggered.connect(lambda _c=False, k=skey: self._tray_pick_hud_style(k))
            self._tray_hud_style_menu.addAction(sa)
        custom_skins = dict(self._settings.get("hud_custom_skins") or {})
        if custom_skins:
            self._tray_hud_style_menu.addSeparator()
            for skey in sorted(custom_skins.keys()):
                sa = QAction(f"★ {skey.replace('custom:', '')}", self._tray_hud_style_menu)
                sa.triggered.connect(lambda _c=False, k=skey: self._tray_pick_hud_style(k))
                self._tray_hud_style_menu.addAction(sa)

    def _tray_pick_hud_style(self, style_k: str) -> None:
        idx = self.hud_style_combo.findData(style_k)
        if idx >= 0:
            self.hud_style_combo.setCurrentIndex(idx)
        else:
            self._settings["hud_style"] = style_k
            self._profiles.save_settings({"hud_style": style_k})
            if self._hud is not None:
                self._hud.set_style_key(style_k)

    # ------------------------------------------------------------------
    # State & Config Synchronization
    # ------------------------------------------------------------------

    def _active_stick_config(self) -> StickConfig:
        return self._left_cfg if self._editing_stick == "left" else self._right_cfg

    def _set_active_stick_config(self, cfg: StickConfig) -> None:
        if self._editing_stick == "left":
            self._left_cfg = cfg
        else:
            self._right_cfg = cfg

    def _sync_controls_from_active_stick(self) -> None:
        cfg = self._active_stick_config()
        self._syncing_controls = True
        try:
            self.inner_shape_seg.set_current_key(cfg.inner_shape, emit=False)
            self.inner_dz_slider.set_value(cfg.inner_deadzone, emit=False)
            self.inner_blend_slider.set_value(cfg.inner_hybrid_blend, emit=False)
            self.anti_dz_slider.set_value(cfg.anti_deadzone, emit=False)

            self.outer_shape_seg.set_current_key(cfg.outer_shape, emit=False)
            self.sq_blend_slider.set_value(cfg.square_blend, emit=False)
            self.sq_width_slider.set_value(cfg.square_edge_width, emit=False)
            self.outer_dz_slider.set_value(cfg.outer_deadzone, emit=False)

            self.curve_mode_seg.set_current_key(cfg.curve_mode, emit=False)
            self.curve_exp_slider.set_value(cfg.curve_exponent, emit=False)
            self.sep_xy_curve_toggle.blockSignals(True)
            self.sep_xy_curve_toggle.setChecked(cfg.use_separate_xy_curves)
            self.sep_xy_curve_toggle.blockSignals(False)
            self.curve_exp_x_slider.set_value(cfg.curve_exponent_x, emit=False)
            self.curve_exp_y_slider.set_value(cfg.curve_exponent_y, emit=False)

            self.x_scale_slider.set_value(cfg.x_outer_scale, emit=False)
            self.y_scale_slider.set_value(cfg.y_outer_scale, emit=False)
            self.rotation_slider.set_value(cfg.rotation_deg, emit=False)
            for sp, val in (
                (self.sens_px_spin, cfg.sens_pos_x),
                (self.sens_nx_spin, cfg.sens_neg_x),
                (self.sens_py_spin, cfg.sens_pos_y),
                (self.sens_ny_spin, cfg.sens_neg_y),
            ):
                sp.blockSignals(True)
                sp.setValue(val)
                sp.blockSignals(False)
            self.drift_guard_toggle.blockSignals(True)
            self.drift_guard_toggle.setChecked(cfg.live_drift_guard)
            self.drift_guard_toggle.blockSignals(False)
            self.mode_shift_toggle.blockSignals(True)
            self.mode_shift_toggle.setChecked(self._mode_shift_cfg.enabled)
            self.mode_shift_toggle.blockSignals(False)
            msi = self.mode_shift_btn_combo.findData(self._mode_shift_cfg.trigger_code)
            if msi >= 0:
                self.mode_shift_btn_combo.blockSignals(True)
                self.mode_shift_btn_combo.setCurrentIndex(msi)
                self.mode_shift_btn_combo.blockSignals(False)
            self.ms_curve_slider.set_value(self._mode_shift_cfg.left_stick.curve_exponent, emit=False)
            self.ms_diag_slider.set_value(self._mode_shift_cfg.left_stick.diagonal_stability, emit=False)
            self._rebuild_button_chord_rows()
            self.invert_x_toggle.blockSignals(True)
            self.invert_x_toggle.setChecked(cfg.invert_x)
            self.invert_x_toggle.blockSignals(False)
            self.invert_y_toggle.blockSignals(True)
            self.invert_y_toggle.setChecked(cfg.invert_y)
            self.invert_y_toggle.blockSignals(False)
            self.swap_sticks_toggle.blockSignals(True)
            self.swap_sticks_toggle.setChecked(self._swap_sticks)
            self.swap_sticks_toggle.blockSignals(False)
            self.diag_stab_slider.set_value(cfg.diagonal_stability, emit=False)
            self.cardinal_snap_toggle.blockSignals(True)
            self.cardinal_snap_toggle.setChecked(cfg.cardinal_snap_enabled)
            self.cardinal_snap_toggle.blockSignals(False)
            self.cardinal_thresh_slider.set_value(cfg.cardinal_snap_threshold, emit=False)
            self.cardinal_h_slider.set_value(cfg.cardinal_snap_h_deg, emit=False)
            self.cardinal_v_slider.set_value(cfg.cardinal_snap_v_deg, emit=False)
            self.center_smooth_slider.set_value(cfg.center_smoothing, emit=False)
            self.outer_smooth_slider.set_value(cfg.outer_smoothing, emit=False)
            self.anti_snapback_toggle.blockSignals(True)
            self.anti_snapback_toggle.setChecked(cfg.anti_snapback_enabled)
            self.anti_snapback_toggle.blockSignals(False)
            self.anti_snapback_ms_slider.set_value(cfg.anti_snapback_ms, emit=False)
            self.anti_snapback_thresh_slider.set_value(cfg.anti_snapback_threshold, emit=False)

            self.right_enable_toggle.blockSignals(True)
            self.right_enable_toggle.setChecked(self._right_enabled)
            self.right_enable_toggle.blockSignals(False)
        finally:
            self._syncing_controls = False

        self._sync_stall_controls()
        self._sync_trigger_controls()
        self._rebuild_button_remap_rows()
        self._update_calibration_labels()
        self._update_control_enablement()
        self._active_lut = build_curve_lut(cfg)
        self.visualizer.set_config(cfg)
        self.curve_widget.set_config(cfg)

    def _sync_stall_controls(self) -> None:
        st = self._stall_cfg
        self._syncing_controls = True
        try:
            self.stall_enable_toggle.blockSignals(True)
            self.stall_enable_toggle.setChecked(st.enabled)
            self.stall_enable_toggle.blockSignals(False)
            self.stall_mode_seg.set_current_key(st.mode, emit=False)
            self.stall_duration_slider.set_value(st.duration_ms, emit=False)
            self.stall_held_toggle.blockSignals(True)
            self.stall_held_toggle.setChecked(st.active_while_held)
            self.stall_held_toggle.blockSignals(False)
            self.stall_swallow_toggle.blockSignals(True)
            self.stall_swallow_toggle.setChecked(st.swallow_button)
            self.stall_swallow_toggle.blockSignals(False)
        finally:
            self._syncing_controls = False
        self._update_stall_bind_label()

    def _update_stall_bind_label(self) -> None:
        if self._binding_stall_btn:
            self.stall_bind_btn.setText("Listening... Press any gamepad button")
            return
        if self._stall_cfg.button_code >= 0 and self._stall_cfg.button_name:
            self.stall_bind_btn.setText(self._stall_cfg.button_name)
        elif self._stall_cfg.button_code >= 0:
            self.stall_bind_btn.setText(f"KEY_{self._stall_cfg.button_code}")
        else:
            self.stall_bind_btn.setText("Click to Bind Gamepad Button...")

    def _on_stall_bind_clicked(self) -> None:
        if self._binding_stall_btn:
            self._binding_stall_btn = False
            self._worker.cancel_button_capture()
        else:
            self._binding_stall_btn = True
            self._worker.start_button_capture()
        self._update_stall_bind_label()

    def _on_stall_clear_clicked(self) -> None:
        self._binding_stall_btn = False
        self._worker.cancel_button_capture()
        self._stall_cfg = replace(self._stall_cfg, button_code=-1, button_name="")
        self._update_stall_bind_label()
        self._update_control_enablement()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _on_stall_control_changed(self, _value=None) -> None:
        if self._syncing_controls:
            return
        self._stall_cfg = StallSuppressorConfig(
            enabled=self.stall_enable_toggle.isChecked(),
            button_code=self._stall_cfg.button_code,
            button_name=self._stall_cfg.button_name,
            mode=self.stall_mode_seg.current_key(),
            duration_ms=self.stall_duration_slider.value(),
            active_while_held=self.stall_held_toggle.isChecked(),
            swallow_button=self.stall_swallow_toggle.isChecked(),
        )
        self._update_control_enablement()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _update_control_enablement(self) -> None:
        cfg = self._active_stick_config()
        stick_editable = self._editing_stick == "left" or self._right_enabled

        for card in (
            self._inner_card,
            self._cal_card,
            self._outer_card,
            self._curve_card,
            self._axis_card,
            self._diag_card,
            self._cardinal_card,
            self._smoothing_card,
        ):
            card.setEnabled(stick_editable)

        # Conditional enablement inside active stick cards.
        self.inner_blend_slider.setEnabled(stick_editable and cfg.inner_shape == "hybrid")
        hybrid_outer = stick_editable and cfg.outer_shape == "hybrid"
        self.sq_blend_slider.setEnabled(hybrid_outer)
        self.sq_width_slider.setEnabled(hybrid_outer)
        self.curve_exp_slider.setEnabled(stick_editable and cfg.curve_mode == "power" and not cfg.use_separate_xy_curves)
        self.curve_exp_x_slider.setEnabled(stick_editable and cfg.use_separate_xy_curves)
        self.curve_exp_y_slider.setEnabled(stick_editable and cfg.use_separate_xy_curves)

        snap_active = stick_editable and cfg.cardinal_snap_enabled
        self.cardinal_thresh_slider.setEnabled(snap_active)
        self.cardinal_h_slider.setEnabled(snap_active)
        self.cardinal_v_slider.setEnabled(snap_active)
        sb_active = stick_editable and cfg.anti_snapback_enabled
        self.anti_snapback_ms_slider.setEnabled(sb_active)
        self.anti_snapback_thresh_slider.setEnabled(sb_active)
        if cfg.cardinal_snap_enabled:
            _set_pill_state(self.cardinal_snap_pill, "ACTIVE", "ok")
        else:
            _set_pill_state(self.cardinal_snap_pill, "OFF", "")

        st_on = self._stall_cfg.enabled
        self.stall_bind_btn.setEnabled(st_on)
        self.stall_clear_btn.setEnabled(st_on and self._stall_cfg.button_code >= 0)
        self.stall_mode_seg.setEnabled(st_on)
        self.stall_duration_slider.setEnabled(st_on)
        self.stall_held_toggle.setEnabled(st_on)
        self.stall_swallow_toggle.setEnabled(st_on)
        if st_on and self._stall_cfg.button_code >= 0:
            _set_pill_state(self.stall_status_pill, "ACTIVE", "ok")
        elif st_on:
            _set_pill_state(self.stall_status_pill, "UNBOUND", "warn")
        else:
            _set_pill_state(self.stall_status_pill, "OFF", "")

        if cfg.center_smoothing <= 1e-6 and cfg.outer_smoothing <= 1e-6:
            _set_pill_state(self.smoothing_pill, "ZERO-LAG RAW", "raw")
        else:
            _set_pill_state(self.smoothing_pill, "FILTER ACTIVE", "warn")

        tab_key = self.tab_bar.current_key()
        self.right_stick_banner.setVisible(
            self._editing_stick == "right" and tab_key not in ("macros", "profiles")
        )

    def _mark_profile_dirty(self, dirty: bool) -> None:
        self._profile_dirty = bool(dirty)
        if hasattr(self, "btn_prof_save"):
            self.btn_prof_save.setText("● Save" if self._profile_dirty else "Save")
        if hasattr(self, "btn_prof_revert"):
            self.btn_prof_revert.setEnabled(self._profile_dirty)
        if self._profile_dirty and not self._in_undo_redo and not self._syncing_controls:
            self._undo_coalesce_timer.start()

    def _setup_shortcuts(self) -> None:
        sc_undo = QShortcut(QKeySequence.StandardKey.Undo, self)
        sc_undo.activated.connect(self.undo)
        sc_redo = QShortcut(QKeySequence.StandardKey.Redo, self)
        sc_redo.activated.connect(self.redo)
        sc_redo_alt = QShortcut(QKeySequence("Ctrl+Y"), self)
        sc_redo_alt.activated.connect(self.redo)
        sc_save = QShortcut(QKeySequence.StandardKey.Save, self)
        sc_save.activated.connect(self._save_current_profile)
        sc_cmd = QShortcut(QKeySequence("Ctrl+K"), self)
        sc_cmd.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_cmd.activated.connect(self.open_command_palette)
        sc_hud = QShortcut(QKeySequence("Ctrl+Shift+H"), self)
        sc_hud.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_hud.activated.connect(lambda: self.hud_btn.toggle())
        sc_mini = QShortcut(QKeySequence("Ctrl+M"), self)
        sc_mini.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_mini.activated.connect(lambda: self.mini_btn.toggle())

    def _capture_ui_state(self) -> Profile:
        return self._build_profile_from_ui(self._current_profile_name or "Untitled")

    def _reset_undo_history(self) -> None:
        self._undo_coalesce_timer.stop()
        self._undo_stack = [self._capture_ui_state()]
        self._redo_stack.clear()

    def _commit_undo_snapshot(self) -> None:
        if self._in_undo_redo:
            return
        snap = self._capture_ui_state()
        if self._undo_stack and self._undo_stack[-1] == snap:
            return
        self._undo_stack.append(snap)
        if len(self._undo_stack) > 40:
            self._undo_stack = self._undo_stack[-40:]
        self._redo_stack.clear()

    def _apply_profile_state(self, prof: Profile) -> None:
        self._in_undo_redo = True
        try:
            self._left_cfg = prof.left_stick
            self._right_cfg = prof.right_stick
            self._right_enabled = prof.right_stick_enabled
            self._stall_cfg = prof.stall_suppressor
            self._lt_cfg = prof.lt_trigger
            self._rt_cfg = prof.rt_trigger
            self._button_remaps = dict(prof.button_remaps)
            self._mode_shift_cfg = prof.mode_shift
            self._button_chords = list(prof.button_chords)
            self._swap_sticks = prof.swap_sticks
            self._sync_controls_from_active_stick()
            self._apply_pipeline_to_worker()
            self._mark_profile_dirty(len(self._undo_stack) > 1)
        finally:
            self._in_undo_redo = False

    def undo(self) -> bool:
        if self._undo_coalesce_timer.isActive():
            self._undo_coalesce_timer.stop()
            self._commit_undo_snapshot()
        if len(self._undo_stack) <= 1:
            return False
        current = self._undo_stack.pop()
        self._redo_stack.append(current)
        self._apply_profile_state(self._undo_stack[-1])
        self.show_toast("Undid change (Ctrl+Z)", "info")
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        nxt = self._redo_stack.pop()
        self._undo_stack.append(nxt)
        self._apply_profile_state(nxt)
        self.show_toast("Redid change (Ctrl+Y)", "info")
        return True

    def _revert_current_profile(self) -> None:
        if not self._current_profile_name:
            return
        self.load_profile_by_name(self._current_profile_name)
        self.show_toast(f"Reverted '{self._current_profile_name}'", "info")

    def _on_active_macros_changed(self, active_names: list) -> None:
        name = str(active_names[0]) if active_names else ""
        self._active_macro_label = name
        self.visualizer.set_active_macro_name(name)

    def _restore_window_state(self) -> None:
        w = int(self._settings.get("window_width") or 0)
        h = int(self._settings.get("window_height") or 0)
        if w >= 960 and h >= 640:
            self.resize(w, h)
        wx = self._settings.get("window_x")
        wy = self._settings.get("window_y")
        if isinstance(wx, int) and isinstance(wy, int):
            screens = QApplication.screens()
            rects = [
                (s.availableGeometry().x(), s.availableGeometry().y(), s.availableGeometry().width(), s.availableGeometry().height())
                for s in screens
            ]
            cx, cy = clamp_rect_to_screens(wx, wy, self.width(), self.height(), rects)
            self.move(cx, cy)
        last_tab = str(self._settings.get("last_tab") or "deadzone")
        if last_tab in ("deadzone", "curve", "smoothing", "macros", "profiles"):
            self.tab_bar.set_current_key(last_tab, emit=True)

    def _save_window_state(self) -> None:
        if self._mini_mode:
            return
        geo = self.geometry()
        self._settings["window_width"] = int(geo.width())
        self._settings["window_height"] = int(geo.height())
        self._settings["window_x"] = int(geo.x())
        self._settings["window_y"] = int(geo.y())
        self._settings["last_tab"] = self.tab_bar.current_key()
        self._profiles.save_settings(self._settings)

    def _show_profile_feedback(self, message: str) -> None:
        if hasattr(self, "profile_feedback_lbl"):
            self.profile_feedback_lbl.setText(message)
            self.profile_feedback_lbl.setVisible(True)
            self._profile_feedback_timer.start()

    def _clear_profile_feedback(self) -> None:
        if hasattr(self, "profile_feedback_lbl"):
            self.profile_feedback_lbl.setVisible(False)
            self.profile_feedback_lbl.setText("")

    def _apply_pipeline_to_worker(self) -> None:
        pipeline = PipelineConfig.build(
            left=self._left_cfg,
            right=self._right_cfg,
            right_stick_enabled=self._right_enabled,
            stall_suppressor=self._stall_cfg,
            lt_trigger=self._lt_cfg,
            rt_trigger=self._rt_cfg,
            button_remaps=self._button_remaps,
            swap_sticks=self._swap_sticks,
            mode_shift=self._mode_shift_cfg,
            button_chords=self._button_chords,
        )
        self._active_lut = pipeline.left_lut if self._editing_stick == "left" else pipeline.right_lut
        self._worker.set_config(pipeline)
        if self._worker2 is not None:
            self._worker2.set_config(pipeline)
        if self._hud is not None:
            self._hud.set_inner_deadzone_hint(self._left_cfg.inner_deadzone)

    def _on_control_changed(self, _value=None) -> None:
        if self._syncing_controls:
            return
        prev = self._active_stick_config()
        updated = StickConfig(
            inner_shape=self.inner_shape_seg.current_key(),
            inner_deadzone=self.inner_dz_slider.value(),
            inner_hybrid_blend=self.inner_blend_slider.value(),
            outer_deadzone=self.outer_dz_slider.value(),
            outer_shape=self.outer_shape_seg.current_key(),
            square_blend=self.sq_blend_slider.value(),
            square_edge_width=self.sq_width_slider.value(),
            x_outer_scale=self.x_scale_slider.value(),
            y_outer_scale=self.y_scale_slider.value(),
            diagonal_stability=self.diag_stab_slider.value(),
            cardinal_snap_enabled=self.cardinal_snap_toggle.isChecked(),
            cardinal_snap_threshold=self.cardinal_thresh_slider.value(),
            cardinal_snap_h_deg=self.cardinal_h_slider.value(),
            cardinal_snap_v_deg=self.cardinal_v_slider.value(),
            center_smoothing=self.center_smooth_slider.value(),
            outer_smoothing=self.outer_smooth_slider.value(),
            curve_mode=self.curve_mode_seg.current_key(),
            curve_exponent=self.curve_exp_slider.value(),
            use_separate_xy_curves=self.sep_xy_curve_toggle.isChecked(),
            curve_exponent_x=self.curve_exp_x_slider.value(),
            curve_exponent_y=self.curve_exp_y_slider.value(),
            curve_points=prev.curve_points,
            anti_deadzone=self.anti_dz_slider.value(),
            center_offset_x=prev.center_offset_x,
            center_offset_y=prev.center_offset_y,
            outer_reach_x=prev.outer_reach_x,
            outer_reach_y=prev.outer_reach_y,
            reach_neg_x=prev.reach_neg_x,
            reach_neg_y=prev.reach_neg_y,
            sens_pos_x=self.sens_px_spin.value(),
            sens_neg_x=self.sens_nx_spin.value(),
            sens_pos_y=self.sens_py_spin.value(),
            sens_neg_y=self.sens_ny_spin.value(),
            rotation_deg=self.rotation_slider.value(),
            live_drift_guard=self.drift_guard_toggle.isChecked(),
            anti_snapback_enabled=self.anti_snapback_toggle.isChecked(),
            anti_snapback_ms=self.anti_snapback_ms_slider.value(),
            anti_snapback_threshold=self.anti_snapback_thresh_slider.value(),
            invert_x=self.invert_x_toggle.isChecked(),
            invert_y=self.invert_y_toggle.isChecked(),
        )
        self._set_active_stick_config(updated)
        self._update_control_enablement()
        self._mark_profile_dirty(True)
        self.visualizer.set_config(updated)
        self.curve_widget.set_config(updated)
        self._apply_pipeline_to_worker()

    def _on_curve_exponent_changed(self, val: float) -> None:
        if self._syncing_controls:
            return
        self.curve_mode_seg.set_current_key("power", emit=False)
        cfg = replace(self._active_stick_config(), curve_mode="power", curve_exponent=val)
        self._set_active_stick_config(cfg)
        self._update_control_enablement()
        self._mark_profile_dirty(True)
        self.curve_widget.set_config(cfg)
        self.visualizer.set_config(cfg)
        self._apply_pipeline_to_worker()

    def _on_curve_points_dragged(self, points: tuple) -> None:
        cfg = replace(
            self._active_stick_config(),
            curve_mode="custom",
            curve_points=tuple((float(x), float(y)) for x, y in points),
        )
        self._set_active_stick_config(cfg)
        self._syncing_controls = True
        self.curve_mode_seg.set_current_key("custom", emit=False)
        self._syncing_controls = False
        self._update_control_enablement()
        self._mark_profile_dirty(True)
        self.curve_widget.set_config(cfg)
        self.visualizer.set_config(cfg)
        self._apply_pipeline_to_worker()

    def _apply_power_preset(self, exp: float) -> None:
        cfg = replace(self._active_stick_config(), curve_mode="power", curve_exponent=exp)
        self._set_active_stick_config(cfg)
        self._sync_controls_from_active_stick()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _apply_dynamic_s_curve(self) -> None:
        cfg = replace(
            self._active_stick_config(),
            curve_mode="custom",
            curve_points=((0.25, 0.17), (0.50, 0.50), (0.75, 0.85)),
        )
        self._set_active_stick_config(cfg)
        self._sync_controls_from_active_stick()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _reset_curve_linear(self) -> None:
        cfg = replace(
            self._active_stick_config(),
            curve_mode="power",
            curve_exponent=1.00,
            curve_points=DEFAULT_CURVE_POINTS,
        )
        self._set_active_stick_config(cfg)
        self._sync_controls_from_active_stick()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _reset_axis_scales(self) -> None:
        cfg = replace(self._active_stick_config(), x_outer_scale=1.00, y_outer_scale=1.00)
        self._set_active_stick_config(cfg)
        self._sync_controls_from_active_stick()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _on_stick_selected(self, key: str) -> None:
        self._editing_stick = key
        self._sim_proc.reset()
        self.visualizer.clear_trail()
        self._sync_controls_from_active_stick()

    def _on_tab_changed(self, key: str) -> None:
        order = {"deadzone": 0, "curve": 1, "smoothing": 2, "macros": 3, "profiles": 4}
        self.tab_stack.setCurrentIndex(order.get(key, 0))
        self.right_stick_banner.setVisible(
            self._editing_stick == "right" and key not in ("macros", "profiles")
        )

    def _on_right_stick_enabled_toggled(self, checked: bool) -> None:
        self._right_enabled = bool(checked)
        self._update_control_enablement()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _on_master_toggled(self, checked: bool) -> None:
        self._active = bool(checked)
        self._worker.set_active(self._active)
        if self._tray_active_action is not None:
            self._tray_active_action.blockSignals(True)
            self._tray_active_action.setChecked(self._active)
            self._tray_active_action.blockSignals(False)
        self._update_master_label(self._worker.get_snapshot())

    def _on_grab_toggled(self, checked: bool) -> None:
        self._exclusive_grab = bool(checked)
        self._worker.set_exclusive_grab(self._exclusive_grab)
        self._profiles.save_settings({"exclusive_grab": self._exclusive_grab})

    def _on_minimize_to_tray_toggled(self, checked: bool) -> None:
        self._minimize_to_tray = bool(checked)
        self._profiles.save_settings({"minimize_to_tray": self._minimize_to_tray})

    def _on_autostart_toggled(self, checked: bool) -> None:
        self._autostart_enabled = bool(checked)
        self._profiles.save_settings({"autostart": self._autostart_enabled})
        sync_autostart_entry(self._autostart_enabled)
        self.show_toast(
            "Autostart on login enabled." if checked else "Autostart on login disabled.",
            "ok" if checked else "info",
        )

    def show_toast(self, message: str, level: str = "info") -> None:
        if hasattr(self, "toast_banner"):
            self.toast_banner.show_message(message, level)
            self._toast_timer.start()

    def _hide_toast(self) -> None:
        if hasattr(self, "toast_banner"):
            self.toast_banner.setVisible(False)

    def _on_mini_mode_toggled(self, checked: bool) -> None:
        self._mini_mode = bool(checked)
        self._right_panel.setVisible(not self._mini_mode)
        for w in self._header_hide_in_mini:
            w.setVisible(not self._mini_mode)
        if hasattr(self, "_vis_title_lbl"):
            self._vis_title_lbl.setVisible(not self._mini_mode)
        self.status_message_lbl.setVisible(not self._mini_mode)
        self.badge_mag.setVisible(not self._mini_mode)
        self.badge_hz.setVisible(not self._mini_mode)
        if self._mini_mode:
            self._saved_diag_visible = self.diag_btn.isChecked()
            self.diag_bar.setVisible(False)
            self.lab_bar.setVisible(False)
            self.sparkline.setVisible(False)
            self._saved_normal_size = self.size()
            self.visualizer.setMinimumSize(280, 280)
            self.setMinimumSize(460, 540)
            self.resize(476, 580)
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.show()
        else:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
            self.visualizer.setMinimumSize(340, 340)
            self.setMinimumSize(1020, 680)
            if self._saved_normal_size is not None:
                self.resize(self._saved_normal_size)
            if self._saved_diag_visible:
                self.diag_bar.setVisible(True)
                self.lab_bar.setVisible(True)
                self.sparkline.setVisible(True)
            self.show()

    def _on_ghost_toggled(self, checked: bool) -> None:
        self.visualizer.set_show_ghost(bool(checked))
        self.reset_peak_btn.setVisible(bool(checked))

    def _on_reset_peak_reach(self) -> None:
        self._worker.reset_peak_reach()
        self.visualizer.set_peak_reach(0.0)
        self.show_toast("Peak physical reach reset — rotate stick in a full circle to measure.", "info")

    def _update_calibration_labels(self) -> None:
        cfg = self._active_stick_config()
        self.cal_summary_lbl.setText(
            f"Center offset: ({cfg.center_offset_x:+.3f}, {cfg.center_offset_y:+.3f})  ·  "
            f"Outer reach: ({cfg.outer_reach_x:.2f}, {cfg.outer_reach_y:.2f})"
        )
        if cfg._has_calibration:
            _set_pill_state(self.cal_status_pill, "CALIBRATED", "ok")
        else:
            _set_pill_state(self.cal_status_pill, "DEFAULT", "")

    def _on_calibrate_center(self) -> None:
        snap = self._worker.get_snapshot()
        rx, ry = (snap.raw_lx, snap.raw_ly) if self._editing_stick == "left" else (snap.raw_rx, snap.raw_ry)
        ox = max(-0.25, min(0.25, rx))
        oy = max(-0.25, min(0.25, ry))
        cfg = replace(self._active_stick_config(), center_offset_x=round(ox, 4), center_offset_y=round(oy, 4))
        self._set_active_stick_config(cfg)
        self._update_calibration_labels()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()
        self.show_toast(f"Center calibrated to ({ox:+.3f}, {oy:+.3f}).", "ok")

    def _on_calibrate_reach(self) -> None:
        snap = self._worker.get_snapshot()
        peak = snap.peak_lr if self._editing_stick == "left" else snap.peak_rr
        if peak < 0.70:
            self.show_toast("Rotate your stick in a full 360° circle first (peak < 0.70).", "warn")
            return
        reach = round(max(0.70, min(1.05, peak)), 4)
        cfg = replace(self._active_stick_config(), outer_reach_x=reach, outer_reach_y=reach)
        self._set_active_stick_config(cfg)
        self._update_calibration_labels()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()
        self.show_toast(f"Outer reach normalized to {reach:.2f}.", "ok")

    def _on_reset_calibration(self) -> None:
        cfg = replace(
            self._active_stick_config(),
            center_offset_x=0.0,
            center_offset_y=0.0,
            outer_reach_x=1.0,
            outer_reach_y=1.0,
        )
        self._set_active_stick_config(cfg)
        self._update_calibration_labels()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()
        self.show_toast("Stick calibration reset to defaults.", "info")

    def _active_trigger_cfg(self) -> TriggerConfig:
        return self._lt_cfg if self._editing_trigger == "lt" else self._rt_cfg

    def _sync_trigger_controls(self) -> None:
        tcfg = self._active_trigger_cfg()
        self._syncing_controls = True
        try:
            self.trig_in_dz.set_value(tcfg.inner_deadzone, emit=False)
            self.trig_out_dz.set_value(tcfg.outer_deadzone, emit=False)
            self.trig_hair_toggle.blockSignals(True)
            self.trig_hair_toggle.setChecked(tcfg.hair_trigger)
            self.trig_hair_toggle.blockSignals(False)
            self.trig_hair_thresh.set_value(tcfg.hair_threshold, emit=False)
            self.trig_curve_exp.set_value(tcfg.curve_exponent, emit=False)
        finally:
            self._syncing_controls = False
        self.trig_hair_thresh.setEnabled(tcfg.hair_trigger)
        self.trig_curve_exp.setEnabled(not tcfg.hair_trigger)

    def _on_trigger_selected(self, key: str) -> None:
        self._editing_trigger = key
        self._sync_trigger_controls()

    def _on_trigger_changed(self, _val=None) -> None:
        if self._syncing_controls:
            return
        updated = TriggerConfig(
            inner_deadzone=self.trig_in_dz.value(),
            outer_deadzone=self.trig_out_dz.value(),
            hair_trigger=self.trig_hair_toggle.isChecked(),
            hair_threshold=self.trig_hair_thresh.value(),
            curve_exponent=self.trig_curve_exp.value(),
        )
        if self._editing_trigger == "lt":
            self._lt_cfg = updated
        else:
            self._rt_cfg = updated
        self.trig_hair_thresh.setEnabled(updated.hair_trigger)
        self.trig_curve_exp.setEnabled(not updated.hair_trigger)
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _rebuild_button_remap_rows(self) -> None:
        while self._remap_rows_layout.count():
            item = self._remap_rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not self._button_remaps:
            lbl = QLabel("No button remaps active (1:1 Xbox passthrough).")
            lbl.setObjectName("MutedText")
            self._remap_rows_layout.addWidget(lbl)
            return
        for src, dst in sorted(self._button_remaps.items()):
            row_w = QWidget()
            r = QHBoxLayout(row_w)
            r.setContentsMargins(2, 1, 2, 1)
            r.setSpacing(6)
            lbl = QLabel(f"{button_code_name(src)}  →  {button_code_name(dst)}", row_w)
            lbl.setObjectName("MonoValue")
            r.addWidget(lbl, 1)
            rm = QPushButton("×", row_w)
            rm.setObjectName("SmallIconBtn")
            rm.setCursor(Qt.CursorShape.PointingHandCursor)
            rm.clicked.connect(lambda _c=False, s=src: self._on_remove_button_remap(s))
            r.addWidget(rm)
            self._remap_rows_layout.addWidget(row_w)

    def _on_add_button_remap(self) -> None:
        src = int(self.remap_src_combo.currentData())
        dst = int(self.remap_dst_combo.currentData())
        if src == dst:
            self._button_remaps.pop(src, None)
        else:
            self._button_remaps[src] = dst
        self._rebuild_button_remap_rows()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _on_remove_button_remap(self, src: int) -> None:
        self._button_remaps.pop(src, None)
        self._rebuild_button_remap_rows()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _import_profile_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Profile JSON", "", "JSON Files (*.json)")
        if not path:
            return
        try:
            prof = self._profiles.import_profile_from_file(Path(path))
            self.load_profile_by_name(prof.name)
            self.show_toast(f"Imported profile '{prof.name}'.", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))

    def _export_profile_json(self) -> None:
        name = self._selected_list_profile_name() or self._current_profile_name
        if not name:
            return
        default_file = f"{name.lower().replace(' ', '-')}.json"
        path, _ = QFileDialog.getSaveFileName(self, "Export Profile JSON", default_file, "JSON Files (*.json)")
        if not path:
            return
        try:
            self._profiles.export_profile_to_file(name, Path(path))
            self.show_toast(f"Exported '{name}' to {Path(path).name}.", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))

    def _on_check_updates(self) -> None:
        dlg = ReleaseUpdatesDialog(
            current_version=APP_VERSION,
            on_restart_requested=self._restart_after_upgrade,
            parent=self,
        )
        dlg.exec()

    def _restart_after_upgrade(self) -> None:
        import subprocess
        launcher = Path.home() / ".local" / "bin" / "hybristick-linux"
        if launcher.exists():
            subprocess.Popen([str(launcher)], start_new_session=True)
        self.quit_application()

    def _on_diag_toggled(self, checked: bool) -> None:
        self.visualizer.set_circularity_mode(checked)
        self.diag_bar.setVisible(checked)
        self.lab_bar.setVisible(checked)
        self.sparkline.setVisible(checked)
        if checked:
            self._on_reset_diag()

    def _on_heatmap_toggled(self, checked: bool) -> None:
        self.visualizer.set_heatmap_mode(checked)

    def _on_reset_diag(self) -> None:
        self.visualizer.reset_circularity()
        self.visualizer.reset_heatmap()
        self.sparkline.clear()
        self._hz_min = 0.0
        self._hz_max = 0.0
        self._hz_sum = 0.0
        self._hz_count = 0
        self.diag_err_lbl.setText("CIRC ERR: -- (0/72)")
        self.diag_hz_lbl.setText("HZ: -- / -- / --")

    def _on_match_window_edited(self, text: str) -> None:
        self._match_window = text.strip()
        self._mark_profile_dirty(True)

    def _on_auto_switch_toggled(self, checked: bool) -> None:
        self._auto_switch_enabled = bool(checked)
        self._settings["auto_switch_profiles"] = self._auto_switch_enabled
        self._profiles.save_settings(self._settings)
        if self._auto_switch_enabled:
            self._auto_switch_timer.start()
            self.show_toast("Auto-Switch Profiles by Focused Game enabled.", "ok")
        else:
            self._auto_switch_timer.stop()
            self._auto_switched_from_default = False

    def _check_auto_profile_switch(self) -> None:
        hud_focus_only = bool(self._settings.get("hud_focus_only", False))
        if not self._auto_switch_enabled and not hud_focus_only:
            return
        win_text = self._window_probe.get_focused_window_text()
        if hud_focus_only and self._hud is not None:
            kw = str(self._settings.get("hud_focus_keywords") or "rocket league,rocketleague")
            focused = bool(win_text and match_window_pattern(win_text, kw))
            self._hud.set_focus_suppressed(not focused)
        if not self._auto_switch_enabled or self._profile_dirty:
            return
        matched_name = ""
        if win_text:
            for prof in self._profiles.list_profiles():
                if prof.match_window and match_window_pattern(win_text, prof.match_window):
                    matched_name = prof.name
                    break
        if matched_name:
            if matched_name != self._current_profile_name:
                self._auto_switched_from_default = True
                self.load_profile_by_name(matched_name)
                self.show_toast(f"Auto-switched profile → {matched_name}", "info")
        elif self._auto_switched_from_default:
            default_name = self._profiles.get_default_profile_name()
            self._auto_switched_from_default = False
            if default_name and default_name != self._current_profile_name:
                self.load_profile_by_name(default_name)

    def _format_cycle_hotkey(self) -> str:
        if not self._profile_cycle_hotkey:
            return "Unbound"
        return " + ".join(macro_display_label(t) for t in self._profile_cycle_hotkey)

    def _sync_profile_cycle_hotkey(self) -> None:
        if self._macro_engine is not None:
            self._macro_engine.set_profile_cycle_hotkey(
                self._profile_cycle_hotkey,
                callback=self._profile_cycle_sig.emit,
            )
        if hasattr(self, "cycle_hk_btn"):
            self.cycle_hk_btn.setText(self._format_cycle_hotkey())

    def _on_bind_profile_cycle_hotkey(self) -> None:
        if self._macro_engine is None:
            return
        self.cycle_hk_btn.setText("Press combo...")
        self._macro_engine.start_capture("profile_cycle_hotkey", allow_combo=True)

    def _on_profile_cycle_hotkey_captured(self, tokens: list) -> None:
        self._profile_cycle_hotkey = [str(t) for t in tokens if t]
        self._settings["profile_cycle_hotkey"] = self._profile_cycle_hotkey
        self._profiles.save_settings(self._settings)
        self._sync_profile_cycle_hotkey()
        self.show_toast(f"Profile cycle hotkey bound to {self._format_cycle_hotkey()}", "ok")

    def _on_profile_cycle_capture_cancelled(self) -> None:
        self.cycle_hk_btn.setText(self._format_cycle_hotkey())

    def _on_clear_profile_cycle_hotkey(self) -> None:
        self._profile_cycle_hotkey = []
        self._settings["profile_cycle_hotkey"] = []
        self._profiles.save_settings(self._settings)
        self._sync_profile_cycle_hotkey()
        self.show_toast("Cleared profile cycle hotkey.", "info")

    def cycle_next_profile(self) -> str:
        profs = self._profiles.list_profiles()
        if not profs:
            return ""
        names = [p.name for p in profs]
        try:
            idx = (names.index(self._current_profile_name) + 1) % len(names)
        except ValueError:
            idx = 0
        nxt = names[idx]
        self.load_profile_by_name(nxt)
        if self._macro_engine is not None and self._macro_engine.sound is not None:
            if self._macro_config is None or self._macro_config.get_settings().get("sound_cues", True):
                self._macro_engine.sound.play(True)
        if bool(self._settings.get("haptic_profile_pulse", True)):
            self._worker.pulse_rumble(duration_ms=55)
        self.show_toast(f"Switched profile → {nxt}", "info")
        return nxt

    def _get_speedflip_checks(self) -> list[tuple[str, str, bool]]:
        checks: list[tuple[str, str, bool]] = []
        checks.append((
            "Exclusive Grab (EVIOCGRAB)",
            "Hides physical controller so Rocket League only reads the tuned virtual Xbox pad.",
            bool(self._exclusive_grab),
        ))
        rt_ok = bool(self._rt_cfg.hair_trigger and self._rt_cfg.hair_threshold <= 0.08)
        checks.append((
            "Right Trigger (RT) Hair-Trigger (≤ 0.08)",
            "Eliminates 40–80 ms analog trigger ramp-up on shot start (matches instant keyboard W).",
            rt_ok,
        ))
        if self._macro_config is not None:
            mset = self._macro_config.get_settings()
            sf_r = self._macro_config.get_macro("speed_flip_right_simple") or {}
            sf_l = self._macro_config.get_macro("speed_flip_left_simple") or {}
            sup_ok = bool(mset.get("suppress_stick_during_macro", True)) or (
                str(sf_r.get("suppress_stick", "inherit")) == "on"
            )
            checks.append((
                "Neutralize Left Stick During Macros",
                "Zeros virtual Left Stick (0, 0) before the first key so analog tilt doesn't skew flip angles.",
                sup_ok,
            ))
            sw_ok = bool(mset.get("swallow_macro_buttons", True))
            checks.append((
                "Swallow Macro Hotkey Buttons",
                "Prevents macro-bound gamepad buttons from double-firing in-game.",
                sw_ok,
            ))
            bd_ok = bool(sf_r.get("auto_boost", False) and sf_r.get("auto_powerslide", False)) and (
                not sf_l or bool(sf_l.get("auto_boost", False) and sf_l.get("auto_powerslide", False))
            )
            checks.append((
                "Auto-Boost & Auto-Drift on Speedflip Macros",
                "Holds Boost throughout and Powerslide through landing + 120 ms tail for full supersonic speed.",
                bd_ok,
            ))
        return checks

    def _apply_speedflip_fix_all(self) -> None:
        if not self._exclusive_grab:
            self.grab_toggle.setChecked(True)
        self._rt_cfg = replace(self._rt_cfg, hair_trigger=True, hair_threshold=0.05)
        self._sync_trigger_controls()
        self._apply_pipeline_to_worker()
        self._save_current_profile()
        if self._macro_config is not None:
            self._macro_config.update_settings({
                "suppress_stick_during_macro": True,
                "swallow_macro_buttons": True,
            })
            for mid in ("speed_flip_right_simple", "speed_flip_left_simple"):
                if self._macro_config.get_macro(mid) is not None:
                    self._macro_config.update_macro(mid, {"auto_boost": True, "auto_powerslide": True})
            if self.macro_tab is not None:
                self.macro_tab.refresh_all()
        self.show_toast("Speedflip parity settings applied & saved!", "ok")

    def _open_speedflip_readiness_dialog(self) -> None:
        dlg = HealthDoctorDialog(
            get_checks=self._get_speedflip_checks,
            on_fix_all=self._apply_speedflip_fix_all,
            get_system_checks=self._get_system_health_checks,
            parent=self,
        )
        dlg.exec()

    def _get_system_health_checks(self) -> list[tuple[str, str, bool]]:
        import grp
        import getpass
        import shutil

        checks: list[tuple[str, str, bool]] = []
        uinput_ok = self._macro_engine is not None and not self._macro_engine.output.is_mock
        checks.append((
            "/dev/uinput Virtual KBM Device",
            "Ready for live macro key injection." if uinput_ok else "Running in MOCK KBM mode — run ./install.sh and log out/in.",
            uinput_ok,
        ))
        in_group = False
        try:
            user = getpass.getuser()
            gr = grp.getgrnam("input")
            in_group = user in gr.gr_mem or os.getgid() == gr.gr_gid or gr.gr_gid in os.getgroups()
        except Exception:
            pass
        checks.append((
            "Linux 'input' Group Membership",
            "User belongs to the 'input' group." if in_group else "Run ./install.sh and re-login so evdev/uinput permissions apply.",
            in_group,
        ))
        snap = self._worker.get_snapshot()
        pad_ok = bool(snap.connected and (snap.grabbed or not self._exclusive_grab))
        checks.append((
            "Physical Gamepad Connection",
            f"Connected: {snap.device_name}" if pad_ok else "No physical controller actively grabbed/connected.",
            pad_ok,
        ))
        comp_tools = [t for t in ("hyprctl", "swaymsg", "kdotool", "xdotool") if shutil.which(t)]
        checks.append((
            "Window Detection Tool (Auto-Switch / Focus)",
            f"Detected: {', '.join(comp_tools)}" if comp_tools else "None installed (using /proc process fallback).",
            bool(comp_tools),
        ))
        return checks

    def _open_shortcuts_dialog(self) -> None:
        ShortcutsDialog(self).exec()

    def apply_accent_theme(self, key: str, *, persist: bool = True) -> None:
        if key not in ACCENT_THEMES:
            key = "crimson"
        self._accent_theme = key
        css = load_stylesheet(key, self._surface_theme)
        app = QApplication.instance()
        if app is not None and css:
            app.setStyleSheet(css)
        primary_hex = ACCENT_THEMES[key][1]
        if self._hud is not None:
            self._hud.set_accent_color(self._resolve_hud_accent())
        if bool(self._settings.get("led_lightbar_sync", True)):
            sync_controller_lightbar(primary_hex)
        if hasattr(self, "visualizer"):
            self.visualizer.update()
        if hasattr(self, "curve_widget"):
            self.curve_widget.update()
        if persist:
            self._settings["accent_theme"] = key
            self._profiles.save_settings({"accent_theme": key})
            self.show_toast(f"Theme → {ACCENT_THEMES[key][0]}", "ok")

    def _on_accent_theme_changed(self, _idx: int) -> None:
        key = str(self.accent_combo.currentData() or "crimson")
        if key != self._accent_theme:
            self.apply_accent_theme(key, persist=True)

    def _on_remember_device_profile_toggled(self, checked: bool) -> None:
        self._remember_profile_per_device = bool(checked)
        self._settings["remember_profile_per_device"] = self._remember_profile_per_device
        self._profiles.save_settings({"remember_profile_per_device": self._remember_profile_per_device})

    def _on_ab_target_changed(self, _idx: int) -> None:
        name = str(self.ab_target_combo.currentData() or "")
        if not name:
            self.curve_widget.set_compare_config(None)
            return
        try:
            prof = self._profiles.load_profile(name)
            cfg = prof.left_stick if self._editing_stick == "left" else prof.right_stick
            self.curve_widget.set_compare_config(cfg)
            if self._ab_active:
                self._apply_profile_state(prof)
        except Exception:
            self.curve_widget.set_compare_config(None)

    def _on_ab_compare_toggled(self, checked: bool) -> None:
        if checked:
            target_name = str(self.ab_target_combo.currentData() or "")
            if not target_name:
                self.ab_toggle_btn.setChecked(False)
                return
            try:
                prof_b = self._profiles.load_profile(target_name)
            except Exception:
                self.ab_toggle_btn.setChecked(False)
                return
            self._ab_saved_slot_a = self._capture_ui_state()
            self._ab_saved_dirty = self._profile_dirty
            self._ab_active = True
            self.ab_toggle_btn.setText(f"A/B: Slot B ({target_name[:14]})")
            self._apply_profile_state(prof_b)
            cfg_b = prof_b.left_stick if self._editing_stick == "left" else prof_b.right_stick
            self.curve_widget.set_compare_config(cfg_b)
            self.show_toast(f"A/B Compare → Slot B ({target_name})", "info")
        else:
            self._ab_active = False
            self.ab_toggle_btn.setText("A/B: Slot A (Live)")
            if self._ab_saved_slot_a is not None:
                self._apply_profile_state(self._ab_saved_slot_a)
                self._mark_profile_dirty(self._ab_saved_dirty)
                self._ab_saved_slot_a = None
            self.show_toast("A/B Compare → Restored Slot A", "info")

    def _resolve_hud_accent(self) -> str:
        custom = str(self._settings.get("hud_custom_accent") or "").strip()
        if custom:
            return custom
        return ACCENT_THEMES.get(self._accent_theme, ACCENT_THEMES["crimson"])[1]

    def _on_hud_toggled(self, checked: bool) -> None:
        if checked:
            ensure_kde_hud_always_on_top_rule()
            if self._hud is None:
                self._hud = FreeplayHudWindow()
                self._hud.set_accent_color(self._resolve_hud_accent())
                self._hud.set_layout_key(str(self._settings.get("hud_layout") or "ps5"))
                self._hud.set_style_key(str(self._settings.get("hud_style") or "obsidian"))
                self._hud.set_scale(float(self._settings.get("hud_scale") or 1.0))
                self._hud.set_opacity(float(self._settings.get("hud_opacity", 1.0)))
                self._hud.set_show_trails(bool(self._settings.get("hud_show_trails", False)))
                self._hud.set_show_ips(bool(self._settings.get("hud_show_ips", False)))
                self._hud.set_anim_ripples(bool(self._settings.get("hud_anim_ripples", False)))
                self._hud.set_center_logo(str(self._settings.get("hud_center_logo") or ""))
                self._hud.set_inner_deadzone_hint(self._left_cfg.inner_deadzone)
                self._hud.set_custom_skins(dict(self._settings.get("hud_custom_skins") or {}))
                self._hud.set_button_colors(dict(self._settings.get("hud_button_colors") or {}))
                self._hud.set_idle_hide_seconds(int(self._settings.get("hud_idle_hide_s", 0) or 0))
                self._hud.set_click_through(bool(self._settings.get("hud_click_through", False)))
                hx = self._settings.get("hud_x")
                hy = self._settings.get("hud_y")
                if isinstance(hx, int) and isinstance(hy, int):
                    self._hud.move(hx, hy)
                self._hud.position_changed.connect(self._on_hud_moved)
                self._hud.settings_changed.connect(self._on_hud_menu_settings_changed)
                self._hud.opacity_changed.connect(self._on_hud_menu_opacity_changed)
                self._hud.extras_changed.connect(self._on_hud_menu_extras_changed)
            self._hud.set_target_screen(self.screen())
            self._hud.set_user_enabled(True)
            if bool(self._settings.get("hud_focus_only", False)) and not self._auto_switch_timer.isActive():
                self._auto_switch_timer.start()
            if self._hud.isVisible():
                self._hud.raise_()
            self.show_toast("Gamepad HUD active (drag to move · right-click for layouts/styles · unlock in Profiles or Tray).", "info")
        elif self._hud is not None:
            self._hud.set_user_enabled(False)

    def _open_hud_button_colors(self) -> None:
        cur = dict(self._settings.get("hud_button_colors") or {})
        dlg = HudButtonColorsDialog(cur, self._resolve_hud_accent(), self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cols = dlg.result_colors()
            self._settings["hud_button_colors"] = cols
            self._profiles.save_settings({"hud_button_colors": cols})
            if self._hud is not None:
                self._hud.set_button_colors(cols)
            self.show_toast(
                f"Saved {len(cols)} custom button glow color(s)." if cols else "Reset all HUD button colors to global accent.",
                "ok",
            )

    def _on_hud_idle_hide_changed(self, secs: int) -> None:
        val = max(0, min(60, int(secs)))
        self._settings["hud_idle_hide_s"] = val
        self._profiles.save_settings({"hud_idle_hide_s": val})
        if self._hud is not None:
            self._hud.set_idle_hide_seconds(val)

    def _on_hud_focus_only_toggled(self, checked: bool) -> None:
        want = bool(checked)
        self._settings["hud_focus_only"] = want
        self._profiles.save_settings({"hud_focus_only": want})
        if want:
            if not self._auto_switch_timer.isActive():
                self._auto_switch_timer.start()
            self._check_auto_profile_switch()
        else:
            if not self._auto_switch_enabled and self._auto_switch_timer.isActive():
                self._auto_switch_timer.stop()
            if self._hud is not None:
                self._hud.set_focus_suppressed(False)

    def _on_hud_focus_keywords_changed(self, text: str) -> None:
        self._settings["hud_focus_keywords"] = text.strip()
        self._profiles.save_settings({"hud_focus_keywords": text.strip()})

    def _on_desktop_notify_toggled(self, checked: bool) -> None:
        self._settings["desktop_notifications"] = bool(checked)
        self._profiles.save_settings({"desktop_notifications": bool(checked)})

    def _on_radial_wheel_toggled(self, checked: bool) -> None:
        self._settings["radial_wheel_enabled"] = bool(checked)
        self._profiles.save_settings({"radial_wheel_enabled": bool(checked)})
        if not checked and self._radial_wheel is not None and self._radial_wheel.isVisible():
            self._radial_wheel.hide()
            self._radial_wheel_active = False

    def _on_radial_chord_changed(self, _idx: int) -> None:
        val = str(self.radial_chord_combo.currentData() or "view_lb")
        self._settings["radial_wheel_chord"] = val
        self._profiles.save_settings({"radial_wheel_chord": val})

    def _radial_chord_codes(self) -> tuple[int, int]:
        key = str(self._settings.get("radial_wheel_chord") or "view_lb")
        return {
            "view_lb": (314, 310),
            "view_rb": (314, 311),
            "l3_r3": (317, 318),
            "view_menu": (314, 315),
        }.get(key, (314, 310))

    def _on_hud_accent_changed(self, _idx: int) -> None:
        val = str(self.hud_accent_combo.currentData() or "")
        self._settings["hud_custom_accent"] = val
        self._profiles.save_settings({"hud_custom_accent": val})
        if self._hud is not None:
            self._hud.set_accent_color(self._resolve_hud_accent())

    def _on_hud_opacity_changed(self, val: float) -> None:
        clamped = max(0.35, min(1.00, float(val)))
        self._settings["hud_opacity"] = round(clamped, 2)
        self._profiles.save_settings({"hud_opacity": round(clamped, 2)})
        if self._hud is not None:
            self._hud.set_opacity(clamped)

    def _on_hud_menu_opacity_changed(self, val: float) -> None:
        self._settings["hud_opacity"] = round(val, 2)
        self._profiles.save_settings({"hud_opacity": round(val, 2)})
        if hasattr(self, "hud_opacity_slider"):
            self.hud_opacity_slider.set_value(val, emit=False)

    def _on_hud_menu_extras_changed(self, trails: bool, ips: bool, ripples: bool) -> None:
        self._settings["hud_show_trails"] = bool(trails)
        self._settings["hud_show_ips"] = bool(ips)
        self._settings["hud_anim_ripples"] = bool(ripples)
        self._profiles.save_settings({
            "hud_show_trails": bool(trails),
            "hud_show_ips": bool(ips),
            "hud_anim_ripples": bool(ripples),
        })
        for attr, val in (("hud_trails_toggle", trails), ("hud_ips_toggle", ips), ("hud_ripples_toggle", ripples)):
            if hasattr(self, attr):
                w = getattr(self, attr)
                w.blockSignals(True)
                w.setChecked(bool(val))
                w.blockSignals(False)

    def _on_reset_hud_pos(self) -> None:
        self._settings["hud_x"] = None
        self._settings["hud_y"] = None
        self._profiles.save_settings({"hud_x": None, "hud_y": None})
        if self._hud is not None:
            self._hud.reset_position()
        self.show_toast("Gamepad HUD position reset to default corner.", "ok")

    def _on_haptic_pulse_toggled(self, checked: bool) -> None:
        self._settings["haptic_profile_pulse"] = bool(checked)
        self._profiles.save_settings({"haptic_profile_pulse": bool(checked)})
        if checked:
            self._worker.pulse_rumble(duration_ms=55)

    def _on_autostart_toggled(self, checked: bool) -> None:
        try:
            set_autostart_enabled(bool(checked), minimized=bool(self._settings.get("start_minimized", False)))
            self.show_toast(
                "Autostart on login enabled." if checked else "Autostart on login disabled.",
                "ok" if checked else "info",
            )
        except Exception as exc:
            self.show_toast(f"Autostart update failed: {exc}", "warn")

    def _on_start_minimized_toggled(self, checked: bool) -> None:
        self._settings["start_minimized"] = bool(checked)
        self._profiles.save_settings({"start_minimized": bool(checked)})
        if is_autostart_enabled():
            try:
                set_autostart_enabled(True, minimized=bool(checked))
            except Exception:
                pass

    def _copy_profile_share_code(self) -> None:
        name = self._current_profile_name or "Shared Profile"
        prof = self._build_profile_from_ui(name)
        code = encode_profile_share_code(prof)
        QApplication.clipboard().setText(code)
        self.show_toast(f"Copied share code for '{prof.name}' to clipboard!", "ok")

    def _import_profile_share_code(self) -> None:
        text, ok = QInputDialog.getText(
            self,
            "Import Profile Share Code",
            "Paste a HYBRI1:... share code:",
        )
        if not ok or not text.strip():
            return
        try:
            prof = decode_profile_share_code(text)
            self._profiles.save_profile(prof)
            self._refresh_profile_views(select_name=prof.name)
            self.load_profile_by_name(prof.name)
            self.show_toast(f"Imported shared profile '{prof.name}'!", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Invalid Share Code", str(exc))

    def _sync_hud_lock_ui(self, locked: bool) -> None:
        if hasattr(self, "hud_lock_toggle"):
            self.hud_lock_toggle.blockSignals(True)
            self.hud_lock_toggle.setChecked(locked)
            self.hud_lock_toggle.blockSignals(False)
        if hasattr(self, "_tray_hud_lock_action"):
            self._tray_hud_lock_action.setText(
                "Unlock HUD Click-Through" if locked else "Lock HUD Click-Through"
            )

    def _on_hud_lock_toggled(self, checked: bool) -> None:
        locked = bool(checked)
        self._settings["hud_click_through"] = locked
        self._profiles.save_settings({"hud_click_through": locked})
        self._sync_hud_lock_ui(locked)
        if self._hud is not None:
            self._hud.set_click_through(locked)
        self.show_toast(f"Gamepad HUD {'Locked (Click-Through)' if locked else 'Unlocked (Draggable)'}", "ok")

    def _on_hud_settings_combo_changed(self, _idx: int) -> None:
        layout_k = str(self.hud_layout_combo.currentData() or "ps5")
        style_k = str(self.hud_style_combo.currentData() or "obsidian")
        scale_v = float(self.hud_scale_combo.currentData() or 1.0)
        self._settings["hud_layout"] = layout_k
        self._settings["hud_style"] = style_k
        self._settings["hud_scale"] = scale_v
        self._profiles.save_settings({"hud_layout": layout_k, "hud_style": style_k, "hud_scale": scale_v})
        if self._hud is not None:
            self._hud.set_layout_key(layout_k)
            self._hud.set_style_key(style_k)
            self._hud.set_scale(scale_v)

    def _on_hud_menu_settings_changed(self, layout_k: str, style_k: str, scale_v: float, click_through: bool) -> None:
        self._settings["hud_layout"] = layout_k
        self._settings["hud_style"] = style_k
        self._settings["hud_scale"] = scale_v
        self._settings["hud_click_through"] = click_through
        self._profiles.save_settings({
            "hud_layout": layout_k,
            "hud_style": style_k,
            "hud_scale": scale_v,
            "hud_click_through": click_through,
        })
        if hasattr(self, "hud_layout_combo"):
            self.hud_layout_combo.blockSignals(True)
            li = self.hud_layout_combo.findData(layout_k)
            if li >= 0:
                self.hud_layout_combo.setCurrentIndex(li)
            self.hud_layout_combo.blockSignals(False)
            self.hud_style_combo.blockSignals(True)
            si = self.hud_style_combo.findData(style_k)
            if si >= 0:
                self.hud_style_combo.setCurrentIndex(si)
            self.hud_style_combo.blockSignals(False)
            self.hud_scale_combo.blockSignals(True)
            best_sc = min(range(self.hud_scale_combo.count()), key=lambda i: abs(float(self.hud_scale_combo.itemData(i)) - scale_v))
            self.hud_scale_combo.setCurrentIndex(best_sc)
            self.hud_scale_combo.blockSignals(False)
        self._sync_hud_lock_ui(bool(click_through))

    def toggle_hud_click_through(self) -> None:
        locked = not bool(self._settings.get("hud_click_through", False))
        self._on_hud_lock_toggled(locked)

    def _on_hud_moved(self, x: int, y: int) -> None:
        self._settings["hud_x"] = x
        self._settings["hud_y"] = y
        self._profiles.save_settings({"hud_x": x, "hud_y": y})

    def build_command_palette_items(self) -> list[tuple[str, str, object]]:
        cmds: list[tuple[str, str, object]] = [
            ("Tab", "Deadzone & Shape", lambda: self.tab_bar.set_current_key("deadzone", emit=True)),
            ("Tab", "Response Curve", lambda: self.tab_bar.set_current_key("curve", emit=True)),
            ("Tab", "Smoothing & Axes", lambda: self.tab_bar.set_current_key("smoothing", emit=True)),
            ("Tab", "Macros", lambda: self.tab_bar.set_current_key("macros", emit=True)),
            ("Tab", "Profiles", lambda: self.tab_bar.set_current_key("profiles", emit=True)),
            ("Action", "Toggle Freeplay HUD Overlay", lambda: self.hud_btn.toggle()),
            ("Action", "Toggle Freeplay HUD Click-Through Lock", self.toggle_hud_click_through),
            ("Action", "Toggle A/B Profile Quick-Compare", lambda: self.ab_toggle_btn.toggle()),
            ("Action", "Toggle Stick Diagnostics & Sparkline", lambda: self.diag_btn.toggle()),
            ("Action", "Open Health Doctor & Speedflip Check", self._open_speedflip_readiness_dialog),
            ("Action", "Open Guided 5-Second Calibration Wizard", self._open_calibration_wizard),
            ("Action", "Open Flip-Cancel & Stall Purity Coach", self._open_flip_cancel_trainer),
            ("Action", "Open Stick Replay Recorder & Scrubber", self._open_input_replay),
            ("Action", "Open Controller Wear & Health Report", self._open_health_report),
            ("Action", "Open Visual Profile Diff Viewer", self._open_profile_diff),
            ("Action", "Open Custom HUD Skin Builder", self._open_custom_hud_skin),
            ("Action", "Open Live Speedflip Analyzer & Timing Coach", self._open_speedflip_analyzer),
            ("Action", "Open Wavedash & Jump Cadence Trainer", self._open_cadence_trainer),
            ("Action", "Open Session Telemetry History & Polling Inspector", self._open_session_history),
            ("Action", "Open Pro Preset Library", self._open_preset_browser),
            ("Action", "Open Steam / Heroic / Lutris Launch Helper", self._open_launch_helper),
            ("Action", "Open Updates & Changelog", self._on_check_updates),
            ("Action", "Toggle Exclusive Grab (EVIOCGRAB)", lambda: self.grab_toggle.toggle()),
            ("Action", "Save Active Profile (Ctrl+S)", self._save_current_profile),
            ("Action", "Backup All Configs (.zip)", self._export_backup_zip),
            ("Action", "Shortcuts & Tips (?)", self._open_shortcuts_dialog),
        ]
        if self._macro_engine is not None:
            cmds.append((
                "Macro",
                "Toggle Dry-Run Mode (Log Only)",
                lambda: self.macro_tab.dry_run_toggle.toggle() if self.macro_tab else None,
            ))
        for p in self._profiles.list_profiles():
            cmds.append(("Profile", f"Load {p.name}", lambda n=p.name: self.load_profile_by_name(n)))
        for key, (label, _p, _l) in ACCENT_THEMES.items():
            cmds.append(("Theme", f"Switch Accent → {label}", lambda k=key: self.apply_accent_theme(k, persist=True)))
        if self._macro_config is not None and self._macro_engine is not None:
            for m in self._macro_config.get_macros():
                mid = str(m.get("id", ""))
                mname = str(m.get("name", mid))
                cmds.append(("Macro", f"Test {mname}", lambda _id=mid: self._macro_engine.trigger_macro_test(_id)))
        return cmds

    def open_command_palette(self) -> None:
        CommandPaletteDialog(self.build_command_palette_items(), parent=self).exec()

    def _on_swap_sticks_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self._swap_sticks = bool(checked)
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _on_copy_left_to_right(self) -> None:
        self._right_cfg = replace(self._left_cfg)
        self._right_enabled = True
        self._sync_controls_from_active_stick()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()
        self.show_toast("Copied Left Stick settings → Right Stick (enabled).", "ok")

    def _clone_selected_profile(self) -> None:
        name = self._selected_list_profile_name() or self._current_profile_name
        if not name:
            return
        try:
            cloned = self._profiles.clone_profile(name)
            self._refresh_profile_views(select_name=cloned.name)
            self.show_toast(f"Cloned '{name}' → '{cloned.name}'", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Clone Failed", str(exc))

    def _export_backup_zip(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Full Config Backup (.zip)",
            "hybristick-backup.zip",
            "ZIP Archives (*.zip)",
        )
        if not path:
            return
        try:
            out = self._profiles.export_backup_zip(Path(path))
            self.show_toast(f"Backup saved to {out.name}", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Backup Failed", str(exc))

    def _import_backup_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Restore Config Backup (.zip)",
            "",
            "ZIP Archives (*.zip)",
        )
        if not path:
            return
        try:
            count = self._profiles.import_backup_zip(Path(path))
            self._settings = self._profiles.load_settings()
            self._surface_theme = str(self._settings.get("surface_theme") or "obsidian")
            self.apply_accent_theme(str(self._settings.get("accent_theme") or "crimson"), persist=False)
            if self._hud is not None:
                self._hud.set_custom_skins(dict(self._settings.get("hud_custom_skins") or {}))
                self._hud.set_button_colors(dict(self._settings.get("hud_button_colors") or {}))
                self._hud.set_idle_hide_seconds(int(self._settings.get("hud_idle_hide_s", 0) or 0))
            if self._macro_config is not None:
                self._macro_config.load()
                if self.macro_tab is not None:
                    self.macro_tab.refresh_all()
            self._refresh_profile_views(select_name=self._profiles.get_default_profile_name())
            self.load_profile_by_name(self._profiles.get_default_profile_name())
            self.show_toast(f"Restored {count} config file(s) from backup (safety snapshot saved)!", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Restore Failed", str(exc))

    def _on_update_check_result(self, msg: str, level: str) -> None:
        self.check_update_btn.setEnabled(True)
        self.check_update_btn.setText("Check for Updates")
        self.show_toast(msg, level)

    def _on_simulated_raw(self, rx: float, ry: float, active: bool) -> None:
        self._sim_active = active
        self._sim_raw_x = rx
        self._sim_raw_y = ry
        if not active:
            self._sim_proc.reset()

    # ------------------------------------------------------------------
    # Devices & Hotplug
    # ------------------------------------------------------------------

    @staticmethod
    def _scan_dev_input_entries() -> frozenset[str]:
        try:
            return frozenset(name for name in os.listdir("/dev/input") if name.startswith("event"))
        except OSError:
            return frozenset()

    def _check_hotplug(self) -> None:
        if self._manual_device_override:
            return
        current = self._scan_dev_input_entries()
        if current != self._known_dev_input_entries:
            self._known_dev_input_entries = current
            was_connected = bool(self.device_combo.currentData())
            self._refresh_controllers(select_saved=True)
            now_dev = self._selected_gamepad_info()
            if not was_connected and now_dev is not None:
                if self.isVisible():
                    self.show_toast(f"Reconnected: {now_dev.name}", "ok")
                elif self._tray is not None and self._tray.isVisible():
                    self._tray.setToolTip(f"HybriStick Linux — {now_dev.name}")
            self._update_battery_pill()

    def _update_battery_pill(self, reading: tuple[int, str] | None = None) -> None:
        info = reading if reading is not None else read_controller_battery()
        if info is None:
            self.battery_pill.setVisible(False)
            return
        pct, status = info
        charging = status.lower() in ("charging", "full")
        label = f"CHG {pct}%" if charging else f"BAT {pct}%"
        if charging:
            state = "raw"
        elif pct <= 10:
            state = "err"
        elif pct <= 20:
            state = "warn"
        else:
            state = "ok"
        _set_pill_state(self.battery_pill, label, state)
        self.battery_pill.setToolTip(f"Wireless Controller Battery: {pct}% ({status})")
        self.battery_pill.setVisible(True)
        if not charging and pct <= 15 and not self._low_battery_notified:
            self._low_battery_notified = True
            if self.isVisible():
                self.show_toast(f"Controller battery low ({pct}%)!", "warn")
            elif self._tray is not None and self._tray.isVisible():
                self._tray.showMessage(
                    "HybriStick Linux — Low Battery",
                    f"Wireless controller battery is at {pct}%.",
                    QSystemTrayIcon.MessageIcon.Warning,
                    3000,
                )
        elif pct >= 25 or charging:
            self._low_battery_notified = False

    def _refresh_controllers(self, select_saved: bool = False) -> None:
        self._manual_device_override = False
        self._known_dev_input_entries = self._scan_dev_input_entries()
        self._set_detected_devices(list_gamepads(), select_saved=select_saved, _from_scan=True)

    def _set_detected_devices(
        self,
        devices: list[GamepadInfo],
        select_saved: bool = False,
        *,
        _from_scan: bool = False,
    ) -> None:
        if not _from_scan:
            self._manual_device_override = True
        saved_path = str(self._settings.get("last_device_path", "")) if select_saved else ""
        saved_vid_pid = str(self._settings.get("last_device_vid_pid", "")) if select_saved else ""
        saved_name = str(self._settings.get("last_device_name", "")) if select_saved else ""
        prev_data = self.device_combo.currentData()
        target_path = (str(prev_data) if prev_data else "") or saved_path

        self._detected_devices = {dev.path: dev for dev in devices}
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        if not devices:
            self.device_combo.addItem("No controllers detected", "")
        else:
            for dev in devices:
                self.device_combo.addItem(f"{dev.name}  ({Path(dev.path).name})", dev.path)

        selected_idx = 0
        matched = False
        if target_path:
            for i in range(self.device_combo.count()):
                if self.device_combo.itemData(i) == target_path:
                    selected_idx = i
                    matched = True
                    break
        if not matched and saved_vid_pid and devices:
            for i, dev in enumerate(devices):
                if f"{dev.vendor:04x}:{dev.product:04x}" == saved_vid_pid:
                    selected_idx = i
                    matched = True
                    break
        if not matched and saved_name and devices:
            for i, dev in enumerate(devices):
                if dev.name == saved_name:
                    selected_idx = i
                    break
        self.device_combo.setCurrentIndex(selected_idx)
        self.device_combo.blockSignals(False)

        if hasattr(self, "pad2_combo"):
            prev_p2 = str(self.pad2_combo.currentData() or "")
            self.pad2_combo.blockSignals(True)
            self.pad2_combo.clear()
            self.pad2_combo.addItem("Disabled", "")
            for dev in devices:
                self.pad2_combo.addItem(f"{dev.name}  ({Path(dev.path).name})", dev.path)
            p2i = self.pad2_combo.findData(prev_p2)
            self.pad2_combo.setCurrentIndex(p2i if p2i >= 0 else 0)
            self.pad2_combo.blockSignals(False)

        chosen = str(self.device_combo.currentData() or "")
        self._worker.set_device(chosen or None)
        self._update_proton_helper()

    def _selected_gamepad_info(self) -> GamepadInfo | None:
        path = str(self.device_combo.currentData() or "")
        return self._detected_devices.get(path)

    def _update_proton_helper(self) -> None:
        dev = self._selected_gamepad_info()
        if dev is None:
            _set_pill_state(self.vid_pid_pill, "NO DEVICE", "")
            self.copy_proton_btn.setEnabled(False)
            self.copy_proton_btn.setToolTip("Select a physical controller to copy its ignore env.")
        else:
            vid_pid = f"0x{dev.vendor:04x}/0x{dev.product:04x}"
            _set_pill_state(self.vid_pid_pill, vid_pid, "ok")
            self.copy_proton_btn.setEnabled(True)
            env_str = format_proton_launch_env(dev.vendor, dev.product)
            self.copy_proton_btn.setToolTip(f"Copies: {env_str}")

    def _on_copy_proton_env(self) -> None:
        dev = self._selected_gamepad_info()
        if dev is None:
            return
        env_str = format_proton_launch_env(dev.vendor, dev.product)
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(env_str)
        msg = "Copied! Paste into Heroic / Steam Launch Options"
        QToolTip.showText(
            self.copy_proton_btn.mapToGlobal(self.copy_proton_btn.rect().topLeft()),
            msg,
            self.copy_proton_btn,
        )
        self.proton_copy_feedback.setText(msg)
        self.proton_copy_feedback.setVisible(True)
        self._copy_feedback_timer.start()

    def _clear_proton_feedback(self) -> None:
        self.proton_copy_feedback.setVisible(False)
        self.proton_copy_feedback.setText("")

    def _on_device_selected(self, _index: int) -> None:
        path = str(self.device_combo.currentData() or "")
        self._worker.set_device(path or None)
        if path:
            dev = self._detected_devices.get(path)
            updates: dict[str, str] = {"last_device_path": path}
            if dev is not None:
                vp = f"{dev.vendor:04x}:{dev.product:04x}"
                updates["last_device_vid_pid"] = vp
                updates["last_device_name"] = dev.name
                if self._remember_profile_per_device and not self._profile_dirty:
                    linked = self._device_profiles.get(vp)
                    if linked and linked != self._current_profile_name:
                        try:
                            self._profiles.load_profile(linked)
                            self.load_profile_by_name(linked)
                        except FileNotFoundError:
                            pass
            self._settings.update(updates)
            self._profiles.save_settings(updates)
        self._update_proton_helper()

    # ------------------------------------------------------------------
    # Profiles
    # ------------------------------------------------------------------

    def _load_initial_profile(self) -> None:
        default_name = self._profiles.get_default_profile_name()
        self._refresh_profile_views(select_name=default_name)
        if default_name:
            self.load_profile_by_name(default_name)
        else:
            self._sync_controls_from_active_stick()

    def _refresh_profile_views(self, select_name: str = "") -> None:
        profiles = self._profiles.list_profiles()
        default_name = self._profiles.get_default_profile_name()
        target = select_name or self._current_profile_name

        self.header_profile_combo.blockSignals(True)
        self.header_profile_combo.clear()
        combo_idx = 0
        for idx, prof in enumerate(profiles):
            self.header_profile_combo.addItem(prof.name, prof.name)
            if prof.name == target:
                combo_idx = idx
        if profiles:
            self.header_profile_combo.setCurrentIndex(combo_idx)
        self.header_profile_combo.blockSignals(False)

        if hasattr(self, "ab_target_combo"):
            prev_ab = str(self.ab_target_combo.currentData() or "Raw Default")
            self.ab_target_combo.blockSignals(True)
            self.ab_target_combo.clear()
            ab_idx = 0
            for idx, prof in enumerate(profiles):
                self.ab_target_combo.addItem(prof.name, prof.name)
                if prof.name == prev_ab:
                    ab_idx = idx
            if profiles:
                self.ab_target_combo.setCurrentIndex(ab_idx)
            self.ab_target_combo.blockSignals(False)

        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        list_row = 0
        for idx, prof in enumerate(profiles):
            suffix = ""
            if prof.name == default_name:
                suffix = "   [DEFAULT]"
            elif prof.builtin:
                suffix = "   [BUILT-IN]"
            item = QListWidgetItem(f"{prof.name}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, prof.name)
            item.setData(Qt.ItemDataRole.UserRole + 1, prof.description)
            self.profile_list.addItem(item)
            if prof.name == target:
                list_row = idx
        if profiles:
            self.profile_list.setCurrentRow(list_row)
            self._update_profile_description(self.profile_list.currentItem())
        else:
            self.profile_desc_lbl.setText("")
        self.profile_list.blockSignals(False)
        self._rebuild_tray_profiles()

    def _update_profile_description(self, item: QListWidgetItem | None) -> None:
        if item is None:
            self.profile_desc_lbl.setText("")
            return
        desc = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
        self.profile_desc_lbl.setText(desc or "Custom user tuning profile.")

    def _on_profile_list_selection(
        self,
        current: QListWidgetItem | None,
        _previous: QListWidgetItem | None,
    ) -> None:
        self._update_profile_description(current)

    def _on_header_profile_changed(self, _index: int) -> None:
        name = str(self.header_profile_combo.currentData() or "")
        if name:
            self.load_profile_by_name(name)

    def load_profile_by_name(self, name: str) -> None:
        try:
            prof = self._profiles.load_profile(name)
        except (FileNotFoundError, ValueError, OSError) as exc:
            QMessageBox.warning(self, "Load Profile Failed", str(exc))
            return
        self._current_profile_name = prof.name
        self._left_cfg = prof.left_stick
        self._right_cfg = prof.right_stick
        self._right_enabled = prof.right_stick_enabled
        self._stall_cfg = prof.stall_suppressor
        self._lt_cfg = prof.lt_trigger
        self._rt_cfg = prof.rt_trigger
        self._button_remaps = dict(prof.button_remaps)
        self._match_window = prof.match_window
        self._swap_sticks = prof.swap_sticks
        if hasattr(self, "match_window_edit"):
            self.match_window_edit.blockSignals(True)
            self.match_window_edit.setText(self._match_window)
            self.match_window_edit.blockSignals(False)
        self._binding_stall_btn = False
        self._worker.cancel_button_capture()
        self._sync_controls_from_active_stick()
        self._mark_profile_dirty(False)
        self._reset_undo_history()
        self._apply_pipeline_to_worker()
        self._refresh_profile_views(select_name=prof.name)
        dev = self._selected_gamepad_info()
        if dev is not None and self._remember_profile_per_device:
            vp = f"{dev.vendor:04x}:{dev.product:04x}"
            if self._device_profiles.get(vp) != prof.name:
                self._device_profiles[vp] = prof.name
                self._settings["device_profiles"] = dict(self._device_profiles)
                self._profiles.save_settings({"device_profiles": dict(self._device_profiles)})
        if self.isVisible():
            self.show_toast(f"Loaded profile '{prof.name}'", "info")
        if bool(self._settings.get("desktop_notifications", False)):
            send_desktop_notification("Profile Switched", f"Active profile: {prof.name}")

    # ------------------------------------------------------------------
    # v3.0.0 Feature Handlers (Pillars A–F)
    # ------------------------------------------------------------------

    def _on_mode_shift_changed(self, _val=None) -> None:
        if self._syncing_controls:
            return
        code = int(self.mode_shift_btn_combo.currentData() or -1)
        shift_stick = replace(
            self._left_cfg,
            curve_mode="power",
            curve_exponent=self.ms_curve_slider.value(),
            diagonal_stability=self.ms_diag_slider.value(),
        )
        self._mode_shift_cfg = ModeShiftConfig(
            enabled=self.mode_shift_toggle.isChecked(),
            trigger_code=code,
            left_stick=shift_stick,
        )
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _rebuild_button_chord_rows(self) -> None:
        if not hasattr(self, "_chord_rows_layout"):
            return
        while self._chord_rows_layout.count():
            item = self._chord_rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not self._button_chords:
            lbl = QLabel("No button chords bound.", self)
            lbl.setObjectName("MutedText")
            self._chord_rows_layout.addWidget(lbl)
            return
        for idx, ch in enumerate(self._button_chords):
            row_w = QWidget()
            r = QHBoxLayout(row_w)
            r.setContentsMargins(2, 1, 2, 1)
            r.setSpacing(6)
            desc = f"{button_code_name(ch.btn_a)} + {button_code_name(ch.btn_b)}  →  {ch.action_type}"
            if ch.action_value:
                desc += f" ({ch.action_value})"
            lbl = QLabel(desc, row_w)
            lbl.setObjectName("MonoValue")
            r.addWidget(lbl, 1)
            rm = QPushButton("×", row_w)
            rm.setObjectName("SmallIconBtn")
            rm.clicked.connect(lambda _c=False, i=idx: self._on_remove_button_chord(i))
            r.addWidget(rm)
            self._chord_rows_layout.addWidget(row_w)

    def _on_add_button_chord(self) -> None:
        ba = int(self.chord_a_combo.currentData() or 310)
        bb = int(self.chord_b_combo.currentData() or 314)
        if ba == bb:
            self.show_toast("Pick two different buttons for a chord.", "warn")
            return
        atype, aval = self.chord_act_combo.currentData() or ("hud", "")
        self._button_chords.append(ButtonChordConfig(btn_a=ba, btn_b=bb, action_type=str(atype), action_value=str(aval)))
        self._rebuild_button_chord_rows()
        self._mark_profile_dirty(True)
        self._apply_pipeline_to_worker()

    def _on_remove_button_chord(self, idx: int) -> None:
        if 0 <= idx < len(self._button_chords):
            self._button_chords.pop(idx)
            self._rebuild_button_chord_rows()
            self._mark_profile_dirty(True)
            self._apply_pipeline_to_worker()

    def _on_worker_chord_triggered(self, chord: ButtonChordConfig) -> None:
        def _run() -> None:
            if chord.action_type == "hud":
                self.hud_btn.toggle()
            elif chord.action_type == "profile":
                if chord.action_value:
                    self.load_profile_by_name(chord.action_value)
                else:
                    self.cycle_next_profile()
            elif chord.action_type == "macro":
                self._trigger_native_gamepad_macro(chord.action_value)
        QTimer.singleShot(0, _run)

    def _trigger_native_gamepad_macro(self, macro_id: str) -> None:
        entry = NATIVE_GAMEPAD_MACROS.get(macro_id)
        if entry is None:
            return
        label, builder = entry
        self._worker.run_native_gamepad_macro(builder())
        self.show_toast(f"Triggered {label}", "info")

    def _open_calibration_wizard(self) -> None:
        def _get_raw() -> tuple[float, float]:
            snap = self._worker.get_snapshot()
            return (snap.raw_lx, -snap.raw_ly) if self._editing_stick == "left" else (snap.raw_rx, -snap.raw_ry)

        def _apply(res: dict[str, float]) -> None:
            cfg = replace(
                self._active_stick_config(),
                center_offset_x=res["center_offset_x"],
                center_offset_y=res["center_offset_y"],
                outer_reach_x=res["outer_reach_x"],
                reach_neg_x=res["reach_neg_x"],
                outer_reach_y=res["outer_reach_y"],
                reach_neg_y=res["reach_neg_y"],
                inner_deadzone=res["inner_deadzone"],
            )
            self._set_active_stick_config(cfg)
            self._sync_controls_from_active_stick()
            self._mark_profile_dirty(True)
            self._apply_pipeline_to_worker()
            self.show_toast("Applied 5-second guided calibration!", "ok")

        CalibrationWizardDialog(_get_raw, _apply, parent=self).exec()

    def _open_custom_hud_skin(self) -> None:
        dlg = CustomHudSkinDialog(layout_key=str(self._settings.get("hud_layout") or "xbox"), parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            name, colors = dlg.get_skin()
            key = f"custom:{name}"
            skins = dict(self._settings.get("hud_custom_skins") or {})
            skins[key] = colors
            self._settings["hud_custom_skins"] = skins
            self._settings["hud_style"] = key
            self._profiles.save_settings({"hud_custom_skins": skins, "hud_style": key})
            if self.hud_style_combo.findData(key) < 0:
                self.hud_style_combo.addItem(f"★ {name}", key)
            self.hud_style_combo.setCurrentIndex(self.hud_style_combo.findData(key))
            if self._hud is not None:
                self._hud.set_custom_skins(skins)
                self._hud.set_style_key(key)
            self._rebuild_tray_hud_styles()
            self.show_toast(f"Saved custom HUD skin '{name}'!", "ok")

    def _open_flip_cancel_trainer(self) -> None:
        def _get_out() -> tuple[float, float]:
            snap = self._worker.get_snapshot()
            return (snap.out_lx, -snap.out_ly)
        FlipCancelTrainerDialog(_get_out, parent=self).exec()

    def _open_input_replay(self) -> None:
        def _get_sample() -> tuple[float, float, float, float]:
            snap = self._worker.get_snapshot()
            return (snap.raw_lx, -snap.raw_ly, snap.out_lx, -snap.out_ly)

        def _preview(rx: float, ry: float, ox: float, oy: float) -> None:
            self.visualizer.set_state(rx, ry, ox, oy)

        InputReplayDialog(_get_sample, _preview, parent=self).exec()

    def _open_health_report(self) -> None:
        snap = self._worker.get_snapshot()
        err_pct, cov = self.visualizer.get_circularity_stats()
        cfg = self._active_stick_config()
        data = {
            "device": snap.device_name or "No controller",
            "profile": self._current_profile_name or "Default",
            "circ_err": err_pct,
            "circ_cov": cov,
            "polling_hz": snap.polling_hz,
            "latency_us": snap.latency_us,
            "cx": cfg.center_offset_x,
            "cy": cfg.center_offset_y,
            "rx": cfg.outer_reach_x,
            "rnx": cfg.reach_neg_x,
            "ry": cfg.outer_reach_y,
            "rny": cfg.reach_neg_y,
            "inner_dz": cfg.inner_deadzone,
            "outer_dz": cfg.outer_deadzone,
            "heat_samples": self.visualizer.get_heatmap_samples(),
        }
        HealthReportDialog(data, parent=self).exec()

    def _open_profile_diff(self) -> None:
        ProfileDiffDialog(self._profiles.list_profiles(), parent=self).exec()

    # ------------------------------------------------------------------
    # v3.1.0 Feature Handlers (G0, H5, I4, I5, J1, J4, J5, L1–L5)
    # ------------------------------------------------------------------

    def _on_calibrate_trigger_max(self) -> None:
        snap = self._worker.get_snapshot()
        raw_t = snap.raw_lt if self._editing_trigger == "lt" else snap.raw_rt
        if raw_t < 100:
            self.show_toast("Hold the trigger fully squeezed while clicking Calibrate Trigger Max.", "warn")
            return
        needed_odz = max(0.0, min(0.45, round(1.0 - (raw_t / 255.0) + 0.01, 2)))
        self.trig_out_dz.set_value(needed_odz, emit=True)
        self.show_toast(f"Calibrated {self._editing_trigger.upper()} max ({raw_t}/255 → 100% via outer DZ {needed_odz:.2f})", "ok")

    def _on_surface_theme_changed(self, _idx: int) -> None:
        skey = str(self.surface_combo.currentData() or "obsidian")
        self._surface_theme = skey if skey in SURFACE_THEMES else "obsidian"
        self._settings["surface_theme"] = self._surface_theme
        self._profiles.save_settings({"surface_theme": self._surface_theme})
        self.apply_accent_theme(self._accent_theme, persist=False)
        self.show_toast(f"Surface → {SURFACE_THEMES[self._surface_theme][0]}", "ok")

    def _on_hud_ripples_toggled(self, checked: bool) -> None:
        self._settings["hud_anim_ripples"] = bool(checked)
        self._profiles.save_settings({"hud_anim_ripples": bool(checked)})
        if self._hud is not None:
            self._hud.set_anim_ripples(bool(checked))

    def _on_pick_hud_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose HUD Center Emblem (Cancel to clear)", "", "Images (*.png *.svg *.jpg *.webp)")
        self._settings["hud_center_logo"] = path
        self._profiles.save_settings({"hud_center_logo": path})
        if self._hud is not None:
            self._hud.set_center_logo(path)
        self.show_toast("Updated HUD center logo." if path else "Cleared HUD center logo.", "ok")

    def _on_status_pill_toggled(self, checked: bool) -> None:
        if checked:
            if self._status_pill is None:
                self._status_pill = StatusPillHudWindow()
            self._status_pill.set_target_screen(self.screen())
            self._status_pill.show()
            self._status_pill.raise_()
        elif self._status_pill is not None:
            self._status_pill.hide()

    def _open_speedflip_analyzer(self) -> None:
        def _get_st() -> tuple[float, float, tuple[int, ...]]:
            snap = self._worker.get_snapshot()
            return (snap.out_lx, -snap.out_ly, snap.active_buttons)
        SpeedflipAnalyzerDialog(_get_st, parent=self).exec()

    def _open_cadence_trainer(self) -> None:
        CadenceTrainerDialog(lambda: self._worker.get_snapshot().active_buttons, parent=self).exec()

    def _open_session_history(self) -> None:
        snap = self._worker.get_snapshot()
        SessionHistoryDialog(self._session_store.load(), snap.polling_hz, parent=self).exec()

    def _open_preset_browser(self) -> None:
        def _apply(prof: Profile) -> None:
            self._profiles.save_profile(prof)
            self._refresh_profile_views(select_name=prof.name)
            self.load_profile_by_name(prof.name)
            self.show_toast(f"Applied preset '{prof.name}'!", "ok")
        PresetBrowserDialog(_apply, parent=self).exec()

    def _export_profile_gist(self) -> None:
        prof = self._build_profile_from_ui(self._current_profile_name or "HybriStick Profile")
        try:
            url = export_profile_to_gist(prof)
            QApplication.clipboard().setText(url)
            self.show_toast(f"Published Gist & copied URL: {url}", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Gist Export Failed", str(exc))

    def _import_profile_gist(self) -> None:
        url, ok = QInputDialog.getText(self, "Import Profile from GitHub Gist", "Paste GitHub Gist URL or HYBRI1: code:")
        if not ok or not url.strip():
            return
        try:
            prof = import_profile_from_gist(url)
            self._profiles.save_profile(prof)
            self._refresh_profile_views(select_name=prof.name)
            self.load_profile_by_name(prof.name)
            self.show_toast(f"Imported Gist profile '{prof.name}'!", "ok")
        except Exception as exc:
            QMessageBox.warning(self, "Gist Import Failed", str(exc))

    def _open_launch_helper(self) -> None:
        vp = ""
        dev = self._detected_devices.get(str(self.device_combo.currentData() or ""))
        if dev is not None:
            vp = f"0x{dev.vendor:04x}/0x{dev.product:04x}"
        LaunchOptionsHelperDialog(vp, self._current_profile_name or "Default", parent=self).exec()

    def _on_hud_trails_toggled(self, checked: bool) -> None:
        self._settings["hud_show_trails"] = bool(checked)
        self._profiles.save_settings({"hud_show_trails": bool(checked)})
        if self._hud is not None:
            self._hud.set_show_trails(bool(checked))

    def _on_hud_ips_toggled(self, checked: bool) -> None:
        self._settings["hud_show_ips"] = bool(checked)
        self._profiles.save_settings({"hud_show_ips": bool(checked)})
        if self._hud is not None:
            self._hud.set_show_ips(bool(checked))

    def _on_virtual_identity_changed(self, _idx: int) -> None:
        key = str(self.virt_id_combo.currentData() or "xbox_one")
        self._settings["virtual_identity"] = key
        self._profiles.save_settings({"virtual_identity": key})
        self._worker.set_virtual_identity(key)
        self.show_toast(f"Virtual pad identity → {self.virt_id_combo.currentText()}", "ok")

    def _on_led_sync_toggled(self, checked: bool) -> None:
        self._settings["led_lightbar_sync"] = bool(checked)
        self._profiles.save_settings({"led_lightbar_sync": bool(checked)})
        if checked:
            sync_controller_lightbar(ACCENT_THEMES.get(self._accent_theme, ACCENT_THEMES["crimson"])[1])

    def _on_obs_server_toggled(self, checked: bool) -> None:
        self._settings["obs_server_enabled"] = bool(checked)
        self._profiles.save_settings({"obs_server_enabled": bool(checked)})
        if checked:
            try:
                url = self._obs_server.start()
                self.obs_url_lbl.setText(url)
                self.show_toast(f"OBS Browser Source live at {url}", "ok")
            except Exception as exc:
                self.show_toast(f"OBS server failed: {exc}", "warn")
        else:
            self._obs_server.stop()
            self.show_toast("OBS Browser Source server stopped.", "info")

    def _on_pad2_changed(self, _idx: int) -> None:
        path = str(self.pad2_combo.currentData() or "")
        if not path:
            if self._worker2 is not None:
                self._worker2.stop()
                self._worker2.close_fds()
                self._worker2 = None
            return
        if self._worker2 is None:
            self._worker2 = InputWorker(exclusive_grab=self._exclusive_grab, active=self._active)
            self._worker2.set_virtual_identity(str(self._settings.get("virtual_identity") or "xbox_one"), name_suffix="(Pad 2)")
            self._worker2.start()
        self._worker2.set_device(path)
        self._apply_pipeline_to_worker()
        self.show_toast(f"Pad 2 connected → {self.pad2_combo.currentText()}", "ok")

    def _handle_ctl_request(self, req: dict) -> dict:
        cmd = str(req.get("cmd", "")).lower()
        if cmd == "status":
            snap = self._worker.get_snapshot()
            macros_on = False
            if self._macro_config is not None:
                macros_on = bool(self._macro_config.get_settings().get("listening", True))
            return {
                "ok": True,
                "version": APP_VERSION,
                "profile": self._current_profile_name,
                "active": self._active,
                "device": snap.device_name,
                "polling_hz": round(snap.polling_hz, 1),
                "hud_visible": bool(self._hud is not None and self._hud.isVisible()),
                "hud_layout": str(self._settings.get("hud_layout") or "ps5"),
                "hud_style": str(self._settings.get("hud_style") or "obsidian"),
                "macros_enabled": macros_on,
            }
        if cmd == "profile":
            name = str(req.get("name", "")).strip()
            QTimer.singleShot(0, lambda n=name: self.load_profile_by_name(n))
            return {"ok": True, "profile": name}
        if cmd == "hud":
            act = str(req.get("action", "toggle")).lower()
            val = str(req.get("value", "")).strip()
            def _do_hud() -> None:
                if act == "toggle":
                    self.hud_btn.toggle()
                elif act == "show":
                    self.hud_btn.setChecked(True)
                elif act == "hide":
                    self.hud_btn.setChecked(False)
                elif act == "lock":
                    self._on_hud_lock_toggled(True)
                elif act == "unlock":
                    self._on_hud_lock_toggled(False)
                elif act == "layout" and val:
                    li = self.hud_layout_combo.findData(val)
                    if li >= 0:
                        self.hud_layout_combo.setCurrentIndex(li)
                elif act == "style" and val:
                    si = self.hud_style_combo.findData(val)
                    if si >= 0:
                        self.hud_style_combo.setCurrentIndex(si)
            QTimer.singleShot(0, _do_hud)
            return {"ok": True, "hud": act, "value": val}
        if cmd == "macro":
            st = str(req.get("state", "toggle")).lower()
            def _do_macro() -> None:
                if self._macro_engine is None:
                    return
                if st == "on":
                    self._macro_engine.set_listening(True)
                elif st == "off":
                    self._macro_engine.set_listening(False)
                else:
                    self._macro_engine.toggle_listening()
            QTimer.singleShot(0, _do_macro)
            return {"ok": True, "macro": st}
        if cmd == "active":
            st = str(req.get("state", "toggle")).lower()
            def _do_act() -> None:
                if st == "on":
                    self.master_btn.setChecked(True)
                elif st == "off":
                    self.master_btn.setChecked(False)
                else:
                    self.master_btn.toggle()
            QTimer.singleShot(0, _do_act)
            return {"ok": True, "active": st}
        if cmd == "gamepad-macro":
            mid = str(req.get("macro_id", "")).strip()
            QTimer.singleShot(0, lambda m=mid: self._trigger_native_gamepad_macro(m))
            return {"ok": True, "macro_id": mid}
        return {"ok": False, "error": f"Unknown command: {cmd}"}

    def _selected_list_profile_name(self) -> str:
        item = self.profile_list.currentItem()
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _load_selected_profile(self) -> None:
        name = self._selected_list_profile_name()
        if name:
            self.load_profile_by_name(name)

    def _build_profile_from_ui(self, name: str, description: str = "", builtin: bool = False) -> Profile:
        return Profile(
            name=name,
            description=description,
            left_stick=self._left_cfg,
            right_stick=self._right_cfg,
            right_stick_enabled=self._right_enabled,
            builtin=builtin,
            stall_suppressor=self._stall_cfg,
            lt_trigger=self._lt_cfg,
            rt_trigger=self._rt_cfg,
            button_remaps=tuple(sorted(self._button_remaps.items())),
            match_window=self._match_window,
            swap_sticks=self._swap_sticks,
            mode_shift=self._mode_shift_cfg,
            button_chords=tuple(self._button_chords),
        )

    def _save_current_profile(self) -> None:
        name = self._current_profile_name or self._selected_list_profile_name()
        if not name:
            self._save_profile_as()
            return
        desc = ""
        builtin = False
        try:
            existing = self._profiles.load_profile(name)
            desc = existing.description
            builtin = existing.builtin
        except FileNotFoundError:
            pass
        prof = self._build_profile_from_ui(name, description=desc, builtin=builtin)
        self._profiles.save_profile(prof)
        self._mark_profile_dirty(False)
        self._reset_undo_history()
        self._refresh_profile_views(select_name=name)
        self._show_profile_feedback(f"Saved '{name}'")
        if self.isVisible():
            self.show_toast(f"Saved profile '{name}'", "ok")

    def _save_profile_as(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            "Save Profile As",
            "Enter a name for the new profile:",
            text=f"{self._current_profile_name} Custom".strip(),
        )
        if not ok or not name.strip():
            return
        desc, _ = QInputDialog.getText(
            self,
            "Profile Description",
            "Optional description:",
        )
        clean_name = name.strip()
        prof = self._build_profile_from_ui(clean_name, description=desc.strip(), builtin=False)
        self._profiles.save_profile(prof)
        self._current_profile_name = clean_name
        self._mark_profile_dirty(False)
        self._reset_undo_history()
        self._refresh_profile_views(select_name=clean_name)
        self._show_profile_feedback(f"Created profile '{clean_name}'")

    def _rename_selected_profile(self) -> None:
        old_name = self._selected_list_profile_name()
        if not old_name:
            return
        new_name, ok = QInputDialog.getText(
            self,
            "Rename Profile",
            f"New name for '{old_name}':",
            text=old_name,
        )
        if not ok or not new_name.strip() or new_name.strip() == old_name:
            return
        try:
            renamed = self._profiles.rename_profile(old_name, new_name.strip())
        except (FileNotFoundError, ValueError) as exc:
            QMessageBox.warning(self, "Rename Failed", str(exc))
            return
        if self._current_profile_name == old_name:
            self._current_profile_name = renamed.name
        self._refresh_profile_views(select_name=renamed.name)

    def _set_selected_default(self) -> None:
        name = self._selected_list_profile_name()
        if not name:
            return
        self._profiles.set_default_profile(name)
        self._refresh_profile_views(select_name=name)

    def _delete_selected_profile(self) -> None:
        name = self._selected_list_profile_name()
        if not name:
            return
        ans = QMessageBox.question(
            self,
            "Delete Profile",
            f"Delete profile '{name}' permanently?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            self._profiles.delete_profile(name)
        except FileNotFoundError as exc:
            QMessageBox.warning(self, "Delete Failed", str(exc))
            return
        next_default = self._profiles.get_default_profile_name()
        self._refresh_profile_views(select_name=next_default)
        if self._current_profile_name == name and next_default:
            self.load_profile_by_name(next_default)

    # ------------------------------------------------------------------
    # High-FPS Snapshot Loop
    # ------------------------------------------------------------------

    def _update_master_label(self, snap) -> None:
        if not self._active:
            text = "PAUSED / UNGRABBED"
        elif snap.grabbed:
            text = "ACTIVE / GRABBED"
        elif snap.connected and not self._exclusive_grab:
            text = "ACTIVE / SHARED"
        else:
            text = "ACTIVE / STANDBY"
        if text != self._last_master_label:
            self._last_master_label = text
            self.master_btn.setText(text)

    @staticmethod
    def _overlay_circle_stick(raw_x: float, raw_y: float, dz: float = 0.05) -> tuple[float, float]:
        """Smooth normal 5% circular deadzone & unit-circle clamp for clean HUD stick visuals."""
        r = math.hypot(raw_x, raw_y)
        if r <= dz:
            return (0.0, 0.0)
        scaled = min(1.0, (r - dz) / (1.0 - dz))
        k = scaled / r
        return (raw_x * k, raw_y * k)

    def _on_ui_tick(self) -> None:
        if self._binding_stall_btn:
            captured = self._worker.poll_captured_button()
            if captured is not None:
                code, name = captured
                self._binding_stall_btn = False
                self._stall_cfg = replace(self._stall_cfg, button_code=code, button_name=name)
                self._update_stall_bind_label()
                self._update_control_enablement()
                self._mark_profile_dirty(True)
                self._apply_pipeline_to_worker()

        snap = self._worker.get_snapshot()

        if snap.stall_suppressed:
            _set_pill_state(self.stall_status_pill, "SUPPRESSING", "err")
        elif self._stall_cfg.enabled and self._stall_cfg.button_code >= 0:
            _set_pill_state(self.stall_status_pill, "ACTIVE", "ok")
        elif self._stall_cfg.enabled:
            _set_pill_state(self.stall_status_pill, "UNBOUND", "warn")
        else:
            _set_pill_state(self.stall_status_pill, "OFF", "")

        # Connection status dot.
        if snap.connected and snap.grabbed and self._active:
            self.status_dot.set_color("#36E080")
        elif snap.connected and self._active:
            self.status_dot.set_color("#FFB647")
        elif snap.connected:
            self.status_dot.set_color("#00E5FF")
        else:
            self.status_dot.set_color("#FF2E4C")

        self._update_master_label(snap)

        if snap.uinput_ready:
            _set_pill_state(self.uinput_pill, "UINPUT: READY", "ok")
        elif snap.error_message:
            _set_pill_state(self.uinput_pill, "UINPUT: ERROR", "err")
        else:
            _set_pill_state(self.uinput_pill, "UINPUT: STANDBY", "")

        if snap.error_message:
            msg_text = snap.error_message
            is_err = True
        elif snap.connected:
            mode = (
                "Grabbed exclusively"
                if snap.grabbed
                else ("Paused (ungrabbed)" if not self._active else "Shared (not grabbed)")
            )
            msg_text = f"{snap.device_name}  ·  {mode}"
            is_err = False
        else:
            msg_text = "No physical controller detected — drag visualizer to preview curves."
            is_err = False

        if msg_text != self._last_status_msg:
            self._last_status_msg = msg_text
            self.status_message_lbl.setText(msg_text)
        if is_err != self._last_status_err:
            self._last_status_err = is_err
            self.status_message_lbl.setStyleSheet("color: #FF6E83;" if is_err else "color: #7A8299;")

        # Select telemetry coordinates (convert evdev Y-down to Cartesian Y-up for display).
        cfg = self._active_stick_config()
        if self._sim_active:
            rx, ry = self._sim_raw_x, self._sim_raw_y
            if self._editing_stick == "right" and not self._right_enabled:
                ox, oy = rx, ry
            else:
                ox, oy = self._sim_proc.process(rx, ry, cfg, self._active_lut, dt=0.012)
        elif self._editing_stick == "left":
            rx, ry = snap.raw_lx, -snap.raw_ly
            ox, oy = snap.out_lx, -snap.out_ly
        else:
            rx, ry = snap.raw_rx, -snap.raw_ry
            ox, oy = snap.out_rx, -snap.out_ry

        self.visualizer.set_stall_suppressed(snap.stall_suppressed and self._editing_stick == "left")
        self.visualizer.set_macro_suppressed(snap.macro_suppressed and self._editing_stick == "left")
        self.visualizer.set_peak_reach(snap.peak_lr if self._editing_stick == "left" else snap.peak_rr)
        self.visualizer.set_state(rx, ry, ox, oy)

        if self.diag_bar.isVisible():
            err_pct, cov = self.visualizer.get_circularity_stats()
            self.diag_err_lbl.setText(
                f"CIRC ERR: {err_pct:.1f}% ({cov}/72)" if cov > 0 else "CIRC ERR: -- (0/72)"
            )
            raw_mag = math.hypot(rx, ry)
            if raw_mag > 0.15:
                ang = math.degrees(math.atan2(ry, rx)) % 360.0
                d45 = abs(((ang + 45.0) % 90.0) - 45.0)
                self.diag_ang_lbl.setText(f"ANG: {ang:5.1f}° (Δ45: {d45:.1f}°)")
            else:
                self.diag_ang_lbl.setText("ANG: --°")
            if raw_mag < 0.35:
                self.diag_drift_lbl.setText(f"DRIFT: {raw_mag:.3f}")
            if snap.polling_hz > 1.0:
                self._hz_min = snap.polling_hz if self._hz_count == 0 else min(self._hz_min, snap.polling_hz)
                self._hz_max = max(self._hz_max, snap.polling_hz)
                self._hz_sum += snap.polling_hz
                self._hz_count += 1
                avg_hz = self._hz_sum / float(self._hz_count)
                self.diag_hz_lbl.setText(f"HZ: {self._hz_min:.0f} / {avg_hz:.0f} / {self._hz_max:.0f}")
            self.sparkline.push_sample(snap.polling_hz, snap.latency_us)

        if self._hud is not None and self._hud._user_enabled:
            raw_hud_lx = rx if (self._sim_active and self._editing_stick == "left") else snap.raw_lx
            raw_hud_ly = ry if (self._sim_active and self._editing_stick == "left") else -snap.raw_ly
            raw_hud_rx = rx if (self._sim_active and self._editing_stick == "right") else snap.raw_rx
            raw_hud_ry = ry if (self._sim_active and self._editing_stick == "right") else -snap.raw_ry
            hud_lx, hud_ly = self._overlay_circle_stick(raw_hud_lx, raw_hud_ly)
            hud_rx, hud_ry = self._overlay_circle_stick(raw_hud_rx, raw_hud_ry)
            self._hud.set_controller_state(
                lx=hud_lx,
                ly=hud_ly,
                rx=hud_rx,
                ry=hud_ry,
                lt=snap.out_lt / 255.0,
                rt=snap.out_rt / 255.0,
                active_buttons=snap.active_buttons,
                hat_x=snap.hat_x,
                hat_y=snap.hat_y,
                profile_name=self._current_profile_name,
                macro_name=self._active_macro_label,
            )

        # Q5: In-Game Radial Profile-Switch Wheel (hold chord, tilt Left Stick, release to switch)
        if bool(self._settings.get("radial_wheel_enabled", True)):
            c1, c2 = self._radial_chord_codes()
            bset = set(snap.active_buttons)
            chord_held = (c1 in bset and c2 in bset)
            if chord_held:
                if not self._radial_wheel_active:
                    if self._radial_wheel is None:
                        self._radial_wheel = RadialProfileWheelWindow()
                    self._radial_wheel.set_accent_color(self._resolve_hud_accent())
                    self._radial_wheel.set_target_screen(self.screen())
                    names = [p.name for p in self._profiles.list_profiles()]
                    self._radial_wheel.open_wheel(names, self._current_profile_name)
                    self._radial_wheel_active = True
                if self._radial_wheel is not None:
                    self._radial_wheel.update_stick(snap.raw_lx, -snap.raw_ly)
            elif self._radial_wheel_active:
                self._radial_wheel_active = False
                chosen = self._radial_wheel.selected_profile_name() if self._radial_wheel is not None else None
                if self._radial_wheel is not None:
                    self._radial_wheel.hide()
                if chosen and chosen != self._current_profile_name:
                    self.load_profile_by_name(chosen)
                    if bool(self._settings.get("haptic_profile_pulse", True)):
                        self._worker.pulse_rumble(duration_ms=55)

        if self._obs_server.is_running():
            obs_lx, obs_ly = self._overlay_circle_stick(snap.raw_lx, -snap.raw_ly)
            obs_rx, obs_ry = self._overlay_circle_stick(snap.raw_rx, -snap.raw_ry)
            self._obs_server.update_state({
                "lx": obs_lx,
                "ly": obs_ly,
                "rx": obs_rx,
                "ry": obs_ry,
                "lt": snap.out_lt / 255.0,
                "rt": snap.out_rt / 255.0,
                "buttons": list(snap.active_buttons),
                "accent": self._resolve_hud_accent(),
                "layout": str(self._settings.get("hud_layout") or "ps5"),
                "style": str(self._settings.get("hud_style") or "obsidian"),
                "button_colors": dict(self._settings.get("hud_button_colors") or {}),
            })

        if self._status_pill is not None and self._status_pill.isVisible():
            self._status_pill.set_status(
                self._current_profile_name or "Default",
                self._active,
                snap.polling_hz,
                self._resolve_hud_accent(),
            )

        self.input_monitor.set_state(
            snap.raw_lt,
            snap.out_lt,
            snap.raw_rt,
            snap.out_rt,
            snap.active_buttons,
            hat_x=snap.hat_x,
            hat_y=snap.hat_y,
            lt_hair=(self._lt_cfg.hair_trigger, self._lt_cfg.hair_threshold),
            rt_hair=(self._rt_cfg.hair_trigger, self._rt_cfg.hair_threshold),
        )

        lt_pct = int(round(snap.out_lt * 100.0 / 255.0))
        rt_pct = int(round(snap.out_rt * 100.0 / 255.0))
        _set_pill_state(
            self.trig_live_pill,
            f"LT {lt_pct}% · RT {rt_pct}%",
            "ok" if (lt_pct > 0 or rt_pct > 0) else "",
        )
        sel_trig = self.trig_seg.current_key()
        t_cfg = self._lt_cfg if sel_trig == "lt" else self._rt_cfg
        self.trig_bar.set_state(
            "LT" if sel_trig == "lt" else "RT",
            snap.raw_lt if sel_trig == "lt" else snap.raw_rt,
            snap.out_lt if sel_trig == "lt" else snap.out_rt,
            t_cfg.inner_deadzone,
            t_cfg.outer_deadzone,
            t_cfg.hair_trigger,
            t_cfg.hair_threshold,
        )

        # Plot exact Stage 1 -> Stage 2 curve operating point so the dot rides directly on the curve.
        post_dz_r = compute_post_deadzone_magnitude(rx, ry, cfg)
        curved_r = eval_curve_lut(self._active_lut, post_dz_r) if post_dz_r > 1e-9 else 0.0
        self.curve_widget.set_operating_point(post_dz_r, curved_r)

        out_mag = math.hypot(ox, oy)
        self.badge_raw.set_value(f"{rx:+.2f}, {ry:+.2f}", "#00E5FF")
        self.badge_out.set_value(f"{ox:+.2f}, {oy:+.2f}", "#FF4D67")
        self.badge_mag.set_value(f"{out_mag:.3f}", "#E8ECF5")
        self.badge_hz.set_value(f"{snap.polling_hz:.0f} Hz", "#36E080" if snap.polling_hz > 0 else "#7A8299")
        lat_text = f"{snap.latency_us:.0f} µs" if snap.latency_us >= 10 else f"{snap.latency_us:.1f} µs"
        self.badge_lat.set_value(lat_text, "#00E5FF" if snap.connected else "#7A8299")

    # ------------------------------------------------------------------
    # Event Filtering & Lifecycle
    # ------------------------------------------------------------------

    def eventFilter(self, obj, event) -> bool:
        if self._macro_engine is not None and event.type() in (
            QEvent.Type.KeyPress,
            QEvent.Type.KeyRelease,
        ):
            if self._macro_engine.is_capturing() or self._macro_engine.is_recording():
                if isinstance(event, QKeyEvent) and not event.isAutoRepeat():
                    tok = _qt_key_to_macro_token(event.key())
                    if tok:
                        self._macro_engine.handle_key_event(
                            tok, event.type() == QEvent.Type.KeyPress
                        )
                        return True
        return super().eventFilter(obj, event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._ui_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        if not self._force_quit:
            if not self._ui_timer.isActive():
                self._ui_timer.start()
            if not self._hotplug_timer.isActive():
                self._hotplug_timer.start()
        super().showEvent(event)

    def _shutdown_services(self) -> None:
        """Idempotent teardown shared by quit_application() and closeEvent()."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._save_window_state()
        self._ui_timer.stop()
        self._hotplug_timer.stop()
        self._auto_switch_timer.stop()
        self._battery_timer.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self._tray is not None:
            self._tray.hide()
        if self._hud is not None:
            self._hud.close()
        if self._radial_wheel is not None:
            self._radial_wheel.close()
        if self._status_pill is not None:
            self._status_pill.close()
        if self._hz_count > 0 or self.visualizer.get_heatmap_samples() > 0:
            err_pct, _cov = self.visualizer.get_circularity_stats()
            avg_hz = (self._hz_sum / float(self._hz_count)) if self._hz_count > 0 else 0.0
            try:
                self._session_store.append_session({
                    "profile": self._current_profile_name or "Default",
                    "avg_hz": round(avg_hz, 1),
                    "circ_err": round(err_pct, 2),
                    "heat_samples": self.visualizer.get_heatmap_samples(),
                })
            except Exception as exc:
                self._logger.warning("Failed to append session history: %s", exc)
        self._obs_server.stop()
        if self._ctl_server is not None:
            self._ctl_server.stop()
        if self._worker2 is not None:
            self._worker2.stop()
            self._worker2.close_fds()
            self._worker2 = None
        self._worker.stop()

    def quit_application(self) -> None:
        self._force_quit = True
        self._shutdown_services()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            not self._force_quit
            and self._minimize_to_tray
            and self._tray is not None
            and self._tray.isVisible()
        ):
            event.ignore()
            self.hide()
            if not self._tray_notified:
                self._tray_notified = True
                self._tray.showMessage(
                    "HybriStick Linux",
                    "Still running in the system tray. Right-click the tray icon to switch profiles or quit.",
                    QSystemTrayIcon.MessageIcon.Information,
                    2500,
                )
            return

        self._shutdown_services()
        super().closeEvent(event)
