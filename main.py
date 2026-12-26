#!/usr/bin/env python3
"""HybriStick Linux entry point — All-in-One Deadzone Tuner + Rocket League Macro Engine."""

from __future__ import annotations

import argparse
import atexit
from pathlib import Path
import signal
import sys

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from gui import MainWindow, load_stylesheet
from input_worker import InputWorker
from macros.config import ConfigManager as MacroConfigManager
from macros.engine import MacroEngine
from macros.kbm_listener import GlobalKbmListener
from macros.sound import SoundCues
from macros.uinput_out import create_virtual_input
from macros.window_detect import ActiveProfileDetector
from profiles import ProfileManager


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="HybriStick Linux — Low-latency stick tuner & Rocket League macro suite"
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start minimized to the system tray when available.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    app = QApplication(sys.argv)
    app.setApplicationName("HybriStick Linux")
    app.setDesktopFileName("hybristick-linux")
    app.setQuitOnLastWindowClosed(False)

    css = load_stylesheet()
    if css:
        app.setStyleSheet(css)

    profile_manager = ProfileManager()
    settings = profile_manager.load_settings()

    worker = InputWorker(
        exclusive_grab=bool(settings.get("exclusive_grab", True)),
        active=True,
    )

    macro_config = MacroConfigManager()
    virtual_kbm = create_virtual_input()
    sound_cues = SoundCues()
    profile_detector = ActiveProfileDetector(
        get_profiles=macro_config.get_profiles,
        on_change=lambda _ids: None,
    )

    def _get_active_macro_profiles() -> list[str]:
        snap = macro_config.get_fast_snapshot()
        m_settings = snap.get("settings") or {}
        if not bool(m_settings.get("only_when_rl_focused", False)):
            return [str(p.get("id")) for p in (snap.get("profiles") or []) if p.get("enabled", True)]
        try:
            active = profile_detector.get_active_profiles()
            return active if active else ["global"]
        except Exception:
            return ["global", "rocket_league"]

    macro_event_sink: list = []

    def _on_macro_event(ev_type: str, payload: dict) -> None:
        if macro_event_sink:
            macro_event_sink[0](ev_type, payload)

    macro_engine = MacroEngine(
        config=macro_config,
        virtual_input=virtual_kbm,
        sound=sound_cues,
        on_event=_on_macro_event,
        get_active_profiles=_get_active_macro_profiles,
    )
    # Bridge physical gamepad button/D-pad events, left-stick X, and macro stick neutralization.
    macro_engine.attach_input_monitor(worker)  # type: ignore[arg-type]
    macro_engine.set_active_macro_callback(worker.set_macro_stick_suppress)
    worker.set_button_callback(macro_engine.handle_key_event)
    worker.set_macro_hooks(
        should_swallow=macro_engine.should_swallow_gamepad_token,
        should_pre_suppress=macro_engine.should_pre_suppress_stick,
    )
    kbm_listener = GlobalKbmListener(macro_engine.handle_key_event)

    # Guarantee physical controller ungrab & macro key release on exit, signals, or crash.
    def _cleanup() -> None:
        try:
            kbm_listener.stop()
            profile_detector.stop()
            macro_engine.stop_all_macros()
            virtual_kbm.close()
        except Exception:
            pass
        worker.stop()
        worker.close_fds()

    atexit.register(_cleanup)
    app.aboutToQuit.connect(_cleanup)

    prev_excepthook = sys.excepthook

    def _excepthook(exc_type, exc_value, exc_tb) -> None:
        try:
            profile_detector.stop()
            macro_engine.stop_all_macros()
            worker.release_all()
        finally:
            prev_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _excepthook

    def _handle_signal(_signum: int, _frame) -> None:
        profile_detector.stop()
        macro_engine.stop_all_macros()
        worker.release_all()
        app.quit()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _handle_signal)

    # Periodic empty timer lets CPython deliver POSIX signals while Qt's event loop runs.
    sig_timer = QTimer()
    sig_timer.start(250)
    sig_timer.timeout.connect(lambda: None)

    start_min = bool(args.minimized or settings.get("start_minimized", False))
    window = MainWindow(
        worker=worker,
        profile_manager=profile_manager,
        macro_config=macro_config,
        macro_engine=macro_engine,
        enable_tray=True,
        start_minimized=start_min,
    )
    if window.macro_tab is not None:
        macro_event_sink.append(window.macro_tab.handle_engine_event)

    kbm_listener.start()
    profile_detector.start()
    worker.start()

    if not start_min:
        window.show()

    exit_code = app.exec()
    _cleanup()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
