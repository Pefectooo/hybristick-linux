"""High-precision macro execution engine for Game Macro Assistant Linux."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Deque, Dict, List, Optional, Set

from .config import ConfigManager
from .keymaps import MODIFIER_TOKENS, display_label, normalize_token
from .sound import SoundCues
from .uinput_out import BaseVirtualInput

BaseInputMonitor = Any

logger = logging.getLogger(__name__)


def precision_sleep_ms(ms: float, stop_event: Optional[threading.Event] = None) -> bool:
    """Sleep for `ms` milliseconds using hybrid sleep + perf_counter spin-wait.

    Returns False if aborted early via `stop_event`, True otherwise.
    """
    if ms <= 0:
        return not (stop_event and stop_event.is_set())

    target = time.perf_counter() + (ms / 1000.0)
    while True:
        if stop_event is not None and stop_event.is_set():
            return False
        remaining = target - time.perf_counter()
        if remaining <= 0:
            return True
        if remaining > 0.002:
            sleep_for = remaining - 0.0015
            if stop_event is not None:
                if stop_event.wait(sleep_for):
                    return False
            else:
                time.sleep(sleep_for)
        # Final <= 2 ms window spins cleanly for sub-millisecond accuracy


def find_hotkey_conflicts(macros: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Return {macro_id: [conflicting_macro_names]} for enabled macros sharing a hotkey."""
    by_hk: Dict[tuple[str, ...], List[Dict[str, Any]]] = {}
    for m in macros:
        if not m.get("enabled", False):
            continue
        hk = tuple(sorted(
            tok for tok in (normalize_token(str(k)) for k in (m.get("hotkey") or []) if k) if tok
        ))
        if not hk:
            continue
        by_hk.setdefault(hk, []).append(m)

    conflicts: Dict[str, List[str]] = {}
    for group in by_hk.values():
        if len(group) < 2:
            continue
        for m in group:
            mid = str(m.get("id", ""))
            others = [str(o.get("name", o.get("id", ""))) for o in group if o is not m]
            if mid and others:
                conflicts[mid] = others
    return conflicts


def clean_recorded_steps(
    steps: List[Dict[str, Any]],
    max_gap_ms: int = 1500,
) -> List[Dict[str, Any]]:
    """Strip leading/trailing idle delays and clamp excessive pauses in recorded macro steps."""
    cleaned: List[Dict[str, Any]] = []
    for s in steps or []:
        if not isinstance(s, dict):
            continue
        st = s.get("type")
        if st == "delay":
            ms = max(0, int(round(float(s.get("ms", 0) or 0))))
            if ms == 0:
                continue
            cleaned.append({"type": "delay", "ms": min(max_gap_ms, ms)})
        else:
            cleaned.append(dict(s))
    while cleaned and cleaned[0].get("type") == "delay":
        cleaned.pop(0)
    while cleaned and cleaned[-1].get("type") == "delay":
        cleaned.pop()
    return cleaned


class _DispatchCache:
    """Immutable precompiled config view for zero-deepcopy hot-path macro dispatch."""

    __slots__ = (
        "settings",
        "listening",
        "stage2_window_s",
        "humanize_pct",
        "stick_deadzone",
        "master_key",
        "record_hk",
        "suppress_stick_during_macro",
        "swallow_macro_buttons",
        "delay_vars",
        "profiles_by_id",
        "profile_mappings",
        "macros_by_id",
        "enabled_by_tok",
        "release_by_tok",
    )

    def __init__(self, snap: Dict[str, Any]) -> None:
        settings = snap.get("settings") or {}
        self.settings = settings
        self.listening = bool(settings.get("listening", True))
        self.stage2_window_s = float(settings.get("stage2_window_ms", 100)) / 1000.0
        self.humanize_pct = float(settings.get("humanize_variance_percent", 0))
        self.stick_deadzone = float(settings.get("stick_deadzone", 0.35))
        self.master_key = normalize_token(str(settings.get("master_toggle_key", "f8")))
        self.suppress_stick_during_macro = bool(settings.get("suppress_stick_during_macro", True))
        self.swallow_macro_buttons = bool(settings.get("swallow_macro_buttons", True))

        raw_rec = settings.get("record_hotkey") or []
        if isinstance(raw_rec, str):
            raw_rec = [tok.strip() for tok in raw_rec.split(",") if tok.strip()]
        self.record_hk: tuple[str, ...] = tuple(
            tok for tok in (normalize_token(str(k)) for k in raw_rec if k) if tok
        )

        self.delay_vars: Dict[str, float] = {
            str(k): float(v) for k, v in (snap.get("delay_vars") or {}).items()
        }

        profiles_by_id: Dict[str, Dict[str, Any]] = {}
        profile_mappings: Dict[str, Dict[str, str]] = {}
        for p in snap.get("profiles") or []:
            pid = str(p.get("id", ""))
            if not pid:
                continue
            profiles_by_id[pid] = p
            raw_map = p.get("mappings") or {}
            profile_mappings[pid] = {
                str(act): normalize_token(str(key_tok))
                for act, key_tok in raw_map.items()
                if key_tok
            }
        self.profiles_by_id = profiles_by_id
        self.profile_mappings = profile_mappings

        macros_by_id: Dict[str, Dict[str, Any]] = {}
        enabled_tmp: Dict[str, List[tuple[Dict[str, Any], tuple[str, ...]]]] = {}
        release_tmp: Dict[str, List[tuple[str, str, bool]]] = {}

        for m in snap.get("macros") or []:
            mid = str(m.get("id", ""))
            if not mid:
                continue
            macros_by_id[mid] = m
            norm_hk = tuple(
                tok for tok in (normalize_token(str(k)) for k in (m.get("hotkey") or []) if k) if tok
            )
            if not norm_hk:
                continue
            mtype = str(m.get("type", "simple"))
            tmode = str(m.get("trigger_mode", "on_press") or "on_press").lower()
            rep1 = bool(m.get("stage1_repeat_while_held", False)) or (tmode == "while_held")
            for tok in set(norm_hk):
                release_tmp.setdefault(tok, []).append((mid, mtype, rep1))
                if m.get("enabled", False):
                    enabled_tmp.setdefault(tok, []).append((m, norm_hk))

        self.macros_by_id = macros_by_id
        self.enabled_by_tok = {k: tuple(v) for k, v in enabled_tmp.items()}
        self.release_by_tok = {k: tuple(v) for k, v in release_tmp.items()}


class MacroEngine:
    """Coordinates hotkeys, key mapping, recording, capture, and macro threads."""

    def __init__(
        self,
        config: ConfigManager,
        virtual_input: BaseVirtualInput,
        sound: Optional[SoundCues] = None,
        on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        get_active_profiles: Optional[Callable[[], List[str]]] = None,
        sleep_fn: Callable[[float, Optional[threading.Event]], bool] = precision_sleep_ms,
    ) -> None:
        self.config = config
        self.output = virtual_input
        self.sound = sound
        self._on_event = on_event
        self._get_active_profiles = get_active_profiles or (lambda: ["global"])
        self._sleep_fn = sleep_fn
        self.input_monitor: Optional[BaseInputMonitor] = None

        self._lock = threading.RLock()
        self._pressed_keys: Set[str] = set()
        self._active_macros: Dict[str, threading.Event] = {}
        self._active_macro_names: Dict[str, str] = {}
        self._active_suppress_macros: Set[str] = set()
        self._last_active_ids: tuple[str, ...] = ()
        self._staged_state: Dict[str, Dict[str, Any]] = {}
        self._activity: Deque[Dict[str, Any]] = deque(maxlen=200)

        # Capture mode state (for hotkey/keybind UI binding)
        self._capture_active = False
        self._capture_target: Optional[str] = None
        self._capture_combo: bool = False
        self._capture_mods: Set[str] = set()

        # Recording mode state
        self._recording = False
        self._recorded_steps: List[Dict[str, Any]] = []
        self._record_last_ts = 0.0
        self._record_macro_id: Optional[str] = None
        self._record_stage: str = "stage1"

        self._on_active_macro_changed: Optional[Callable[[bool], None]] = None
        self._stick_suppressed_state = False
        self._profile_cycle_hk: List[str] = []
        self._on_profile_cycle: Optional[Callable[[], None]] = None
        self._dry_run: bool = False
        self._virtual_held: Set[str] = set()
        self._last_trigger_ts: Dict[str, float] = {}
        self._armed_release_macros: Set[str] = set()

        self._cache = _DispatchCache(self.config.get_fast_snapshot())
        self.config.add_listener(self._rebuild_cache)

    def _rebuild_cache(self) -> None:
        self._cache = _DispatchCache(self.config.get_fast_snapshot())
        if not self._cache.suppress_stick_during_macro:
            self._notify_active_macro_state()

    def set_active_macro_callback(self, callback: Optional[Callable[[bool], None]]) -> None:
        """Register callback invoked whenever macro stick-suppression state toggles."""
        self._on_active_macro_changed = callback

    def set_profile_cycle_hotkey(
        self,
        tokens: List[str],
        callback: Optional[Callable[[], None]] = None,
    ) -> None:
        """Register a global gamepad/keyboard combo to cycle stick tuning profiles."""
        norm = [normalize_token(t) for t in (tokens or []) if normalize_token(t)]
        with self._lock:
            self._profile_cycle_hk = norm
            if callback is not None:
                self._on_profile_cycle = callback

    def _macro_wants_stick_suppress(self, macro: Dict[str, Any]) -> bool:
        ov = str(macro.get("suppress_stick", "inherit") or "inherit").lower()
        if ov == "on":
            return True
        if ov == "off":
            return False
        return self._cache.suppress_stick_during_macro

    def _macro_wants_swallow(self, macro: Dict[str, Any]) -> bool:
        ov = str(macro.get("swallow_button", "inherit") or "inherit").lower()
        if ov == "on":
            return True
        if ov == "off":
            return False
        return self._cache.swallow_macro_buttons

    def _notify_active_macro_state(self) -> None:
        emit_active = False
        active_ids: List[str] = []
        active_names: List[str] = []
        suppress_changed = False
        want_suppress = False
        with self._lock:
            cur_ids = tuple(self._active_macros.keys())
            if cur_ids != self._last_active_ids:
                self._last_active_ids = cur_ids
                emit_active = True
                active_ids = list(cur_ids)
                active_names = [self._active_macro_names.get(mid, mid) for mid in cur_ids]
            want_suppress = bool(self._active_suppress_macros)
            if want_suppress != self._stick_suppressed_state:
                self._stick_suppressed_state = want_suppress
                suppress_changed = True
        if emit_active:
            self._emit("macro_active_changed", {"active_ids": active_ids, "active_names": active_names})
        if suppress_changed:
            cb = self._on_active_macro_changed
            if cb is not None:
                try:
                    cb(want_suppress)
                except Exception:
                    pass

    def has_active_macros(self) -> bool:
        with self._lock:
            return bool(self._active_macros)

    def _matching_enabled_macros(self, tok: str) -> List[Dict[str, Any]]:
        cache = self._cache
        if not cache.listening or self._capture_active or self._recording:
            return []
        candidates = cache.enabled_by_tok.get(tok)
        if not candidates:
            return []
        matched: List[Dict[str, Any]] = []
        for macro, _norm_hk in candidates:
            prof_id = str(macro.get("profile", "global"))
            if self._is_profile_active(prof_id):
                matched.append(macro)
        return matched

    def should_swallow_gamepad_token(self, token: str) -> bool:
        """Return True if InputWorker should swallow this gamepad button from the virtual pad."""
        tok = normalize_token(token)
        if not tok:
            return False
        for macro in self._matching_enabled_macros(tok):
            if self._macro_wants_swallow(macro):
                return True
        return False

    def should_pre_suppress_stick(self, token: str) -> bool:
        """Return True if pressing `token` will start a macro that needs Left Stick neutralized."""
        tok = normalize_token(token)
        if not tok:
            return False
        for macro in self._matching_enabled_macros(tok):
            if self._macro_wants_stick_suppress(macro):
                return True
        return False

    def attach_input_monitor(self, monitor: BaseInputMonitor) -> None:
        self.input_monitor = monitor

    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._on_event is not None:
            try:
                self._on_event(event_type, payload)
            except Exception:
                pass

    def log_activity(self, kind: str, message: str, detail: str = "") -> Dict[str, Any]:
        entry = {
            "id": int(time.time() * 1000000),
            "timestamp": datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "kind": kind,
            "message": message,
            "detail": detail,
        }
        with self._lock:
            self._activity.appendleft(entry)
        self._emit("activity", entry)
        return entry

    def get_activity(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._activity)

    def clear_activity(self) -> None:
        with self._lock:
            self._activity.clear()
        self._emit("activity_cleared", {})

    # ── Status ───────────────────────────────────────────────────────────────

    def set_dry_run(self, enabled: bool) -> None:
        want = bool(enabled)
        with self._lock:
            self._dry_run = want
            self._virtual_held.clear()
        self._emit("virtual_keys_changed", {"keys": [], "dry_run": want})
        self.log_activity("toggle", f"Dry-Run mode {'ON (Log Only)' if want else 'OFF (Live Output)'}")

    def is_dry_run(self) -> bool:
        with self._lock:
            return self._dry_run

    def _emit_virtual_press(self, tok: str, dry_run: bool) -> None:
        if not dry_run:
            self.output.press(tok)
        with self._lock:
            self._virtual_held.add(tok)
            snap = sorted(self._virtual_held)
        self._emit("virtual_keys_changed", {"keys": snap, "dry_run": dry_run})

    def _emit_virtual_release(self, tok: str, dry_run: bool) -> None:
        if not dry_run:
            self.output.release(tok)
        with self._lock:
            self._virtual_held.discard(tok)
            snap = sorted(self._virtual_held)
        self._emit("virtual_keys_changed", {"keys": snap, "dry_run": dry_run})

    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def is_capturing(self) -> bool:
        with self._lock:
            return self._capture_active

    def get_recording_info(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "recording": self._recording,
                "macro_id": self._record_macro_id,
                "stage": self._record_stage,
                "step_count": len(self._recorded_steps),
            }

    # ── Capture Mode ─────────────────────────────────────────────────────────

    def start_capture(self, target: str, allow_combo: bool = True) -> None:
        with self._lock:
            self._capture_active = True
            self._capture_target = target
            self._capture_combo = allow_combo
            self._capture_mods.clear()
        self._emit("capture_started", {"target": target, "allow_combo": allow_combo})

    def cancel_capture(self) -> None:
        with self._lock:
            self._capture_active = False
            self._capture_target = None
            self._capture_mods.clear()
        self._emit("capture_cancelled", {})

    def _handle_capture_key(self, token: str, pressed: bool) -> bool:
        with self._lock:
            if not self._capture_active:
                return False
            target = self._capture_target
            allow_combo = self._capture_combo
            if not pressed:
                self._capture_mods.discard(token)
                return True
            if token == "esc":
                self._capture_active = False
                self._capture_target = None
                self._capture_mods.clear()
                cancelled = True
                result: List[str] = []
            elif allow_combo and token in MODIFIER_TOKENS:
                self._capture_mods.add(token)
                return True
            else:
                ordered_mods = [m for m in ("ctrl", "shift", "alt", "super") if m in self._capture_mods]
                result = ordered_mods + [token] if allow_combo else [token]
                self._capture_active = False
                self._capture_target = None
                self._capture_mods.clear()
                cancelled = False
        if cancelled:
            self._emit("capture_cancelled", {"target": target})
        else:
            self._emit("capture_result", {"target": target, "tokens": result})
        return True

    # ── Recording Mode ───────────────────────────────────────────────────────

    def start_recording(self, macro_id: Optional[str] = None, stage: str = "stage1") -> None:
        with self._lock:
            self._recording = True
            self._recorded_steps = []
            self._record_last_ts = time.perf_counter()
            self._record_macro_id = macro_id
            self._record_stage = stage
        self.log_activity("record", "Recording started", f"Target: {macro_id or 'new macro'}")
        self._emit("record_started", self.get_recording_info())

    def stop_recording(self) -> Dict[str, Any]:
        with self._lock:
            was_recording = self._recording
            steps = list(self._recorded_steps)
            macro_id = self._record_macro_id
            stage = self._record_stage
            self._recording = False
            self._recorded_steps = []
            self._record_macro_id = None

        if not was_recording:
            return {"steps": [], "macro_id": None, "stage": "stage1"}

        steps = clean_recorded_steps(steps)
        self.log_activity("record", "Recording stopped", f"{len(steps)} steps captured")
        result = {"steps": steps, "macro_id": macro_id, "stage": stage}
        self._emit("record_result", result)
        return result

    def _record_event(self, token: str, pressed: bool) -> None:
        if token.startswith("gamepad_"):
            return
        now = time.perf_counter()
        with self._lock:
            if not self._recording:
                return
            if self._recorded_steps:
                delta_ms = int(round((now - self._record_last_ts) * 1000.0))
                if delta_ms >= 1:
                    self._recorded_steps.append({"type": "delay", "ms": delta_ms})
            self._record_last_ts = now
            self._recorded_steps.append({
                "type": "press" if pressed else "release",
                "key": token,
            })
            count = len(self._recorded_steps)
        self._emit("record_step", {"step_count": count})

    # ── Master Toggle ────────────────────────────────────────────────────────

    def set_listening(self, listening: bool, play_sound: bool = True) -> bool:
        settings = self.config.update_settings({"listening": bool(listening)})
        active = bool(settings.get("listening", True))
        if not active:
            self.stop_all_macros()
        if play_sound and self.sound and settings.get("sound_cues", True):
            self.sound.play(active)
        self.log_activity(
            "toggle",
            "Macros resumed" if active else "Macros paused",
            f"Master toggle ({display_label(str(settings.get('master_toggle_key', 'f8')))})",
        )
        self._emit("state_changed", {"listening": active})
        return active

    def toggle_listening(self) -> bool:
        current = bool(self.config.get_settings().get("listening", True))
        return self.set_listening(not current, play_sound=True)

    def stop_all_macros(self) -> None:
        with self._lock:
            for ev in self._active_macros.values():
                ev.set()
            self._active_macros.clear()
            self._active_macro_names.clear()
            self._active_suppress_macros.clear()
            self._staged_state.clear()
            self._virtual_held.clear()
            self._armed_release_macros.clear()
            dry = self._dry_run
        self._notify_active_macro_state()
        self._emit("virtual_keys_changed", {"keys": [], "dry_run": dry})
        if not dry:
            self.output.release_all()

    # ── Key Resolution & Timing ──────────────────────────────────────────────

    def resolve_key(self, action_key: str, profile_id: str) -> str:
        """Resolve an action key via profile mappings -> global mappings -> literal token."""
        cache = self._cache
        pmap = cache.profile_mappings.get(profile_id)
        if pmap:
            mapped = pmap.get(action_key)
            if mapped:
                return mapped
        gmap = cache.profile_mappings.get("global")
        if gmap:
            mapped = gmap.get(action_key)
            if mapped:
                return mapped
        return normalize_token(action_key)

    def resolve_delay_ms(self, step: Dict[str, Any], humanize: bool) -> float:
        stype = step.get("type")
        cache = self._cache
        if stype == "delay":
            base = float(step.get("ms", 0))
        elif stype == "delay_var":
            var_name = str(step.get("var", ""))
            if var_name in cache.delay_vars:
                base = cache.delay_vars[var_name]
            else:
                base = float(step.get("default_ms", 0))
        else:
            return 0.0

        base = max(0.0, base)
        if humanize and base > 0:
            pct = cache.humanize_pct
            if pct > 0:
                factor = 1.0 + random.uniform(-pct / 100.0, pct / 100.0)
                base = max(0.0, base * factor)
        return base

    # ── Step Execution ───────────────────────────────────────────────────────

    def _run_steps(
        self,
        steps: List[Dict[str, Any]],
        profile_id: str,
        humanize: bool,
        stop_event: threading.Event,
        auto_boost: bool = False,
        auto_powerslide: bool = False,
        speed_scale: float = 1.0,
    ) -> bool:
        pressed_by_run: List[str] = []
        completed = True
        dry_run = self.is_dry_run()
        try:
            scale = float(speed_scale)
        except (TypeError, ValueError):
            scale = 1.0
        scale = max(0.50, min(2.00, scale))
        inv_scale = 1.0 / scale

        ps_tok = self.resolve_key("powerslide", profile_id) if auto_powerslide else ""
        ps_pressed = False
        elapsed_ms = 0.0
        ps_start_ms = 0.0
        if ps_tok:
            total_ms = 0.0
            for s in steps:
                if s.get("type") in ("delay", "delay_var"):
                    total_ms += self.resolve_delay_ms(s, False) * inv_scale
            ps_start_ms = total_ms * 0.65

        try:
            if auto_boost and not stop_event.is_set():
                boost_tok = self.resolve_key("boost", profile_id)
                if boost_tok:
                    self._emit_virtual_press(boost_tok, dry_run)
                    pressed_by_run.append(boost_tok)
            for step in steps:
                if stop_event.is_set():
                    completed = False
                    break
                if ps_tok and not ps_pressed and elapsed_ms >= ps_start_ms:
                    self._emit_virtual_press(ps_tok, dry_run)
                    if ps_tok not in pressed_by_run:
                        pressed_by_run.append(ps_tok)
                    ps_pressed = True
                stype = step.get("type")
                if stype == "press":
                    tok = self.resolve_key(str(step.get("key", "")), profile_id)
                    if tok:
                        self._emit_virtual_press(tok, dry_run)
                        if tok not in pressed_by_run:
                            pressed_by_run.append(tok)
                elif stype == "release":
                    tok = self.resolve_key(str(step.get("key", "")), profile_id)
                    if tok:
                        self._emit_virtual_release(tok, dry_run)
                        if tok in pressed_by_run:
                            pressed_by_run.remove(tok)
                elif stype in ("delay", "delay_var"):
                    ms = self.resolve_delay_ms(step, humanize) * inv_scale
                    if not self._sleep_fn(ms, stop_event):
                        completed = False
                        break
                    elapsed_ms += ms
            if completed and ps_tok and not stop_event.is_set():
                if not ps_pressed:
                    self._emit_virtual_press(ps_tok, dry_run)
                    if ps_tok not in pressed_by_run:
                        pressed_by_run.append(ps_tok)
                    ps_pressed = True
                # Brief landing slide tail so wheels stabilize with full supersonic momentum
                self._sleep_fn(120.0 * inv_scale, stop_event)
        finally:
            # Never leave stuck keys if interrupted or aborted
            for tok in pressed_by_run:
                self._emit_virtual_release(tok, dry_run)
        return completed

    def _hotkey_matches(self, hotkey: List[str], trigger_token: str) -> bool:
        if not hotkey:
            return False
        norm_hk = [normalize_token(k) for k in hotkey if k]
        if not norm_hk:
            return False
        if trigger_token not in norm_hk:
            return False
        with self._lock:
            return all(k in self._pressed_keys for k in norm_hk)

    def _is_hotkey_held(self, hotkey: List[str]) -> bool:
        if not hotkey:
            return False
        norm_hk = [normalize_token(k) for k in hotkey if k]
        if not norm_hk:
            return False
        with self._lock:
            return all(k in self._pressed_keys for k in norm_hk)

    def _is_profile_active(self, profile_id: str) -> bool:
        if profile_id == "global":
            return True
        prof = self._cache.profiles_by_id.get(profile_id)
        if not prof or not prof.get("enabled", True):
            return False
        active = self._get_active_profiles()
        return profile_id in active

    # ── Main Input Event Handler ─────────────────────────────────────────────

    def handle_key_event(self, token: str, pressed: bool) -> None:
        tok = normalize_token(token)
        if not tok:
            return

        # 1. Capture mode intercepts everything
        if self._capture_active and self._handle_capture_key(tok, pressed):
            return

        with self._lock:
            if pressed:
                self._pressed_keys.add(tok)
            else:
                self._pressed_keys.discard(tok)
            is_rec = self._recording

        cache = self._cache

        # 2. Record hotkey (always active)
        rec_hk = cache.record_hk
        if pressed and rec_hk and tok in rec_hk:
            with self._lock:
                rec_match = all(k in self._pressed_keys for k in rec_hk)
            if rec_match:
                if is_rec:
                    self.stop_recording()
                else:
                    self.start_recording()
                return

        # 3. Record incoming events while recording
        if is_rec:
            self._record_event(tok, pressed)
            return

        # 4. Master toggle key (always active)
        if pressed and cache.master_key and tok == cache.master_key:
            self.toggle_listening()
            return

        # 4b. In-game Profile Cycle hotkey (always active, supports combos)
        if pressed:
            cycle_cb = None
            with self._lock:
                chk = self._profile_cycle_hk
                if chk and tok in chk and all(k in self._pressed_keys for k in chk):
                    cycle_cb = self._on_profile_cycle
            if cycle_cb is not None:
                try:
                    cycle_cb()
                except Exception:
                    pass
                return

        # 5. Stop repeating macros whose hotkey was released
        if not pressed:
            self._handle_releases(tok)
            return

        # 6. Only run macros while listening
        if not cache.listening:
            return

        # 7. O(1) indexed lookup of enabled macros bound to this token
        candidates = cache.enabled_by_tok.get(tok)
        if not candidates:
            return
        with self._lock:
            pressed_snap = frozenset(self._pressed_keys)
        for macro, norm_hk in candidates:
            if len(norm_hk) > 1 and not all(k in pressed_snap for k in norm_hk):
                continue
            prof_id = str(macro.get("profile", "global"))
            if not self._is_profile_active(prof_id):
                continue
            tmode = str(macro.get("trigger_mode", "on_press") or "on_press").lower()
            if tmode == "on_release":
                with self._lock:
                    self._armed_release_macros.add(str(macro.get("id", "")))
                continue
            self._trigger_macro(macro)

    def _handle_releases(self, tok: str) -> None:
        cache = self._cache
        rel_list = cache.release_by_tok.get(tok)
        to_fire: List[Dict[str, Any]] = []
        with self._lock:
            if rel_list:
                for mid, mtype, rep1 in rel_list:
                    state = self._staged_state.get(mid)
                    if state and state.get("repeating"):
                        ev = self._active_macros.get(mid)
                        if ev:
                            ev.set()
                    if rep1 and mtype == "simple" and mid in self._active_macros:
                        self._active_macros[mid].set()
                    if mid in self._armed_release_macros:
                        self._armed_release_macros.discard(mid)
                        m = cache.macros_by_id.get(mid)
                        if m is not None and m.get("enabled", False) and cache.listening:
                            to_fire.append(m)
        for m in to_fire:
            if self._is_profile_active(str(m.get("profile", "global"))):
                self._trigger_macro(m)

    def _choose_conditional_target(self, macro: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cache = self._cache
        stick_x = self.input_monitor.get_left_stick_x() if self.input_monitor else 0.0
        target_id = macro.get("left") if stick_x < -cache.stick_deadzone else macro.get("right")
        if not target_id:
            return None
        return cache.macros_by_id.get(str(target_id))

    def _trigger_macro(self, macro: Dict[str, Any], force_no_repeat: bool = False) -> Optional[threading.Thread]:
        mtype = macro.get("type", "simple")
        mid = str(macro.get("id"))

        if mtype == "conditional":
            target = self._choose_conditional_target(macro)
            if not target:
                self.log_activity("warn", f"Conditional target missing for {macro.get('name', mid)}")
                return None
            side = "LEFT" if target.get("id") == macro.get("left") else "RIGHT"
            self.log_activity("macro", f"{macro.get('name', mid)} → {side}", target.get("name", ""))
            return self._trigger_macro(target, force_no_repeat=force_no_repeat)

        if mtype == "staged":
            return self._trigger_staged(macro, force_no_repeat=force_no_repeat)

        # Simple macro
        return self._trigger_simple(macro, force_no_repeat=force_no_repeat)

    def _trigger_simple(self, macro: Dict[str, Any], force_no_repeat: bool = False) -> Optional[threading.Thread]:
        mid = str(macro.get("id"))
        name = str(macro.get("name", mid))
        want_sup = self._macro_wants_stick_suppress(macro)
        try:
            cooldown_ms = max(0, int(macro.get("cooldown_ms", 0) or 0))
        except (TypeError, ValueError):
            cooldown_ms = 0
        now = time.monotonic()
        with self._lock:
            existing = self._active_macros.get(mid)
            if existing is not None and not existing.is_set():
                return None
            if cooldown_ms > 0 and not force_no_repeat:
                last_ts = self._last_trigger_ts.get(mid, 0.0)
                if (now - last_ts) * 1000.0 < cooldown_ms:
                    return None
            self._last_trigger_ts[mid] = now
            stop_ev = threading.Event()
            self._active_macros[mid] = stop_ev
            self._active_macro_names[mid] = name
            if want_sup:
                self._active_suppress_macros.add(mid)
        self._notify_active_macro_state()

        tmode = str(macro.get("trigger_mode", "on_press") or "on_press").lower()
        repeat = (bool(macro.get("stage1_repeat_while_held", False)) or tmode == "while_held") and not force_no_repeat
        hotkey = list(macro.get("hotkey") or [])
        steps = list(macro.get("stage1") or [])
        profile_id = str(macro.get("profile", "global"))
        humanize = bool(macro.get("humanize", False))
        auto_boost = bool(macro.get("auto_boost", False))
        auto_powerslide = bool(macro.get("auto_powerslide", False))
        speed_scale = float(macro.get("speed_scale", 1.0) or 1.0)

        def _worker() -> None:
            self.log_activity("macro", f"Ran {name}", "repeat" if repeat else "simple")
            try:
                while not stop_ev.is_set():
                    ok = self._run_steps(
                        steps,
                        profile_id,
                        humanize,
                        stop_ev,
                        auto_boost=auto_boost,
                        auto_powerslide=auto_powerslide,
                        speed_scale=speed_scale,
                    )
                    if not ok or not repeat:
                        break
                    if not self._is_hotkey_held(hotkey):
                        break
            finally:
                with self._lock:
                    if self._active_macros.get(mid) is stop_ev:
                        self._active_macros.pop(mid, None)
                        self._active_macro_names.pop(mid, None)
                        self._active_suppress_macros.discard(mid)
                self._notify_active_macro_state()

        t = threading.Thread(target=_worker, name=f"macro-{mid}", daemon=True)
        t.start()
        return t

    def _trigger_staged(self, macro: Dict[str, Any], force_no_repeat: bool = False) -> Optional[threading.Thread]:
        mid = str(macro.get("id"))
        now = time.monotonic()
        window_s = self._cache.stage2_window_s
        hotkey = list(macro.get("hotkey") or [])
        profile_id = str(macro.get("profile", "global"))
        humanize = bool(macro.get("humanize", False))
        name = str(macro.get("name", mid))

        run_stage = 1
        try:
            cooldown_ms = max(0, int(macro.get("cooldown_ms", 0) or 0))
        except (TypeError, ValueError):
            cooldown_ms = 0
        with self._lock:
            st = self._staged_state.get(mid)
            if st and (st.get("running_stage") == 1 or now <= float(st.get("window_until", 0.0))):
                if st.get("running_stage") == 1:
                    st["queue_stage2"] = True
                    return None
                run_stage = 2
                self._staged_state.pop(mid, None)
            elif st and st.get("running_stage") == 2:
                return None
            elif cooldown_ms > 0 and not force_no_repeat:
                last_ts = self._last_trigger_ts.get(mid, 0.0)
                if (now - last_ts) * 1000.0 < cooldown_ms:
                    return None
            if run_stage == 1:
                self._last_trigger_ts[mid] = now

            stop_ev = threading.Event()
            self._active_macros[mid] = stop_ev
            self._active_macro_names[mid] = name
            if self._macro_wants_stick_suppress(macro):
                self._active_suppress_macros.add(mid)
            repeat = bool(
                macro.get("stage2_repeat_while_held" if run_stage == 2 else "stage1_repeat_while_held", False)
            ) and not force_no_repeat
            self._staged_state[mid] = {
                "running_stage": run_stage,
                "window_until": 0.0,
                "queue_stage2": False,
                "repeating": repeat,
            }
        self._notify_active_macro_state()

        stage1_steps = list(macro.get("stage1") or [])
        stage2_steps = list(macro.get("stage2") or [])
        stage2_repeat = bool(macro.get("stage2_repeat_while_held", False)) and not force_no_repeat
        auto_boost = bool(macro.get("auto_boost", False))
        auto_powerslide = bool(macro.get("auto_powerslide", False))
        speed_scale = float(macro.get("speed_scale", 1.0) or 1.0)

        def _worker() -> None:
            current_stage = run_stage
            try:
                while current_stage in (1, 2) and not stop_ev.is_set():
                    steps = stage1_steps if current_stage == 1 else stage2_steps
                    rep = (
                        bool(macro.get("stage1_repeat_while_held", False))
                        if current_stage == 1
                        else stage2_repeat
                    ) and not force_no_repeat
                    with self._lock:
                        if mid in self._staged_state:
                            self._staged_state[mid]["running_stage"] = current_stage
                            self._staged_state[mid]["repeating"] = rep
                    self.log_activity("macro", f"Ran {name} (Stage {current_stage})", "repeat" if rep else "staged")

                    while not stop_ev.is_set():
                        ok = self._run_steps(
                            steps,
                            profile_id,
                            humanize,
                            stop_ev,
                            auto_boost=auto_boost,
                            auto_powerslide=auto_powerslide,
                            speed_scale=speed_scale,
                        )
                        if not ok or not rep:
                            break
                        if not self._is_hotkey_held(hotkey):
                            break

                    if current_stage == 1 and not stop_ev.is_set():
                        queued = False
                        with self._lock:
                            st_now = self._staged_state.get(mid)
                            if st_now and st_now.get("queue_stage2"):
                                queued = True
                                st_now["queue_stage2"] = False
                            else:
                                self._staged_state[mid] = {
                                    "running_stage": 0,
                                    "window_until": time.monotonic() + window_s,
                                    "queue_stage2": False,
                                    "repeating": False,
                                }
                        if queued:
                            current_stage = 2
                            continue
                    else:
                        with self._lock:
                            self._staged_state.pop(mid, None)
                    break
            finally:
                with self._lock:
                    if self._active_macros.get(mid) is stop_ev:
                        self._active_macros.pop(mid, None)
                        self._active_macro_names.pop(mid, None)
                        self._active_suppress_macros.discard(mid)
                self._notify_active_macro_state()

        t = threading.Thread(target=_worker, name=f"macro-{mid}-s{run_stage}", daemon=True)
        t.start()
        return t

    def trigger_macro_test(self, macro_id: str) -> bool:
        """Manually trigger a macro once (used by UI test button & unit tests)."""
        macro = self.config.get_macro(macro_id)
        if not macro:
            return False
        self._trigger_macro(macro, force_no_repeat=True)
        return True
