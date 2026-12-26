#!/usr/bin/env bash
set -euo pipefail

APP_ID="hybristick-linux"
APP_NAME="HybriStick Linux"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

INSTALL_DIR="${HOME}/.local/share/${APP_ID}"
VENV_DIR="${INSTALL_DIR}/venv"
BIN_DIR="${HOME}/.local/bin"
LAUNCHER_PATH="${BIN_DIR}/${APP_ID}"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
ICON_PATH="${ICON_DIR}/${APP_ID}.svg"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_PATH="${APPS_DIR}/${APP_ID}.desktop"

UDEV_RULE="/etc/udev/rules.d/99-hybristick-uinput.rules"
MODPROBE_CONF="/etc/modules-load.d/uinput.conf"

USE_VENV=0
NO_SYSTEM=0

for arg in "$@"; do
  case "${arg}" in
    --venv)
      USE_VENV=1
      ;;
    --no-system)
      NO_SYSTEM=1
      ;;
    -h|--help)
      cat <<EOF
Usage: ./install.sh [OPTIONS]

Install ${APP_NAME} with dependencies, uinput permissions, launcher, SVG icon, and desktop shortcut.

Options:
  --venv        Install Python packages into an isolated venv (~/.local/share/${APP_ID}/venv).
  --no-system   Skip system package install, modprobe, udev, and group changes (user files only).
  -h, --help    Show this help message.
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      exit 1
      ;;
  esac
done

resolve_source_dir() {
  if [ -f "${SCRIPT_DIR}/main.py" ]; then
    printf '%s\n' "${SCRIPT_DIR}"
    return 0
  fi

  local candidates=()
  local xdg_desktop=""

  if command -v xdg-user-dir >/dev/null 2>&1; then
    xdg_desktop="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
    if [ -n "${xdg_desktop}" ] && [ "${xdg_desktop}" != "${HOME}" ]; then
      candidates+=("${xdg_desktop}/${APP_ID}")
    fi
  fi

  if [ -n "${XDG_DESKTOP_DIR:-}" ]; then
    candidates+=("${XDG_DESKTOP_DIR}/${APP_ID}")
  fi

  candidates+=(
    "${HOME}/Desktop/${APP_ID}"
  )

  local dir=""
  for dir in "${candidates[@]}"; do
    if [ -n "${dir}" ] && [ -f "${dir}/main.py" ]; then
      printf '%s\n' "${dir}"
      return 0
    fi
  done

  return 1
}

if ! SOURCE_DIR="$(resolve_source_dir)"; then
  echo "ERROR: Could not find the '${APP_ID}' folder containing main.py." >&2
  echo "Place '${APP_ID}' on your Desktop (~/Desktop/${APP_ID}) or run install.sh from inside it." >&2
  exit 1
fi

echo "=============================================="
echo "  ${APP_NAME} — One-Command Installer"
echo "=============================================="
echo "  Source dir:   ${SOURCE_DIR}"

# 1. Stop any running instance and uninstall older versions cleanly (keeping user profiles).
find_running_pids() {
  local proc_dir="" pid="" comm="" cmd=""
  for proc_dir in /proc/[0-9]*; do
    pid="${proc_dir##*/}"
    if [ "${pid}" -eq "$$" ] || [ "${pid}" -eq "${PPID:-0}" ]; then
      continue
    fi
    [ -r "${proc_dir}/comm" ] && [ -r "${proc_dir}/cmdline" ] || continue
    comm="$(cat "${proc_dir}/comm" 2>/dev/null || true)"
    case "${comm}" in
      python*|pypy*)
        cmd="$({ tr '\0' ' ' < "${proc_dir}/cmdline"; } 2>/dev/null || true)"
        case "${cmd}" in
          *hybristick-linux/main.py*)
            printf '%s\n' "${pid}"
            ;;
        esac
        ;;
    esac
  done
}

RUNNING_PIDS="$(find_running_pids || true)"
STALE_DESKTOP_DIRS=()
src_real="$(realpath -m "${SOURCE_DIR}")"
for d_cand in \
  "$(command -v xdg-user-dir >/dev/null 2>&1 && xdg-user-dir DESKTOP 2>/dev/null || true)/${APP_ID}" \
  "${XDG_DESKTOP_DIR:-}/${APP_ID}" \
  "${HOME}/Desktop/${APP_ID}"; do
  [ -n "${d_cand}" ] && [ "${d_cand}" != "/${APP_ID}" ] || continue
  [ -d "${d_cand}" ] && [ -f "${d_cand}/main.py" ] || continue
  d_real="$(realpath -m "${d_cand}")"
  if [ "${d_real}" != "${src_real}" ]; then
    already=0
    for existing in "${STALE_DESKTOP_DIRS[@]:-}"; do
      [ "${existing}" = "${d_real}" ] && already=1
    done
    [ "${already}" -eq 0 ] && STALE_DESKTOP_DIRS+=("${d_real}")
  fi
done

HAS_OLD_INSTALL=0
if [ -d "${INSTALL_DIR}" ] || [ -e "${LAUNCHER_PATH}" ] || [ -e "${ICON_PATH}" ] || [ -e "${DESKTOP_PATH}" ] || [ -n "${RUNNING_PIDS}" ] || [ "${#STALE_DESKTOP_DIRS[@]}" -gt 0 ]; then
  HAS_OLD_INSTALL=1
fi

if [ "${HAS_OLD_INSTALL}" -eq 1 ]; then
  echo "[1/5] Existing installation detected — stopping and uninstalling older version..."
  if [ -n "${RUNNING_PIDS}" ]; then
    echo "      Stopping running HybriStick Linux instance (clean ungrab)..."
    for pid in ${RUNNING_PIDS}; do
      kill -TERM "${pid}" 2>/dev/null || true
    done
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      [ -z "$(find_running_pids || true)" ] && break
      sleep 0.2
    done
  fi

  inst_real="$(realpath -m "${INSTALL_DIR}")"
  if [ "${src_real}" != "${inst_real}" ]; then
    rm -rf "${INSTALL_DIR}"
  else
    rm -rf "${INSTALL_DIR}/__pycache__"
  fi
  for stale_dir in "${STALE_DESKTOP_DIRS[@]:-}"; do
    if [ -n "${stale_dir}" ] && [ -d "${stale_dir}" ]; then
      echo "      Removing stale copy at ${stale_dir}..."
      rm -rf "${stale_dir}"
    fi
  done
  rm -f "${LAUNCHER_PATH}" "${ICON_PATH}" "${DESKTOP_PATH}"
  rm -rf "${SOURCE_DIR}/__pycache__"

  if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
  fi
  echo "      Older version removed (preserved user profiles in ~/.config/hybristick-linux/)."
else
  echo "[1/5] No previous installation found — performing fresh install."
fi

# Helper to verify Python interpreter has both PyQt6 and evdev.
check_python_deps() {
  local py="$1"
  [ -x "${py}" ] || return 1
  "${py}" -c "import PyQt6, evdev" >/dev/null 2>&1
}

install_system_packages() {
  if command -v pacman >/dev/null 2>&1; then
    echo "[2/5] Detected pacman (Arch/CachyOS/Manjaro). Installing system packages..."
    sudo pacman -Sy --needed --noconfirm python python-pyqt6 python-evdev desktop-file-utils || return 1
  elif command -v apt-get >/dev/null 2>&1; then
    echo "[2/5] Detected apt (Debian/Ubuntu). Installing system packages..."
    sudo apt-get update && sudo apt-get install -y python3 python3-pyqt6 python3-evdev libqt6svg6 desktop-file-utils || return 1
  elif command -v dnf >/dev/null 2>&1; then
    echo "[2/5] Detected dnf (Fedora/RHEL). Installing system packages..."
    sudo dnf install -y python3 python3-pyqt6 python3-evdev qt6-qtsvg desktop-file-utils || return 1
  else
    echo "[2/5] No supported package manager (pacman/apt/dnf) detected; falling back to venv."
    return 1
  fi
}

setup_venv() {
  local base_py=""
  if [ -x /usr/bin/python3 ]; then
    base_py="/usr/bin/python3"
  elif command -v python3 >/dev/null 2>&1; then
    base_py="$(command -v python3)"
  else
    echo "ERROR: python3 not found." >&2
    exit 1
  fi

  echo "[2/5] Creating isolated virtual environment at ${VENV_DIR}..."
  mkdir -p "${INSTALL_DIR}"
  "${base_py}" -m venv "${VENV_DIR}"
  "${VENV_DIR}/bin/pip" install --upgrade pip
  "${VENV_DIR}/bin/pip" install -r "${SOURCE_DIR}/requirements.txt"
  PYTHON_BIN="${VENV_DIR}/bin/python3"
}

PYTHON_BIN=""

if [ "${NO_SYSTEM}" -eq 1 ]; then
  echo "[2/5] Skipping system package installation (--no-system)."
  if [ "${USE_VENV}" -eq 1 ]; then
    setup_venv
  elif check_python_deps "/usr/bin/python3"; then
    PYTHON_BIN="/usr/bin/python3"
  elif command -v python3 >/dev/null 2>&1 && check_python_deps "$(command -v python3)"; then
    PYTHON_BIN="$(command -v python3)"
  else
    echo "WARNING: PyQt6/evdev not found in system python; falling back to venv."
    setup_venv
  fi
else
  if [ "${USE_VENV}" -eq 1 ]; then
    setup_venv
  else
    if install_system_packages && check_python_deps "/usr/bin/python3"; then
      PYTHON_BIN="/usr/bin/python3"
    elif command -v python3 >/dev/null 2>&1 && check_python_deps "$(command -v python3)"; then
      PYTHON_BIN="$(command -v python3)"
    else
      echo "System packages did not satisfy PyQt6 + evdev; setting up isolated venv..."
      setup_venv
    fi
  fi
fi

echo "      Using Python interpreter: ${PYTHON_BIN}"

# 3. Configure uinput kernel module, udev rules, and input group.
NEED_RELOGIN=0
if [ "${NO_SYSTEM}" -eq 1 ]; then
  echo "[3/5] Skipping uinput/udev/group configuration (--no-system)."
else
  echo "[3/5] Configuring /dev/uinput and /dev/input permissions..."
  sudo modprobe uinput || echo "WARNING: modprobe uinput failed (may be built-in or restricted)."

  echo "uinput" | sudo tee "${MODPROBE_CONF}" >/dev/null

  sudo tee "${UDEV_RULE}" >/dev/null <<'EOF'
# Allow members of the 'input' group (and active local seat user) to emulate
# virtual controllers via /dev/uinput and grab physical gamepads cleanly.
KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput", TAG+="uaccess"
KERNEL=="event*", SUBSYSTEM=="input", MODE="0660", GROUP="input", TAG+="uaccess"
EOF

  if ! id -nG "${USER}" | tr ' ' '\n' | grep -qx "input"; then
    sudo usermod -aG input "${USER}"
    NEED_RELOGIN=1
  fi

  sudo udevadm control --reload-rules
  sudo udevadm trigger --subsystem-match=misc --subsystem-match=input || sudo udevadm trigger
fi

# 4. Copy application files & create launcher script.
echo "[4/5] Installing application files to ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}/assets" "${BIN_DIR}" "${ICON_DIR}" "${APPS_DIR}"

for f in math_engine.py profiles.py input_worker.py widgets.py dialogs.py hud_overlay.py v3_services.py v3_dialogs.py v3_1_services.py v3_1_dialogs.py hybristick_ctl.py macro_tab.py gui.py main.py style.qss requirements.txt README.md run.sh; do
  if [ -f "${SOURCE_DIR}/${f}" ]; then
    install -m 0644 "${SOURCE_DIR}/${f}" "${INSTALL_DIR}/${f}"
  fi
done
chmod 0755 "${INSTALL_DIR}/main.py"
[ -f "${INSTALL_DIR}/run.sh" ] && chmod 0755 "${INSTALL_DIR}/run.sh"
if [ -d "${SOURCE_DIR}/macros" ]; then
  mkdir -p "${INSTALL_DIR}/macros"
  for mf in "${SOURCE_DIR}/macros/"*; do
    [ -f "${mf}" ] && install -m 0644 "${mf}" "${INSTALL_DIR}/macros/$(basename "${mf}")"
  done
fi
for svg in "${SOURCE_DIR}/assets/"*.svg; do
  [ -f "${svg}" ] && install -m 0644 "${svg}" "${INSTALL_DIR}/assets/$(basename "${svg}")"
done

cat > "${LAUNCHER_PATH}" <<EOF
#!/usr/bin/env bash
set -euo pipefail

APP_ID="${APP_ID}"
INSTALL_DIR="${INSTALL_DIR}"
DEFAULT_PYTHON="${PYTHON_BIN}"

resolve_app_dir() {
  local candidates=("\${INSTALL_DIR}")
  local xdg_desktop=""

  if command -v xdg-user-dir >/dev/null 2>&1; then
    xdg_desktop="\$(xdg-user-dir DESKTOP 2>/dev/null || true)"
    if [ -n "\${xdg_desktop}" ] && [ "\${xdg_desktop}" != "\${HOME}" ]; then
      candidates+=("\${xdg_desktop}/\${APP_ID}")
    fi
  fi

  if [ -n "\${XDG_DESKTOP_DIR:-}" ]; then
    candidates+=("\${XDG_DESKTOP_DIR}/\${APP_ID}")
  fi

  candidates+=("\${HOME}/Desktop/\${APP_ID}")

  local dir=""
  for dir in "\${candidates[@]}"; do
    if [ -n "\${dir}" ] && [ -f "\${dir}/main.py" ]; then
      printf '%s\n' "\${dir}"
      return 0
    fi
  done

  return 1
}

if ! APP_DIR="\$(resolve_app_dir)"; then
  echo "ERROR: Could not find '\${APP_ID}/main.py' on Desktop or in \${INSTALL_DIR}." >&2
  exit 1
fi

RUN_PYTHON="\${DEFAULT_PYTHON}"
if [ -x "\${APP_DIR}/venv/bin/python3" ]; then
  RUN_PYTHON="\${APP_DIR}/venv/bin/python3"
fi

exec "\${RUN_PYTHON}" "\${APP_DIR}/main.py" "\$@"
EOF
chmod 0755 "${LAUNCHER_PATH}"

cat > "${BIN_DIR}/hybristick-ctl" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec "${PYTHON_BIN}" "${INSTALL_DIR}/hybristick_ctl.py" "\$@"
EOF
chmod 0755 "${BIN_DIR}/hybristick-ctl"

# 5. Install icon and .desktop launcher entry.
echo "[5/5] Installing icon and desktop shortcut..."
install -m 0644 "${SOURCE_DIR}/assets/hybristick-linux.svg" "${ICON_PATH}"

cat > "${DESKTOP_PATH}" <<EOF
[Desktop Entry]
Type=Application
Name=${APP_NAME}
GenericName=Gamepad Deadzone Tuner
Comment=Low-latency hybrid deadzone, outer boundary, and response curve tuner for Linux gamepads
Exec=${LAUNCHER_PATH}
Icon=${APP_ID}
Terminal=false
Categories=Game;Utility;
Keywords=controller;gamepad;rocket league;deadzone;uinput;steam;proton;
StartupWMClass=hybristick-linux
EOF
chmod 0644 "${DESKTOP_PATH}"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
fi

if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f "${HOME}/.local/share/icons/hicolor" >/dev/null 2>&1 || true
fi

echo ""
echo "=============================================="
echo "  ${APP_NAME} installed successfully!"
echo "=============================================="
echo "  Launcher:     ${LAUNCHER_PATH}"
echo "  App files:    ${INSTALL_DIR}"
echo "  Desktop file: ${DESKTOP_PATH}"
echo "  Icon:         ${ICON_PATH}"
echo ""
if [ "${NEED_RELOGIN}" -eq 1 ]; then
  echo "  IMPORTANT: '${USER}' was added to the 'input' group."
  echo "  Please LOG OUT and LOG BACK IN (or reboot) once so"
  echo "  /dev/uinput and /dev/input/event* permissions take effect."
  echo ""
elif [ "${NO_SYSTEM}" -eq 0 ]; then
  echo "  User '${USER}' is already in the 'input' group — ready to launch!"
  echo ""
fi
echo "  Launch from your application menu or run:"
echo "    ${LAUNCHER_PATH}"
echo "  (Tip: ensure ~/.local/bin is in your PATH to run 'hybristick-linux')"
