#!/usr/bin/env bash
set -euo pipefail

APP_ID="hybristick-linux"
APP_NAME="HybriStick Linux"

INSTALL_DIR="${HOME}/.local/share/${APP_ID}"
LAUNCHER_PATH="${HOME}/.local/bin/${APP_ID}"
ICON_PATH="${HOME}/.local/share/icons/hicolor/scalable/apps/${APP_ID}.svg"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_PATH="${APPS_DIR}/${APP_ID}.desktop"
CONFIG_DIR="${HOME}/.config/${APP_ID}"

UDEV_RULE="/etc/udev/rules.d/99-hybristick-uinput.rules"
MODPROBE_CONF="/etc/modules-load.d/uinput.conf"

PURGE=0
for arg in "$@"; do
  case "${arg}" in
    --purge)
      PURGE=1
      ;;
    -h|--help)
      cat <<EOF
Usage: ./uninstall.sh [OPTIONS]

Remove ${APP_NAME} application files, launcher, icon, and desktop entry.

Options:
  --purge      Also remove udev rule, /etc/modules-load.d/uinput.conf, and user profiles (${CONFIG_DIR}).
  -h, --help   Show this help message.
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      exit 1
      ;;
  esac
done

echo "Removing ${APP_NAME}..."
rm -rf "${INSTALL_DIR}"
rm -f "${LAUNCHER_PATH}" "${ICON_PATH}" "${DESKTOP_PATH}"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
fi

if [ "${PURGE}" -eq 1 ]; then
  echo "Purging user configuration (${CONFIG_DIR})..."
  rm -rf "${CONFIG_DIR}"

  if [ -f "${UDEV_RULE}" ]; then
    echo "Removing ${UDEV_RULE}..."
    sudo rm -f "${UDEV_RULE}"
    sudo udevadm control --reload-rules || true
    sudo udevadm trigger --subsystem-match=misc --subsystem-match=input || true
  fi
  if [ -f "${MODPROBE_CONF}" ]; then
    echo "Removing ${MODPROBE_CONF}..."
    sudo rm -f "${MODPROBE_CONF}"
  fi
  echo "Note: user '${USER}' was NOT removed from the 'input' group (other tools may rely on it)."
else
  echo "Kept user profiles in ${CONFIG_DIR}. Run with --purge to remove everything."
fi

echo "${APP_NAME} uninstalled."
