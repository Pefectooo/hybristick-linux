"""Modal dialogs for HybriStick Linux: Speedflip Readiness Check and Release Changelog / Self-Updater."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from typing import Any, Callable
import urllib.request
import zipfile

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

GITHUB_RELEASES_API = "https://api.github.com/repos/Pefectooo/hybristick-linux/releases"


def _parse_version_tuple(tag: str) -> tuple[int, ...]:
    clean = str(tag or "").strip().lstrip("vV")
    parts: list[int] = []
    for seg in clean.split("."):
        digits = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer_version(latest_tag: str, current_version: str) -> bool:
    return _parse_version_tuple(latest_tag) > _parse_version_tuple(current_version)


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Safely extract a zip archive preventing Zip Slip / path traversal."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (dest_resolved / member.filename).resolve()
            if not str(target).startswith(str(dest_resolved) + os.sep) and target != dest_resolved:
                raise ValueError(f"Unsafe path in archive: {member.filename}")
        zf.extractall(dest_resolved)


class HealthDoctorDialog(QDialog):
    """Combined System & Input Health Doctor + Controller Speedflip Parity checklist."""

    def __init__(
        self,
        get_checks: Callable[[], list[tuple[str, str, bool]]],
        on_fix_all: Callable[[], None],
        get_system_checks: Callable[[], list[tuple[str, str, bool]]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("HybriStick Health Doctor & Speedflip Check")
        self.setMinimumWidth(560)
        self._get_checks = get_checks
        self._get_system_checks = get_system_checks
        self._on_fix_all = on_fix_all
        self._sys_layout: QVBoxLayout | None = None
        self._rows_layout: QVBoxLayout | None = None
        self._build_ui()
        self.refresh_checks()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        if self._get_system_checks is not None:
            sys_hdr = QLabel("SYSTEM & CONTROLLER HEALTH", self)
            sys_hdr.setObjectName("SectionHeader")
            root.addWidget(sys_hdr)
            sys_card = QFrame(self)
            sys_card.setObjectName("Card")
            self._sys_layout = QVBoxLayout(sys_card)
            self._sys_layout.setContentsMargins(14, 10, 14, 10)
            self._sys_layout.setSpacing(6)
            root.addWidget(sys_card)

        hdr = QLabel("CONTROLLER SPEEDFLIP PARITY (MUSTY PACK)", self)
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        sub = QLabel(
            "Verifies the 5 settings required for controller Speedflip macros to match keyboard timing "
            "on Musty's Speedflip Pack (A503-264C-A7EB-D282).",
            self,
        )
        sub.setObjectName("MutedText")
        sub.setWordWrap(True)
        root.addWidget(sub)

        card = QFrame(self)
        card.setObjectName("Card")
        self._rows_layout = QVBoxLayout(card)
        self._rows_layout.setContentsMargins(14, 10, 14, 10)
        self._rows_layout.setSpacing(6)
        root.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.summary_lbl = QLabel("", self)
        self.summary_lbl.setObjectName("MutedText")
        btn_row.addWidget(self.summary_lbl, 1)

        self.fix_btn = QPushButton("Fix Speedflip && Save", self)
        self.fix_btn.setObjectName("PrimaryBtn")
        self.fix_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fix_btn.clicked.connect(self._handle_fix_all)
        btn_row.addWidget(self.fix_btn)

        self.logs_btn = QPushButton("View Logs", self)
        self.logs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.logs_btn.setToolTip("Inspect ~/.cache/hybristick-linux/hybristick.log")
        self.logs_btn.clicked.connect(self._open_log_viewer)
        btn_row.addWidget(self.logs_btn)

        close_btn = QPushButton("Close", self)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

    def _populate_rows(self, layout: QVBoxLayout, checks: list[tuple[str, str, bool]], fail_label: str) -> int:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        passed = 0
        for title, detail, ok in checks:
            if ok:
                passed += 1
            row_w = QWidget(self)
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 2, 0, 2)
            rl.setSpacing(10)

            pill = QLabel("PASS" if ok else fail_label, row_w)
            pill.setObjectName("StatusPill")
            pill.setProperty("state", "ok" if ok else "warn")
            pill.setFixedWidth(48)
            pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            rl.addWidget(pill)

            text_col = QVBoxLayout()
            text_col.setSpacing(1)
            t_lbl = QLabel(title, row_w)
            t_lbl.setObjectName("ControlLabel")
            d_lbl = QLabel(detail, row_w)
            d_lbl.setObjectName("MutedText")
            d_lbl.setWordWrap(True)
            text_col.addWidget(t_lbl)
            text_col.addWidget(d_lbl)
            rl.addLayout(text_col, 1)

            layout.addWidget(row_w)
        return passed

    def refresh_checks(self) -> list[tuple[str, str, bool]]:
        if self._sys_layout is not None and self._get_system_checks is not None:
            self._populate_rows(self._sys_layout, self._get_system_checks(), "WARN")

        assert self._rows_layout is not None
        checks = self._get_checks()
        passed = self._populate_rows(self._rows_layout, checks, "FIX")

        all_ok = passed == len(checks)
        self.summary_lbl.setText(
            "All Speedflip checks passed — ready for Musty's pack!"
            if all_ok
            else f"{passed}/{len(checks)} Speedflip checks passed."
        )
        self.fix_btn.setEnabled(not all_ok)
        return checks

    def _handle_fix_all(self) -> None:
        self._on_fix_all()
        self.refresh_checks()

    def _open_log_viewer(self) -> None:
        from v3_1_services import default_log_path, read_diagnostic_log

        dlg = QDialog(self)
        dlg.setWindowTitle(f"HybriStick Diagnostic Log — {default_log_path()}")
        dlg.resize(640, 380)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        view = QTextBrowser(dlg)
        view.setPlainText(read_diagnostic_log())
        lay.addWidget(view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cls = QPushButton("Close", dlg)
        cls.clicked.connect(dlg.accept)
        row.addWidget(cls)
        lay.addLayout(row)
        dlg.exec()


SpeedflipReadinessDialog = HealthDoctorDialog


class ShortcutsDialog(QDialog):
    """Compact keyboard shortcuts & interaction tips cheatsheet."""

    _ITEMS: tuple[tuple[str, str], ...] = (
        ("Ctrl + K", "Open Quick Command Palette (fuzzy search actions, profiles & macros)"),
        ("Ctrl + Shift + H", "Toggle Gamepad Overlay HUD"),
        ("Ctrl + M", "Toggle Compact Mini Mode"),
        ("Ctrl + Z", "Undo last stick / trigger / curve edit"),
        ("Ctrl + Y  /  Ctrl + Shift + Z", "Redo undone edit"),
        ("Ctrl + S", "Save active tuning profile"),
        ("Left-Drag Visualizer", "Simulate physical stick input without a controller"),
        ("Right-Click Visualizer", "Pin or unpin a test point on the stick plot"),
        ("Double-Click Slider / Node", "Reset slider to default or snap Bezier node to 1:1"),
        ("F8 (configurable)", "Global master toggle for KBM macro engine"),
        ("Esc", "Cancel active hotkey or button binding capture"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("HybriStick Linux — Shortcuts & Tips")
        self.setMinimumWidth(460)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("KEYBOARD SHORTCUTS & INTERACTION TIPS", self)
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        card = QFrame(self)
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 10, 14, 10)
        cl.setSpacing(6)
        for keys, desc in self._ITEMS:
            row = QHBoxLayout()
            row.setSpacing(12)
            k_lbl = QLabel(keys, card)
            k_lbl.setObjectName("StatusPill")
            k_lbl.setMinimumWidth(165)
            d_lbl = QLabel(desc, card)
            d_lbl.setObjectName("ControlLabel")
            d_lbl.setWordWrap(True)
            row.addWidget(k_lbl)
            row.addWidget(d_lbl, 1)
            cl.addLayout(row)
        root.addWidget(card)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        ok_btn = QPushButton("Got it", self)
        ok_btn.setObjectName("PrimaryBtn")
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ok_btn.clicked.connect(self.accept)
        close_row.addWidget(ok_btn)
        root.addLayout(close_row)


class CommandPaletteDialog(QDialog):
    """Ctrl+K fuzzy command launcher for profiles, tabs, macros, and app actions."""

    def __init__(
        self,
        commands: list[tuple[str, str, Callable[[], None]]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Quick Command Palette (Ctrl+K)")
        self.setMinimumSize(480, 360)
        self._commands = commands
        self._filtered: list[tuple[str, str, Callable[[], None]]] = list(commands)
        self._build_ui()
        self._apply_filter("")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("Type a command, profile, tab, or macro...")
        self.search_edit.textChanged.connect(self._apply_filter)
        self.search_edit.returnPressed.connect(self._execute_selected)
        root.addWidget(self.search_edit)

        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("ProfileList")
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._execute_selected())
        root.addWidget(self.list_widget, 1)

        hint = QLabel("↑/↓ Navigate  ·  Enter Run  ·  Esc Close", self)
        hint.setObjectName("MutedText")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(hint)

        self.search_edit.setFocus()

    def _apply_filter(self, text: str) -> None:
        q = text.strip().lower()
        terms = [t for t in q.split() if t]
        self.list_widget.clear()
        self._filtered = []
        for cat, title, cb in self._commands:
            hay = f"{cat} {title}".lower()
            if all(t in hay for t in terms):
                self._filtered.append((cat, title, cb))
                item = QListWidgetItem(f"[{cat}]  {title}")
                self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Down and self.list_widget.count() > 0:
            nxt = (self.list_widget.currentRow() + 1) % self.list_widget.count()
            self.list_widget.setCurrentRow(nxt)
            return
        if key == Qt.Key.Key_Up and self.list_widget.count() > 0:
            prv = (self.list_widget.currentRow() - 1) % self.list_widget.count()
            self.list_widget.setCurrentRow(prv)
            return
        super().keyPressEvent(event)

    def _execute_selected(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._filtered):
            _, _, cb = self._filtered[row]
            self.accept()
            cb()


class ReleaseUpdatesDialog(QDialog):
    """Per-version GitHub Release Changelog Viewer + One-Click Safe Self-Updater."""

    _releases_loaded_sig = pyqtSignal(list, str)
    _upgrade_done_sig = pyqtSignal(bool, str)

    def __init__(
        self,
        current_version: str,
        initial_releases: list[dict[str, Any]] | None = None,
        on_restart_requested: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("HybriStick Linux — Updates & Release Notes")
        self.setMinimumSize(580, 440)
        self._current_version = current_version
        self._releases: list[dict[str, Any]] = []
        self._on_restart_requested = on_restart_requested

        self._releases_loaded_sig.connect(self._on_releases_loaded)
        self._upgrade_done_sig.connect(self._on_upgrade_done)
        self._build_ui()

        if initial_releases is not None:
            self._on_releases_loaded(initial_releases, "")
        else:
            self._fetch_releases_async()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        hdr = QLabel("RELEASE NOTES BY VERSION", self)
        hdr.setObjectName("SectionHeader")
        top.addWidget(hdr)
        top.addStretch(1)

        self.status_pill = QLabel("Checking GitHub...", self)
        self.status_pill.setObjectName("StatusPill")
        top.addWidget(self.status_pill)
        root.addLayout(top)

        ver_row = QHBoxLayout()
        ver_row.setSpacing(8)
        ver_lbl = QLabel("Selected Version", self)
        ver_lbl.setObjectName("ControlLabel")
        ver_row.addWidget(ver_lbl)

        self.version_combo = QComboBox(self)
        self.version_combo.currentIndexChanged.connect(self._on_version_selected)
        ver_row.addWidget(self.version_combo, 1)

        self.cur_lbl = QLabel(f"Installed: v{self._current_version}", self)
        self.cur_lbl.setObjectName("MutedText")
        ver_row.addWidget(self.cur_lbl)
        root.addLayout(ver_row)

        self.notes_view = QTextBrowser(self)
        self.notes_view.setOpenExternalLinks(True)
        self.notes_view.setStyleSheet(
            "QTextBrowser { background-color: #0F1117; border: 1px solid #232734; "
            "border-radius: 10px; padding: 10px; color: #E8ECF5; font-size: 12px; }"
        )
        self.notes_view.setMarkdown("Fetching releases from GitHub...")
        root.addWidget(self.notes_view, 1)

        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.progress_lbl = QLabel("", self)
        self.progress_lbl.setObjectName("MutedText")
        bot.addWidget(self.progress_lbl, 1)

        self.upgrade_btn = QPushButton("Download && Upgrade Now", self)
        self.upgrade_btn.setObjectName("PrimaryBtn")
        self.upgrade_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.upgrade_btn.setEnabled(False)
        self.upgrade_btn.clicked.connect(self._start_upgrade)
        bot.addWidget(self.upgrade_btn)

        close_btn = QPushButton("Close", self)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        bot.addWidget(close_btn)
        root.addLayout(bot)

    def _fetch_releases_async(self) -> None:
        def _worker() -> None:
            try:
                req = urllib.request.Request(
                    GITHUB_RELEASES_API,
                    headers={"User-Agent": f"HybriStick-Linux/{self._current_version}"},
                )
                with urllib.request.urlopen(req, timeout=6.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if not isinstance(data, list):
                    self._releases_loaded_sig.emit([], "Unexpected GitHub response.")
                    return
                self._releases_loaded_sig.emit(data, "")
            except Exception as exc:
                self._releases_loaded_sig.emit([], f"Could not fetch releases: {exc}")

        threading.Thread(target=_worker, name="hybristick-releases-fetch", daemon=True).start()

    def _on_releases_loaded(self, releases: list, err: str) -> None:
        if err:
            self.status_pill.setText("OFFLINE")
            self.status_pill.setProperty("state", "warn")
            self.status_pill.style().unpolish(self.status_pill)
            self.status_pill.style().polish(self.status_pill)
            self.notes_view.setMarkdown(f"**Error:** {err}")
            return

        self._releases = [r for r in releases if isinstance(r, dict) and not r.get("draft")]
        self.version_combo.blockSignals(True)
        self.version_combo.clear()
        for idx, rel in enumerate(self._releases):
            tag = str(rel.get("tag_name", "")).strip()
            label = f"{tag} (Latest)" if idx == 0 else tag
            self.version_combo.addItem(label, idx)
        self.version_combo.blockSignals(False)

        if not self._releases:
            self.notes_view.setMarkdown("No published releases found.")
            return

        latest_tag = str(self._releases[0].get("tag_name", ""))
        has_update = is_newer_version(latest_tag, self._current_version)
        if has_update:
            self.status_pill.setText(f"UPDATE AVAILABLE ({latest_tag})")
            self.status_pill.setProperty("state", "warn")
        else:
            self.status_pill.setText(f"UP TO DATE (v{self._current_version})")
            self.status_pill.setProperty("state", "ok")
        self.status_pill.style().unpolish(self.status_pill)
        self.status_pill.style().polish(self.status_pill)

        # Select currently installed version if present, otherwise latest
        select_idx = 0
        for idx, rel in enumerate(self._releases):
            if str(rel.get("tag_name", "")).lstrip("vV") == self._current_version:
                select_idx = idx
                break
        self.version_combo.setCurrentIndex(select_idx)
        self._on_version_selected(select_idx)

    def _find_zip_url(self, rel: dict[str, Any]) -> str:
        for asset in rel.get("assets") or []:
            url = str(asset.get("browser_download_url", ""))
            if url.endswith(".zip"):
                return url
        return str(rel.get("zipball_url", ""))

    def _on_version_selected(self, combo_idx: int) -> None:
        if combo_idx < 0 or combo_idx >= len(self._releases):
            return
        rel = self._releases[combo_idx]
        tag = str(rel.get("tag_name", ""))
        title = str(rel.get("name", "") or tag)
        published = str(rel.get("published_at", ""))[:10]
        body = str(rel.get("body", "") or "_No release notes provided for this version._").strip()
        header_md = f"### {title}\n*Tag: `{tag}`" + (f" · Released: {published}*" if published else "*")
        self.notes_view.setMarkdown(f"{header_md}\n\n---\n\n{body}")

        zip_url = self._find_zip_url(rel)
        can_upgrade = is_newer_version(tag, self._current_version) and bool(zip_url)
        self.upgrade_btn.setEnabled(can_upgrade)
        self.upgrade_btn.setText(f"Download && Upgrade to {tag}" if can_upgrade else "Download && Upgrade Now")

    def _start_upgrade(self) -> None:
        idx = self.version_combo.currentIndex()
        if idx < 0 or idx >= len(self._releases):
            return
        rel = self._releases[idx]
        tag = str(rel.get("tag_name", ""))
        zip_url = self._find_zip_url(rel)
        if not zip_url:
            return

        self.upgrade_btn.setEnabled(False)
        self.version_combo.setEnabled(False)
        self.progress_lbl.setText(f"Downloading {tag}...")

        def _worker() -> None:
            try:
                with tempfile.TemporaryDirectory(prefix="hybristick-upd-") as tmp:
                    tmp_path = Path(tmp)
                    zip_file = tmp_path / "release.zip"
                    req = urllib.request.Request(
                        zip_url,
                        headers={"User-Agent": f"HybriStick-Linux/{self._current_version}"},
                    )
                    with urllib.request.urlopen(req, timeout=20.0) as resp:
                        zip_file.write_bytes(resp.read())

                    extract_dir = tmp_path / "extracted"
                    extract_dir.mkdir(parents=True, exist_ok=True)
                    safe_extract_zip(zip_file, extract_dir)

                    installer = None
                    for candidate in extract_dir.rglob("install.sh"):
                        installer = candidate
                        break
                    if installer is None:
                        self._upgrade_done_sig.emit(False, "install.sh not found in release archive.")
                        return

                    res = subprocess.run(
                        ["bash", str(installer), "--no-system"],
                        cwd=str(installer.parent),
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    if res.returncode != 0:
                        self._upgrade_done_sig.emit(
                            False,
                            f"Installer failed (exit {res.returncode}): {(res.stderr or res.stdout)[-240:]}",
                        )
                        return
                self._upgrade_done_sig.emit(True, f"Successfully upgraded to {tag}!")
            except Exception as exc:
                self._upgrade_done_sig.emit(False, f"Upgrade failed: {exc}")

        threading.Thread(target=_worker, name="hybristick-self-updater", daemon=True).start()

    def _on_upgrade_done(self, ok: bool, msg: str) -> None:
        self.version_combo.setEnabled(True)
        self.progress_lbl.setText(msg)
        if ok:
            self.progress_lbl.setStyleSheet("color: #36E080; font-weight: 600;")
            ans = QMessageBox.question(
                self,
                "Upgrade Complete",
                f"{msg}\n\nRestart HybriStick Linux now to use the new version?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans == QMessageBox.StandardButton.Yes and self._on_restart_requested is not None:
                self.accept()
                self._on_restart_requested()
        else:
            self.progress_lbl.setStyleSheet("color: #FF6E83; font-weight: 600;")
            self.upgrade_btn.setEnabled(True)
