"""v3.0.0 background services for HybriStick Linux:
- C5: DualShock 4 / DualSense physical LED lightbar sync (/sys/class/leds/*)
- C6: OBS Browser Source local HTTP + SSE server (live transparent SVG gamepad overlay)
- F2: Unix domain socket remote control server for `hybristick-ctl`
- E1: Built-in Native Virtual Gamepad Macro presets (pure virtual Xbox analog + buttons)
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any, Callable


# ---------------------------------------------------------------------------
# C5: DualShock 4 / DualSense Physical LED Lightbar Sync
# ---------------------------------------------------------------------------

def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    h = str(hex_color or "#FF2E4C").strip().lstrip("#")
    if len(h) != 6:
        return (255, 46, 76)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (255, 46, 76)


def sync_controller_lightbar(
    hex_color: str,
    leds_root: Path = Path("/sys/class/leds"),
) -> int:
    """Write RGB color to any connected PlayStation controller lightbar under /sys/class/leds.

    Supports both modern `multicolor` (`rgb:indicator` / `multi_intensity`) and legacy
    separate `:red`/`:green`/`:blue` LED sysfs nodes. Returns number of LEDs updated.
    """
    if not leds_root.is_dir():
        return 0
    r, g, b = _parse_hex_rgb(hex_color)
    updated = 0
    try:
        entries = list(leds_root.iterdir())
    except OSError:
        return 0

    # Modern DualSense / DS4 multicolor LED (e.g., playstation::rgb or *:rgb:indicator)
    for entry in entries:
        name = entry.name.lower()
        if "rgb" in name and ("playstation" in name or "sony" in name or "054c" in name or "dualsense" in name):
            mi = entry / "multi_intensity"
            br = entry / "brightness"
            if mi.is_file():
                try:
                    mi.write_text(f"{r} {g} {b}\n", encoding="utf-8")
                    if br.is_file():
                        br.write_text("255\n", encoding="utf-8")
                    updated += 1
                except OSError:
                    pass

    # Legacy DualShock 4 separate :red / :green / :blue nodes
    for entry in entries:
        name = entry.name.lower()
        if not ("054c" in name or "sony" in name or "playstation" in name):
            continue
        br = entry / "brightness"
        if not br.is_file():
            continue
        val = None
        if name.endswith(":red"):
            val = r
        elif name.endswith(":green"):
            val = g
        elif name.endswith(":blue"):
            val = b
        if val is not None:
            try:
                br.write_text(f"{val}\n", encoding="utf-8")
                updated += 1
            except OSError:
                pass
    return updated


# ---------------------------------------------------------------------------
# E1: Native Virtual Gamepad Macro Presets (Pure Analog + Virtual Buttons)
# ---------------------------------------------------------------------------

def build_native_speedflip_steps(direction: str = "right") -> list[dict[str, Any]]:
    """Pure virtual gamepad Speedflip sequence (exact 30° diagonal + Jump + -Y cancel)."""
    sign = 1.0 if direction == "right" else -1.0
    diag_x = round(sign * math.sin(math.radians(30.0)), 4)
    diag_y = round(math.cos(math.radians(30.0)), 4)
    # 304 = BTN_SOUTH (A / Jump), 311 = BTN_TR (RB / Boost optional)
    return [
        {"type": "stick", "x": diag_x, "y": diag_y},
        {"type": "btn_press", "code": 304},
        {"type": "delay", "ms": 48},
        {"type": "btn_release", "code": 304},
        {"type": "delay", "ms": 22},
        {"type": "btn_press", "code": 304},
        {"type": "delay", "ms": 28},
        {"type": "btn_release", "code": 304},
        {"type": "stick", "x": 0.0, "y": -1.0},
        {"type": "delay", "ms": 620},
        {"type": "stick_release"},
    ]


def build_native_halfflip_steps() -> list[dict[str, Any]]:
    """Pure virtual gamepad Half-Flip (Backflip + instant +Y cancel)."""
    return [
        {"type": "stick", "x": 0.0, "y": -1.0},
        {"type": "btn_press", "code": 304},
        {"type": "delay", "ms": 45},
        {"type": "btn_release", "code": 304},
        {"type": "delay", "ms": 25},
        {"type": "btn_press", "code": 304},
        {"type": "delay", "ms": 30},
        {"type": "btn_release", "code": 304},
        {"type": "stick", "x": 0.0, "y": 1.0},
        {"type": "delay", "ms": 580},
        {"type": "stick_release"},
    ]


NATIVE_GAMEPAD_MACROS: dict[str, tuple[str, Callable[[], list[dict[str, Any]]]]] = {
    "native_speedflip_right": ("Native Gamepad Speedflip Right (30°)", lambda: build_native_speedflip_steps("right")),
    "native_speedflip_left": ("Native Gamepad Speedflip Left (-30°)", lambda: build_native_speedflip_steps("left")),
    "native_halfflip": ("Native Gamepad Half-Flip", build_native_halfflip_steps),
}


# ---------------------------------------------------------------------------
# C6: OBS Browser Source Local HTTP + SSE Overlay Server
# ---------------------------------------------------------------------------

_OBS_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>HybriStick OBS Overlay v3.1</title>
<style>
  html,body{margin:0;padding:0;background:transparent;overflow:hidden;font-family:Inter,sans-serif;}
  svg{width:340px;height:232px;display:block;}
</style></head><body>
<svg id="pad" viewBox="0 0 340 232">
  <defs>
    <linearGradient id="bodyGrad" x1="0" y1="0" x2="0" y2="1">
      <stop id="gTop" offset="0%" stop-color="#323642"/>
      <stop id="gMid" offset="52%" stop-color="#222632"/>
      <stop id="gBot" offset="100%" stop-color="#181b23"/>
    </linearGradient>
    <clipPath id="ltClip"><rect x="76" y="8" width="42" height="32" rx="7"/></clipPath>
    <clipPath id="rtClip"><rect x="222" y="8" width="42" height="32" rx="7"/></clipPath>
  </defs>
  <rect x="76" y="8" width="42" height="32" rx="7" fill="#141821" stroke="#5a637a"/>
  <rect id="ltFill" x="76" y="40" width="42" height="0" fill="#ff2e4c" clip-path="url(#ltClip)"/>
  <rect x="222" y="8" width="42" height="32" rx="7" fill="#141821" stroke="#5a637a"/>
  <rect id="rtFill" x="222" y="40" width="42" height="0" fill="#ff2e4c" clip-path="url(#rtClip)"/>
  <path id="body" d="M106,44 C122,46 130,52 146,52 L194,52 C210,52 218,46 234,44 C260,42 282,54 294,78 C306,104 316,140 318,172 C320,194 304,204 286,202 C268,200 252,178 238,166 C226,158 206,158 170,158 C134,158 114,158 102,166 C88,178 72,200 54,202 C36,204 20,194 22,172 C24,140 34,104 46,78 C58,54 80,42 106,44 Z" fill="url(#bodyGrad)" stroke="#5a637a" stroke-width="2"/>
  <circle id="lw" cx="88" cy="95" r="22" fill="#0d1017" stroke="#5a637a"/>
  <circle id="ls" cx="88" cy="95" r="14" fill="#eef2fa" stroke="#ff2e4c" stroke-width="2"/>
  <circle id="rw" cx="212" cy="134" r="22" fill="#0d1017" stroke="#5a637a"/>
  <circle id="rs" cx="212" cy="134" r="14" fill="#eef2fa" stroke="#ff2e4c" stroke-width="2"/>
  <circle id="b_a" cx="252" cy="114" r="8.5" fill="#1b202b" stroke="#36e080"/>
  <circle id="b_b" cx="271" cy="95" r="8.5" fill="#1b202b" stroke="#ff5c6c"/>
  <circle id="b_x" cx="233" cy="95" r="8.5" fill="#1b202b" stroke="#3ccbff"/>
  <circle id="b_y" cx="252" cy="76" r="8.5" fill="#1b202b" stroke="#ffd147"/>
  <text id="ips" x="170" y="220" text-anchor="middle" fill="#e8ecf5" font-size="10" font-family="monospace" display="none"></text>
</svg>
<script>
const STYLES = {
  obsidian: ['#323642','#222632','#181b23','#545c72'],
  white:    ['#f6f8fc','#e4e9f2','#d2d8e4','#9ca5b8'],
  outline:  ['rgba(12,14,20,0.45)','rgba(10,12,18,0.52)','rgba(8,10,15,0.6)','#00d4ff'],
  pastel:   ['#ff4ee2','#ba98ff','#56f4ff','#ffffff'],
  midnight: ['#20448a','#142c60','#0c1838','#60a8ff'],
  crimson:  ['#8a182e','#581020','#220c14','#ff5676'],
  sunset:   ['#ff7e48','#ec3e86','#5e228e','#ffd0a0'],
  stealth:  ['rgba(24,28,38,0.7)','rgba(18,21,29,0.75)','rgba(12,14,20,0.8)','#8c98b2']
};
const es = new EventSource('/events');
es.onmessage = (e) => {
  const s = JSON.parse(e.data);
  const acc = s.accent || '#ff2e4c';
  const st = STYLES[s.style] || STYLES.obsidian;
  document.getElementById('gTop').setAttribute('stop-color', st[0]);
  document.getElementById('gMid').setAttribute('stop-color', st[1]);
  document.getElementById('gBot').setAttribute('stop-color', st[2]);
  document.getElementById('body').setAttribute('stroke', s.style === 'outline' ? acc : st[3]);
  const isPs = (s.layout === 'ps5' || s.layout === 'ps4');
  const lx0 = isPs ? 128 : 88, ly0 = isPs ? 134 : 95;
  document.getElementById('lw').setAttribute('cx', lx0); document.getElementById('lw').setAttribute('cy', ly0);
  document.getElementById('ls').setAttribute('cx', lx0 + (s.lx||0)*10);
  document.getElementById('ls').setAttribute('cy', ly0 - (s.ly||0)*10);
  document.getElementById('rs').setAttribute('cx', 212 + (s.rx||0)*10);
  document.getElementById('rs').setAttribute('cy', 134 - (s.ry||0)*10);
  const ltH = Math.min(1, Math.max(0, s.lt||0)) * 32;
  const rtH = Math.min(1, Math.max(0, s.rt||0)) * 32;
  const lf = document.getElementById('ltFill'); lf.setAttribute('y', 40 - ltH); lf.setAttribute('height', ltH); lf.setAttribute('fill', acc);
  const rf = document.getElementById('rtFill'); rf.setAttribute('y', 40 - rtH); rf.setAttribute('height', rtH); rf.setAttribute('fill', acc);
  const btns = new Set(s.buttons || []);
  document.getElementById('b_a').setAttribute('fill', btns.has(304) ? acc : '#1b202b');
  document.getElementById('b_b').setAttribute('fill', btns.has(305) ? acc : '#1b202b');
  document.getElementById('b_x').setAttribute('fill', btns.has(307) ? acc : '#1b202b');
  document.getElementById('b_y').setAttribute('fill', btns.has(308) ? acc : '#1b202b');
};
</script></body></html>
"""


class ObsOverlayServer:
    """Lightweight localhost HTTP + SSE server for OBS Browser Source (`http://127.0.0.1:47890`)."""

    def __init__(self, port: int = 47890) -> None:
        self._port = int(port)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0, "lt": 0.0, "rt": 0.0, "buttons": [], "accent": "#FF2E4C"}
        self._lock = threading.Lock()
        self._running = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}/"

    def is_running(self) -> bool:
        return self._running

    def update_state(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._state = dict(state)

    def start(self) -> str:
        if self._running:
            return self.url
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                pass

            def do_GET(self):
                if self.path == "/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    try:
                        while parent._running:
                            with parent._lock:
                                payload = json.dumps(parent._state)
                            self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                            self.wfile.flush()
                            time.sleep(0.016)
                    except OSError:
                        pass
                    return
                if self.path == "/state.json":
                    with parent._lock:
                        body = json.dumps(parent._state).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = _OBS_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class _ReusableHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True

        self._server = _ReusableHTTPServer(("127.0.0.1", self._port), _Handler)
        self._server.daemon_threads = True
        self._running = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="HybriStickOBS", daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        self._running = False
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# F2: Unix Domain Socket Remote Control Server (`hybristick-ctl`)
# ---------------------------------------------------------------------------

def default_ctl_socket_path() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".cache")
    return base / "hybristick-linux" / "ctl.sock"


class RemoteControlServer:
    """Line-delimited JSON Unix socket server allowing `hybristick-ctl` to control the live app."""

    def __init__(
        self,
        handler: Callable[[dict[str, Any]], dict[str, Any]],
        socket_path: Path | None = None,
    ) -> None:
        self._handler = handler
        self._path = socket_path or default_ctl_socket_path()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def socket_path(self) -> Path:
        return self._path

    def start(self) -> Path:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            try:
                self._path.unlink()
            except OSError:
                pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self._path))
        sock.listen(8)
        sock.settimeout(0.35)
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve, name="HybriStickCtlServer", daemon=True)
        self._thread.start()
        return self._path

    def _serve(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                with conn:
                    conn.settimeout(1.5)
                    raw = conn.recv(8192).decode("utf-8", errors="ignore").strip()
                    req = json.loads(raw) if raw else {}
                    resp = self._handler(req if isinstance(req, dict) else {})
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
            except Exception as exc:
                try:
                    conn.sendall((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._path.exists():
            try:
                self._path.unlink()
            except OSError:
                pass


def send_ctl_command(payload: dict[str, Any], socket_path: Path | None = None) -> dict[str, Any]:
    """Client helper used by `hybristick-ctl` and tests."""
    sp = socket_path or default_ctl_socket_path()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(2.0)
        s.connect(str(sp))
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        data = s.recv(16384).decode("utf-8", errors="ignore").strip()
        return json.loads(data) if data else {"ok": False, "error": "empty response"}
