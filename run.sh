#!/usr/bin/env bash
set -euo pipefail

APP_ID="hybristick-linux"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${HOME}/.local/share/${APP_ID}"

resolve_app_dir() {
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
    "${SCRIPT_DIR}"
    "${INSTALL_DIR}"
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

check_python_deps() {
  local py="$1"
  [ -x "${py}" ] || return 1
  "${py}" -c "import PyQt6, evdev" >/dev/null 2>&1
}

resolve_python() {
  local app_dir="$1"
  local candidates=(
    "${INSTALL_DIR}/venv/bin/python3"
    "${app_dir}/venv/bin/python3"
    "/usr/bin/python3"
  )

  if command -v python3 >/dev/null 2>&1; then
    candidates+=("$(command -v python3)")
  fi

  local py=""
  for py in "${candidates[@]}"; do
    if check_python_deps "${py}"; then
      printf '%s\n' "${py}"
      return 0
    fi
  done

  if [ -x "/usr/bin/python3" ]; then
    printf '%s\n' "/usr/bin/python3"
    return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi

  return 1
}

if ! APP_DIR="$(resolve_app_dir)"; then
  echo "ERROR: Could not find the '${APP_ID}' folder containing main.py." >&2
  echo "Please place the '${APP_ID}' folder on your Desktop (~/Desktop/${APP_ID}) and try again." >&2
  exit 1
fi

if ! PYTHON_BIN="$(resolve_python "${APP_DIR}")"; then
  echo "ERROR: python3 not found. Please install Python 3, PyQt6, and python-evdev (or run ./install.sh)." >&2
  exit 1
fi

exec "${PYTHON_BIN}" "${APP_DIR}/main.py" "$@"
