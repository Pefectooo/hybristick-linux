# HybriStick Linux

A native Linux desktop application combining **low-latency analog thumbstick tuning** (deadzone shaping, hybrid circle-to-square outer boundaries, custom response curves, cardinal snapping, stall suppression, and selective smoothing) with an **integrated keyboard/mouse macro engine** — all sharing a single `EVIOCGRAB` connection to your physical controller.

Built primarily for **Rocket League** via Steam/Proton/Heroic, and compatible with any Linux or Proton game that supports XInput controllers.

> [!IMPORTANT]
> **Disclaimer:** Intended for Freeplay, private matches, training, and accessibility experimentation. Users are responsible for complying with individual game Terms of Service.

![HybriStick Linux](assets/screenshots/tab_deadzone.png)

---

## Key Highlights

- **All-in-One Input Pipeline:** One app exclusively grabs your physical gamepad (`EVIOCGRAB`), emits a clean virtual **Xbox One S** controller (`0x045e:0x02ea`, `v0x0301`) via `/dev/uinput`, and simultaneously dispatches button and D-pad transitions to the built-in KBM macro engine over a separate virtual KBM `/dev/uinput` device.
- **Zero UI-Induced Latency:** Kernel `/dev/input/event*` epoll polling (`selectors.DefaultSelector`), precomputed stick math (`~1.1 µs` avg), and `uinput` writes run in a dedicated high-priority background thread decoupled from the PyQt6 UI via lock-free atomic snapshot swaps.
- **Instant Macro Dispatch:** Precompiled, atomically swapped `_DispatchCache` (`~0.24 µs/event`, zero `deepcopy` on the hot path) with O(1) token-to-macro lookup and post-`SYN` dispatch so macro processing never delays virtual controller packets.
- **Smooth, Low-CPU UI:** Cached `QPainterPath` visualizer geometry, animated `ToggleSwitch` controls, change-gated status/telemetry updates, and automatic timer pausing when minimized to the system tray (0% idle UI CPU while gaming).
- **Crash-Safe Ungrab:** Automatically releases `EVIOCGRAB` and any held virtual keys on pause, toggle-off, controller disconnect, window quit, `SIGINT`, `SIGTERM`, and uncaught exceptions.
- **Single-Player Proton/Heroic Fix:** Uses a distinct virtual Xbox One S identity and includes a one-click **`Copy Proton Launch Env`** button to hide the physical controller from `winebus`/SDL so you never get the "Player 1 dead / Player 2 split-screen" bug.
- **Built-in Rocket League Macro Suite:** 24 preconfigured macros (simple, 2-stage, repeating, and stick-direction conditional) with editable millisecond delay variables, key mappings, live hotkey binding, and an activity log.

---

## Complete Feature & Function Reference

### 1. Header Bar, 1:1 Console HUD Overlay & System Tray
![1:1 Console HUD Replicas & Radial Profile Wheel](assets/screenshots/hud_showcase.png)

- **Controller Selector, Hotplug, Battery Pill, 1:1 Console HUD, Mini Mode, Surface Themes & CLI (`hybristick-ctl`):** Scans `/dev/input/event*` continuously — **even while minimized to the system tray** — matching controllers by `VID:PID` & name for seamless auto-reconnect across USB/Bluetooth replugs. Header includes a **`v3.3.2`** version badge, wireless **`BAT xx%` / `CHG xx%`** pill, **`HUD`** toggle (`Ctrl+Shift+H`), floating **Status Pill HUD**, **Obsidian / True OLED Black / Nordic Slate** surface themes, **`Mini`** mode (`Ctrl+M`), **`?`** shortcuts, **Health Doctor → View Logs**, and **`Ctrl+K`** Command Palette.
- **1:1 Console HUD Replicas & OBS Mirror:** Studio-grade 1:1 vector overlays for **Xbox One/Series**, **PS5 DualSense**, **PS4 DualShock 4**, **Xbox 360**, and **Nintendo Switch Pro** × 8 built-in styles + **Custom Skin Builder** (accessible from both the HUD right-click menu and System Tray), **Per-Button Custom Glow Colors** (`Button Colors...`), **Auto-Hide on Idle (`0–60 s`)**, **Game-Focus Only HUD**, **Center Logo** upload, **Press Ripples**, **Stick Trails**, **IPS Counter**, **Opacity (`35%–100%`)**, Wayland LayerShell always-on-top, multi-monitor targeting, and a matching **OBS Browser Source** at `http://127.0.0.1:47890/`.
- **In-Game Radial Profile-Switch Wheel & `hybristick-ctl` CLI:** Hold a configurable controller chord (`View + LB`, `View + RB`, `L3 + R3`, or `View + Menu`), tilt Left Stick to pick any saved profile on the translucent always-on-top radial wheel, and release to switch instantly without alt-tabbing. Remote-control HybriStick from scripts or Stream Deck with `hybristick-ctl` (`status --json`, `profile <name>`, `hud toggle|show|hide|lock|unlock|layout|style`, `macro on|off|toggle`, `active on|off|toggle`, `gamepad-macro <id>`) plus optional **`notify-send` Desktop Alerts**.
- **Pro Physics, Training Lab & Ecosystem:** Dual-Layer **Mode Shift**, **Angular Rotation Offset (`-15°..+15°`)**, **Separate X/Y Response Curves** (with dual Cyan/Crimson curve visualizer), **Anti-Snapback Filter (Spring-Rebound Guard)**, **Per-Direction Reach & Asymmetric Sensitivity**, **Live Drift Guard**, **Guided 5s Calibration Wizard**, **Button Chords**, **Virtual Pad Identity Switcher** (Xbox One / Xbox 360 / DualShock 4), **Native Virtual Gamepad Macros**, **Zoomable Drag-to-Resize Macro Timeline**, **Flip-Cancel Coach**, **Live Speedflip Analyzer**, **Wavedash Cadence Trainer**, **Stick Replay Recorder (`.hybrirec`)**, **Wear Report Card**, **Session Telemetry History & USB Polling Inspector**, **Pro Preset Library**, **Visual Profile Diff**, **GitHub Gist Sync**, **Steam/Heroic/Lutris Launch Helper**, **Multi-Controller (Pad 2)**, and **PS4/PS5 LED Lightbar Sync**.
- **In-App Toast Notifications:** Non-blocking toast banner for profile switches, saves, imports/exports, calibration results, autostart changes, and update checks.
- **Profile Quick-Switcher:** Instantly swap between saved JSON profiles from the header bar or system tray menu.
- **Master `ACTIVE / GRABBED` Toggle:** Enables/pauses virtual processing and immediately grabs or ungrabs the physical controller.
- **System Tray (`QSystemTrayIcon`):** Minimize to tray while gaming (pauses UI/hotplug timers automatically), toggle Active/Grabbed, switch profiles, or quit cleanly.

### 2. Live 2D Stick Visualizer & Telemetry
- **Antialiased `QPainter` Canvas:** Renders the radar grid, 45° diagonal guides, central inner deadzone polygon (+ axial snap strips when enabled), outer hybrid boundary curve, shaded diagonal boost zone, rim-level cardinal snap wedges (computed from exact post-deadzone magnitude), live `MACRO: <Name>` / `MACRO LOCK` / `STALL LOCK` indicator pills, optional **`Ghost` / Peak Physical Reach** overlay (with `Reset Peak`), raw physical stick position (cyan dot), and processed output (glowing crimson dot with fading motion trail).
- **Live Trigger & Button Monitor Strip:** Compact dual-layer `LT`/`RT` bars (raw vs output + hair-trigger threshold tick) and live glowing button pills (`A`, `B`, `X`, `Y`, `LB`, `RB`, `L3`, `R3`, `DPAD`) directly beneath the visualizer.
- **Stick Circularity, Angle & Sparkline Diagnostics (`Diag`):** 72-sector 360° perimeter circularity test (Gamepad-Tester style average error %), live **Stick Angle (`°`) & 45° Diagonal Error (`Δ45°`)**, resting drift, Min/Avg/Max polling rate, and a **5-second rolling Polling Hz & Latency (`µs`) Sparkline Graph**.
- **Interactive Preview:** Drag inside the visualizer with the left mouse button to preview curves and boundaries without a controller attached. Right-click to pin/clear a test point.
- **Left / Right Stick Selector:** Tune the Left Stick independently, and optionally enable processing for the Right Stick (when disabled, the Right Stick passes straight through unmodified).
- **Live Telemetry Strip:** Real-time tabular monospace readouts for `RAW X/Y`, `OUT X/Y`, `MAGNITUDE`, `POLLING (Hz)`, and `LATENCY (µs)`.
- **Smooth Controls:** Click anywhere on a slider track to jump, double-click any slider row to reset to its default value, and scroll freely without accidentally nudging unfocused sliders or spinboxes.

### 3. Tab: `Deadzone & Shape`
![Deadzone & Shape Tab](assets/screenshots/tab_deadzone.png)

- **Inner Deadzone & Anti-Deadzone Shaping:**
  - Base shapes: `Circle` (radial), `Cross (Axial)`, or `Hybrid` (continuous `0.00–1.00` radial-to-axial blend).
  - `Inner Deadzone Radius` (`0.00–0.30`): Smoothly rescaled so output starts at `0.0` right at the deadzone edge with zero jump.
  - `Anti-Deadzone (In-Game Compensation)` (`0.00–0.25`): Smoothly compensates Rocket League's minimum in-game deadzone.
- **Stick Drift & Reach Calibration:**
  - `Calibrate Center` captures resting stick drift offset as true `(0, 0)`.
  - `Calibrate Reach (From Peak)` normalizes worn sticks that only reach `0.90–0.96` raw up to full `1.00`, plus `Reset Cal`.
- **Outer Boundary Shaping (Circle → Square):**
  - Base shapes: `Circle`, `Square`, or `Hybrid`.
  - `Square Blend` (`0.00–1.00`): Controls diagonal boost strength (`1.00` reaches `(±1.0, ±1.0)` at 45°).
  - `Square Edge Width` (`0.05–1.00`): Controls the radial width of the diagonal boost zone near the outer rim.
- **Virtual Controller & `EVIOCGRAB`:**
  - `Exclusive Grab (Hide Physical Gamepad)` toggle switch.
  - Live `UINPUT: READY / STANDBY / ERROR` pill.
  - **`Proton / Heroic Single-Player Fix`:** Displays your selected controller's `VID/PID` (`0xXXXX/0xXXXX`) and a one-click **`Copy Proton Launch Env`** button that copies:
    ```text
    SDL_GAMECONTROLLER_IGNORE_DEVICES=0x<vid>/0x<pid> SDL_JOYSTICK_HIDAPI=0
    ```
    Paste that into your Steam Launch Options or Heroic Game Wrapper/Environment variables to guarantee single-player recognition.

### 4. Tab: `Response Curve`
![Response Curve Tab](assets/screenshots/tab_curve.png)

- **Interactive Curve Editor:** Maps post-deadzone input magnitude `[0.0, 1.0]` to output magnitude `[0.0, 1.0]` with a 1:1 dashed reference line, labeled axes, and a live operating-point dot riding directly along the active curve.
- **Two Modes:**
  - `Power`: Smooth exponent curve (`0.25–3.00`, `< 1.0` snappy, `1.0` linear, `> 1.0` precise center).
  - `Custom Bezier`: Drag any control node directly on the graph to sculpt a monotone cubic Hermite (Fritsch-Carlson) curve with zero overshoot (double-click a node to snap it back to 1:1 linear).
- **Quick Presets & A/B Compare:** `Linear 1.00`, `Precision 1.25`, `Dynamic S`, `Snappy 0.80`, `Reset Linear`, plus **A/B Quick-Compare** (one-click swap between your live tune Slot A and any comparison profile Slot B with a dashed cyan ghost comparison curve).

### 5. Tab: `Smoothing & Axes`
![Smoothing & Axes Tab](assets/screenshots/tab_smoothing.png)

- **Axis Scaling & Orientation:**
  - Separate `X-Axis Outer Scale` and `Y-Axis Outer Scale` multipliers (`0.50×–1.50×`), **`Invert X` / `Invert Y`** per stick, **`Swap L ↔ R (Southpaw)`** per profile, **`Copy L → R`**, and **`Reset 1.00×`**.
- **Diagonal Stability:**
  - `45° Diagonal Lock Assist` (`0.00–1.00`): Subtle rim-weighted stabilization toward 45° while preserving exact cardinal axes and monotonic angle mapping.
- **Cardinal Axis Snap (Stall & Flip Cancel):**
  - Master toggle (`OFF` by default so existing profiles remain 100% raw).
  - `Activation Threshold` (`0.50–0.95`, default `0.85`): Only engages past this threshold with a smooth `0.05` Hermite ramp-in, keeping center dribbling untouched.
  - `Horizontal Snap Angle (Stall Assist)` (`0.0°–15.0°`, step `0.5°`, default `5.0°`): Snaps `Y → 0.00` within ±angle of Left/Right using zero-trig slope math and smooth angular feathering.
  - `Vertical Snap Angle (Flip Cancel Assist)` (`0.0°–15.0°`, step `0.5°`, default `3.0°`): Snaps `X → 0.00` within ±angle of Up/Down.
  - Displays thin low-opacity cyan rim wedges on the 2D visualizer (highlighting the active wedge when entered).
- **Stall Bind Y-Axis Suppressor (Auto-Level):**
  - Master toggle (`OFF` by default).
  - `Bind Button`: Click to capture the next physical gamepad button press (`BTN_THUMBL`, `BTN_TR`, etc.), plus `Clear`.
  - Suppression Mode:
    - `Y-Axis Only (Heli Mode)`: Forces Left Stick `OUT Y = 0.00` while preserving `OUT X` yaw.
    - `Both X & Y (Pure KBM Stall)`: Forces both `OUT X = 0.00` and `OUT Y = 0.00`.
  - `Duration` (`20–150 ms`, default `50 ms`): Minimum pulse window triggered immediately on button press via `time.perf_counter()`.
  - `Active While Held`: Keeps suppressing as long as the button is held (with the `Duration` minimum floor).
  - `Swallow Button from Virtual Pad`: Optionally prevents the bound button from triggering an in-game action on the virtual controller.
- **Selective Signal Smoothing & Anti-Snapback Filter:**
  - `Center Smoothing` and `Outer Edge Smoothing` (`0.00–1.00`, default `0.00`). When both are `0.00`, smoothing is completely bypassed (`ZERO-LAG RAW`).
  - **Anti-Snapback Filter (Spring-Rebound Guard):** Configurable blanking window (`10–60 ms`, default `28 ms`) and max rebound threshold (`0.15–0.65`, default `0.38`) that suppresses brief opposite-direction mechanical spring rebound spikes after releasing a full stick tilt while passing intentional full opposite flicks through with zero latency.
- **Trigger Tuning (`LT` / `RT`):**
  - Independent `LT` / `RT` inner deadzone, outer deadzone, curve exponent, and **Hair-Trigger Mode** (instant 100% actuation past configurable threshold) with a live painted **`TriggerBarWidget`** (raw vs output bars, deadzone bands, and amber hair-trigger threshold marker).
- **Virtual Pad Button Remapper:**
  - Remap any physical Xbox button to any target virtual Xbox button before `uinput` output (persisted per profile).

### 6. Tab: `Macros` (Integrated KBM Macro Suite)
![Macros Tab](assets/screenshots/tab_macros.png)

Shares the single `EVIOCGRAB` controller connection (bridging `EV_KEY` buttons, Xbox `ABS_HAT0X` / `ABS_HAT0Y` D-pad hats, **and analog `LT`/`RT` trigger thresholds**) **and** runs a lightweight global `evdev` keyboard/mouse listener (`macros/kbm_listener.py`) so both gamepad and keyboard hotkeys work globally in-game on Wayland and X11.

#### Requirements to Run Macros
- **Linux `uinput` & `input` group permissions:** Run `./install.sh` once (which loads `uinput`, installs `/etc/udev/rules.d/99-hybristick-uinput.rules`, and adds your user to the `input` group), then **log out and back in** so the `KBM UINPUT` badge turns green (otherwise macros run in safe `MOCK KBM` preview mode).
- **Matching Rocket League KBM Bindings:** Ensure your in-game Rocket League keyboard controls match the `Macros → Key Mappings` tab (defaults: `Jump = ,`, `Boost = .`, `Forward = W`, `Backward = S`, `Steer Left/Right = A/D`, `Air Roll Left/Right = Q/E`, `Powerslide = Shift`), or edit `Key Mappings` in HybriStick to match your existing bindings.
- **Controller Speedflip Parity (Recommended):** Click **`Speedflip Check`** in the Macros header to verify & one-click auto-fix: `Exclusive Grab` ON, `RT` Hair-Trigger ON (`≤ 0.08`), `Neutralize Left Stick During Macros` ON, `Swallow Macro Hotkey Buttons` ON, and `Auto-Boost` + `Auto-Drift` ON.
- **Optional Window Detection (`RL Focus Only` / Auto-Switch):** Works out of the box with `hyprctl` (Hyprland), `swaymsg` (Sway), `kdotool` (KDE Plasma), or `xdotool` (X11), with `/proc` fallback. Leave `RL Focus Only` OFF if you don't need window gating.

- **Header Controls:** Master `Enable Macros` toggle, `RL Focus Only` toggle (default OFF for reliable Wayland/Proton/Heroic operation; enable to restrict macros to active Rocket League window detection), one-click **`Speedflip Check` / Health Doctor** wizard (verifies system `/dev/uinput`, `input` group, gamepad grab, compositor tools, and auto-fixes all 5 controller Speedflip parity checks), live **`Record`** button, **`+ New`** macro button, **`Stop All`** emergency stop, and live `KBM UINPUT` / `MOCK KBM` + `ACTIVE` / `PAUSED` pills.
- **Sub-tab: `Library` (24 Built-in Macros + Full CRUD):**
  - Filter bar (`All`, **`★` Pinned**, `Simple`, `2-Stage`, `Cond.`, `On`), instant search box, **`Import`** single-macro importer, and **`Bulk ▾`** actions (`Disable All`, `Enable Bound Only`). Library preserves scroll position when toggling or editing macros.
  - Per-card **`★` Pin** favorite button (pins top macros to the top of the Library) and **`Share`** button (exports that macro + its referenced delay variables as a portable `.json` file).
  - Supports all 3 macro types and 3 trigger modes (**`On Press`**, **`On Release`**, **`While Held`**):
    - **Simple (`simple`):** Single-stage sequences with optional `Repeat S1` while held.
    - **Dual-Stage / 2-Stage (`staged`):** First press runs **Stage 1**; pressing again while Stage 1 is running (queued) or within `Stage 2 Window (ms)` runs **Stage 2**. Supports independent `Repeat S1` and `Repeat S2` while held.
    - **Conditional (`conditional`):** Reads Left Stick X against `Conditional Stick Deadzone` — routes left tilt to the Left macro and neutral/right tilt to the Right macro (e.g. `Speed Flip (Both)`, `Stall (Both)`).
  - Preloaded with all 24 Rocket League macros: `Half Flip`, `Musty (2-Stage)`, `Stall (Left side)`, `Stall (Right side)`, `Stall (Both)`, `Speed Flip Right`, `Speed Flip Left`, `Speed Flip (Both)`, `Wall Dash Right`, `Wall Dash Right (Tight)`, `Wall Dash Left`, `Wall Dash Left (Tight)`, `Wave Dash`, `Kuxir Pinch Setup`, `Breezi Flick (2-Stage)`, `Mawkzy Flick (2-Stage)`, `SF Zap R (2-Stage)`, `SF Zap L (2-Stage)`, `Horse Dash (2-Stage)`, `OLD - Wall Dash Right`, `OLD - Wall Dash Left`, `Pop Resets`, `Pop Resets Right`, and `Pop Resets Left`.
  - Clean 2-row cards with green enabled / crimson running left accent bars, step counts & scaled total duration (`ms`), color-coded type/repeat/humanize/boost/drift/speed pills (`2-STAGE`, `COND`, `SIMPLE`, `REP S1`, `REP S2`, `HUM`, `BOOST`, `DRIFT`, `1.10×`), amber **`CONFLICT`** badges when two enabled macros share a hotkey, animated enable toggle, one-click hotkey bind/clear (supports **gamepad buttons, keyboard keys, `Esc` to cancel, and multi-key combos**), **`Edit`**, **`Dup`**, **`Test`**, and **`Del`**.
  - **Built-in Macro Editor Dialog:** Switch between Simple / Dual-Stage (2-Stage) / Conditional, pick profile, configure comma-separated combo hotkeys, toggle `Enabled`, `Humanize`, `Repeat S1`, `Repeat S2`, **`Auto-Boost`**, and **`Auto-Drift`**, tune **Speed Scale (`0.75×–1.25×`)** and **Cooldown / Debounce (`0–2000 ms`)**, bake delay adjustments (`-5ms` / `+5ms` / `×0.90` / `×1.10`) with **inline unclosed-key validation warnings**, edit/reorder **Stage 1** and **Stage 2** steps, and inspect the live scaled **Visual Gantt Timeline** preview.
- **Sub-tab: `Timings`:**
  - Engine settings: `Stage 2 Window (2-Stage)` (`20–2000 ms`), `Humanize Variance` (`0–50%`), `Conditional Stick Deadzone` (`0.05–0.90`), `Master Toggle Key` (default `f8`), `Record Hotkey` (comma-separated combo list, e.g. `ctrl, shift, r`), `Sound Cues (Toggle Beep)`, `Neutralize Left Stick During Macros` (default ON — zeros virtual Left Stick `(0, 0)` before/during KBM macro execution so controller-triggered Speedflip/Stall macros execute identically to keyboard), and `Swallow Macro Hotkey Buttons` (default ON — hides macro-bound gamepad buttons from the virtual pad so they don't double-fire in-game).
  - All 12 editable millisecond delay variables (`breezi_jump_delay_ms`, `mawkzy_jump_delay_ms`, `zap_jump_delay_ms`, `horse_dash_car_angle`, `horse_dash_dashing_speed`, `horse_dash_time_betwwen_stages`, `repeat_delay_ms`, `wd_jump_hold_ms`, `wd_gap_ms`, `wd_dodge_hold_ms`, `wd_dir_hold_after_ms`, `wd_recover_ms`), plus **`+ Add Var`** and per-variable delete.
  - **`Import macros.json`**, **`Export macros.json`**, and **`Reset Defaults`**.
- **Sub-tab: `Key Mappings`:**
  - Profile selector with **`+ Add`** profile, **`Del`** custom profile, and **`+ Key Bind`** actions (plus per-binding delete).
  - Editable Rocket League KBM bindings (`jump`, `boost`, `move_forward`, `backward`, `air_steer_left`, `air_steer_right`, `air_roll_left`, `air_roll_right`, `powerslide`) defaulting to `comma`, `period`, `w`, `s`, `a`, `d`, `q`, `e`, and `shift`.
- **Sub-tab: `Activity`:** Live log of macro executions, per-session run counter & top macro stats, **`Dry-Run (Log Only)`** sandbox toggle, live **Virtual Keys** indicator pill, **`Export (.txt)`**, and `Clear`.

### 7. Tab: `Profiles`
![Profiles Tab](assets/screenshots/tab_profiles.png)

- JSON profiles stored in `~/.config/hybristick-linux/profiles/` (plus `settings.json` and `macros.json`).
- Full CRUD: `Load`, `Save` (`Ctrl+S`, shows `● Save` when there are unsaved changes with confirmation feedback), **`Revert`** (one-click discard of unsaved edits), **`Undo` / `Redo` (`Ctrl+Z` / `Ctrl+Y`)**, `Save As...`, **`Clone`**, `Rename`, `Set Default`, `Delete`, `Import/Export Profile...`, **`Copy/Import Share Code` (`HYBRI1:...`)**, **`Diff Profiles...`**, **`Pro Presets...`**, **`Push/Import Gist`**, **`Launch Helper...`**, plus full 1-click **`Backup All (.zip)` / `Restore (.zip)`** (packages all profiles, `settings.json`, `macros.json`, `session_history.json`, and `manifest.json`, creates an automatic pre-restore safety snapshot, and live-reloads everything immediately).
- Includes 3 starter profiles seeded automatically on first launch:
  1. `Raw Default`
  2. `Comp Hybrid (Circle + Square)` (default)
  3. `Freestyle Aggressive`
- Collapsible Application Settings Sections (**`APPEARANCE & STARTUP`**, **`GAMEPAD HUD & STREAMING`**, **`HARDWARE, PROFILES & CONTROLS`**): Accent & Surface Themes (Obsidian / True OLED Black / Nordic Slate), Minimize to Tray, HUD layout/style/scale/opacity/trails/IPS/ripples/logo/per-button glow colors/idle auto-hide/game-focus gating, OBS Browser Source server, Desktop Alerts, Radial Profile Wheel chord, Auto-Switch by Focused Game, Remember Profile Per Controller, Virtual Pad Identity, PS LED Sync, Pad 2, Haptic Profile-Switch Pulse, Autostart & Start Minimized, In-Game Profile Cycle Hotkey, and **`Updates & Changelog`**.

---

## Installation

### One-Command Install (Recommended)

```bash
git clone https://github.com/Pefectooo/hybristick-linux.git
cd hybristick-linux
chmod +x run.sh install.sh uninstall.sh
./install.sh
```

What `install.sh` does:
1. Gracefully stops any running instance (cleanly ungrabbing your controller) and automatically removes older installed versions and stale `~/Desktop/hybristick-linux` copies **while preserving your profiles and macro configs** in `~/.config/hybristick-linux/`.
2. Detects `pacman`, `apt-get`, or `dnf` and installs Python 3, PyQt6, `python-evdev`, and SVG/desktop utilities (or pass `--venv` to install into an isolated venv at `~/.local/share/hybristick-linux/venv`).
3. Loads `uinput`, persists `/etc/modules-load.d/uinput.conf`, installs `/etc/udev/rules.d/99-hybristick-uinput.rules`, and adds your user to the `input` group.
4. Copies the app (including `macros/` and `run.sh`) to `~/.local/share/hybristick-linux/` and creates `~/.local/bin/hybristick-linux`.
5. Installs the SVG icon and `.desktop` launcher under `~/.local/share/applications/hybristick-linux.desktop`.

> **Note:** If you were newly added to the `input` group, **log out and back in (or reboot)** once so `/dev/uinput` and `/dev/input/event*` permissions take effect.

### Installer Options
- `./install.sh --venv` — Install Python dependencies into an isolated virtual environment.
- `./install.sh --no-system` — Copy user files, launcher, icon, and `.desktop` entry without modifying system packages, `uinput`, or groups.

### Run Without Installing
```bash
./run.sh
```
`./run.sh` runs directly from the folder it lives in first (falling back to `~/.local/share/hybristick-linux`), while the installed launcher (`hybristick-linux`) always prioritizes `~/.local/share/hybristick-linux` so upgrades take effect immediately.

### Uninstall
```bash
./uninstall.sh          # Removes app files, launcher, icon, and desktop shortcut (keeps profiles)
./uninstall.sh --purge  # Also removes udev/modprobe rules and ~/.config/hybristick-linux/
```

---

## Architecture

| File | Purpose |
| :--- | :--- |
| `main.py` | Entry point wiring `QApplication`, `InputWorker`, `MacroEngine`, `SoundCues`, `ActiveProfileDetector`, signals, `atexit`, and crash-safe cleanup |
| `math_engine.py` | Pure-stdlib 6-stage stick math pipeline with precomputed coefficients, Fritsch-Carlson Hermite spline, LUT cache, `Cardinal Axis Snap`, `StallSuppressorConfig`, `compute_post_deadzone_magnitude()`, and boundary geometry helpers |
| `input_worker.py` | High-priority epoll `evdev` → virtual Xbox One S `uinput` worker thread with `EVIOCGRAB`, precomputed axis reciprocals, Stall Y/XY suppression, exact timeout scheduling, and deferred post-`SYN` macro button/D-pad bridging |
| `profiles.py` | Atomic JSON profile manager (`~/.config/hybristick-linux/profiles/`) with starter presets and settings persistence |
| `widgets.py` | Custom antialiased PyQt6 widgets (`StickVisualizerWidget` with cached paths, `ResponseCurveWidget`, animated `ToggleSwitch`, `SegmentedControl`, `ValueSliderRow`, `TelemetryBadge`) |
| `gui.py` | Balanced 2-column main window, header bar, hotplug watcher, Qt key capture `eventFilter`, Proton launch env helper, and `QSystemTrayIcon` integration |
| `macro_tab.py` | Native dark-mode `Macros` tab (`Library` with 2-row cards & instant filtering, `Timings`, `Key Mappings`, `Activity`) |
| `macros/` | Integrated KBM macro engine (`engine.py` with zero-deepcopy `_DispatchCache`, `config.py`, `keymaps.py`, `uinput_out.py`, `window_detect.py`, `sound.py`, `default_config.json`) |
| `style.qss` | Matte obsidian (`#0B0C10`), crimson (`#FF2E4C`), and cyan (`#00E5FF`) Qt stylesheet |
| `install.sh` / `uninstall.sh` / `run.sh` | One-command installer (with auto-upgrade cleanup), uninstaller, and Desktop-aware launcher |
| `hud_overlay.py` | Wayland LayerShell & X11 always-on-top 1:1 vector Gamepad HUD (`xbox`, `ps5`, `ps4`, `xbox360`, `switch_pro`), `StatusPillHudWindow`, and `RadialProfileWheelWindow` |
| `v3_services.py` / `v3_1_services.py` | OBS Browser Source HTTP/SSE server, `hybristick-ctl` Unix socket server, PS LED lightbar sync, USB polling inspector, session history, Gist sync, rotating diagnostic logger, and `notify-send` alerts |
| `v3_dialogs.py` / `v3_1_dialogs.py` | Guided 5s Calibration Wizard, Flip-Cancel / Speedflip / Cadence trainers, Stick Replay, Wear Report, Profile Diff, Pro Preset Browser, Launch Helper, and HUD Button Glow Colors |
| `hybristick_ctl.py` | CLI remote control (`status --json`, `profile`, `hud`, `macro`, `active`, `gamepad-macro`) |
| `tests/` | Full 47-test unit & headless GUI suite (`test_math_engine.py`, `test_profiles.py`, `test_input_worker.py`, `test_macros_integration.py`, `test_gui_headless.py`, `test_v3_features.py`, `test_v3_1_features.py`, `test_v3_2_polish.py`, `test_v3_3_features.py`, `test_v3_3_2_enhancements.py`) |

---

## Running Tests

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```
