#!/usr/bin/env python3
"""hybristick-ctl — CLI remote control for a running HybriStick Linux instance (F2).

Examples:
  hybristick-ctl status
  hybristick-ctl profile "Freestyle Aggressive"
  hybristick-ctl hud toggle
  hybristick-ctl hud show
  hybristick-ctl hud hide
  hybristick-ctl active on
  hybristick-ctl active off
  hybristick-ctl gamepad-macro native_speedflip_right
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from v3_services import default_ctl_socket_path, send_ctl_command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hybristick-ctl", description="Remote control for HybriStick Linux")
    parser.add_argument("--socket", type=str, default="", help="Override ctl.sock path")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Print live status JSON")
    p_st.add_argument("--json", action="store_true", help="Output compact JSON (default pretty JSON)")

    p_prof = sub.add_parser("profile", help="Switch active tuning profile")
    p_prof.add_argument("name", help="Exact profile name")

    p_hud = sub.add_parser("hud", help="Control Gamepad Overlay HUD")
    p_hud.add_argument("action", choices=("toggle", "show", "hide", "lock", "unlock", "layout", "style"))
    p_hud.add_argument("value", nargs="?", default="", help="Layout or style key (for 'layout'/'style')")

    p_mac = sub.add_parser("macro", help="Enable, disable, or toggle KBM macro engine")
    p_mac.add_argument("state", choices=("on", "off", "toggle"))

    p_act = sub.add_parser("active", help="Enable or pause virtual processing")
    p_act.add_argument("state", choices=("on", "off", "toggle"))

    p_gm = sub.add_parser("gamepad-macro", help="Trigger a native virtual gamepad macro")
    p_gm.add_argument("macro_id", help="Native macro ID (e.g. native_speedflip_right)")

    args = parser.parse_args(argv)
    payload: dict[str, object] = {"cmd": args.cmd}
    if args.cmd == "profile":
        payload["name"] = args.name
    elif args.cmd == "hud":
        payload["action"] = args.action
        if args.value:
            payload["value"] = args.value
    elif args.cmd == "macro":
        payload["state"] = args.state
    elif args.cmd == "active":
        payload["state"] = args.state
    elif args.cmd == "gamepad-macro":
        payload["macro_id"] = args.macro_id

    sock_path = Path(args.socket) if args.socket else default_ctl_socket_path()
    try:
        resp = send_ctl_command(payload, socket_path=sock_path)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1

    if args.cmd == "status" and getattr(args, "json", False):
        print(json.dumps(resp))
    else:
        print(json.dumps(resp, indent=2))
    return 0 if resp.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
