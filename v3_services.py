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
<html><head><meta charset="utf-8"><title>HybriStick OBS Overlay v3.3</title>
<style>
  html,body{margin:0;padding:0;background:transparent;overflow:hidden;font-family:Inter,sans-serif;}
  svg{width:340px;height:262px;display:block;}
</style></head><body>
<svg id="pad" viewBox="0 0 340 262">
  <defs>
    <linearGradient id="bodyGrad" x1="0" y1="0" x2="0" y2="1">
      <stop id="gTop" offset="0%" stop-color="#323642"/>
      <stop id="gMid" offset="52%" stop-color="#222632"/>
      <stop id="gBot" offset="100%" stop-color="#181b23"/>
    </linearGradient>
    <clipPath id="ltClip"><rect x="76" y="8" width="42" height="36" rx="7"/></clipPath>
    <clipPath id="rtClip"><rect x="222" y="8" width="42" height="36" rx="7"/></clipPath>
  </defs>
  <rect x="76" y="8" width="42" height="36" rx="7" fill="#141821" stroke="#5a637a"/>
  <rect id="ltFill" x="76" y="44" width="42" height="0" fill="#ff2e4c" clip-path="url(#ltClip)"/>
  <rect x="222" y="8" width="42" height="36" rx="7" fill="#141821" stroke="#5a637a"/>
  <rect id="rtFill" x="222" y="44" width="42" height="0" fill="#ff2e4c" clip-path="url(#rtClip)"/>
  <path id="lb" d="M68,55 C78,39 98,35 118,39 L116,51 C98,47 82,49 74,60 Z" fill="#161922" stroke="#5a637a"/>
  <path id="rb" d="M272,55 C262,39 242,35 222,39 L224,51 C242,47 258,49 266,60 Z" fill="#161922" stroke="#5a637a"/>
  <path id="body" d="" fill="url(#bodyGrad)" stroke="#5a637a" stroke-width="2"/>
  <path id="accentTrim" d="" fill="rgba(0,0,0,0.45)" stroke="none"/>
  <circle id="lw" cx="84" cy="101" r="24" fill="#0d1017" stroke="#5a637a"/>
  <circle id="ls" cx="84" cy="101" r="15" fill="#eef2fa" stroke="#ff2e4c" stroke-width="2"/>
  <circle id="rw" cx="214" cy="149" r="24" fill="#0d1017" stroke="#5a637a"/>
  <circle id="rs" cx="214" cy="149" r="15" fill="#eef2fa" stroke="#ff2e4c" stroke-width="2"/>
  <circle id="b_a" cx="254" cy="123" r="9.8" fill="#1b202b" stroke="#36e080"/>
  <circle id="b_b" cx="276" cy="101" r="9.8" fill="#1b202b" stroke="#ff5c6c"/>
  <circle id="b_x" cx="232" cy="101" r="9.8" fill="#1b202b" stroke="#3ccbff"/>
  <circle id="b_y" cx="254" cy="79" r="9.8" fill="#1b202b" stroke="#ffd147"/>
  <text id="ips" x="170" y="252" text-anchor="middle" fill="#e8ecf5" font-size="10" font-family="monospace" display="none"></text>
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
const BODIES = {
  xbox:       'M106,44 C118,44 124,47 136,47 L204,47 C216,47 222,44 234,44 C264,44 286,62 298,94 C311,128 322,168 322,198 C322,222 308,237 294,237 C280,237 260,206 240,184 C228,174 214,174 170,174 C126,174 112,174 100,184 C80,206 60,237 46,237 C32,237 18,222 18,198 C18,168 29,128 42,94 C54,62 76,44 106,44 Z',
  xbox360:    'M106,44 C130,38 210,38 234,44 C266,48 290,68 302,104 C314,140 322,178 318,208 C314,228 298,238 282,235 C264,232 246,200 230,178 C214,162 196,166 170,166 C144,166 126,162 110,178 C94,200 76,232 58,235 C42,238 26,228 22,208 C18,178 26,140 38,104 C50,68 74,48 106,44 Z',
  switch_pro: 'M104,43 L236,43 C268,44 290,64 302,100 C314,136 322,176 318,206 C314,226 300,236 284,234 C268,232 250,198 234,174 C224,162 208,162 170,162 C132,162 116,162 106,174 C90,198 72,232 56,234 C40,236 26,226 22,206 C18,176 26,136 38,100 C50,64 72,44 104,43 Z',
  ps5:        'M82,44 C106,40 138,39 170,39 C202,39 234,40 258,44 C286,49 304,76 314,118 C322,152 326,188 322,218 C320,231 308,237 292,237 C280,237 264,204 248,176 C240,164 228,164 170,164 C112,164 100,164 92,176 C76,204 60,237 48,237 C32,237 20,231 18,218 C14,188 18,152 26,118 C36,76 54,49 82,44 Z',
  ps4:        'M82,46 C98,44 110,44 120,44 L220,44 C230,44 242,44 258,46 C286,49 306,72 312,102 C318,134 322,174 318,204 C314,226 298,236 280,234 C262,232 248,204 238,174 C234,166 228,169 220,169 C206,169 198,158 184,157 L156,157 C142,158 134,169 120,169 C112,169 106,166 102,174 C92,204 78,232 60,234 C42,236 26,226 22,204 C18,174 22,134 28,102 C34,72 54,49 82,46 Z'
};
const TRIMS = {
  ps5: 'M109,39 L231,39 L221,94 Q219,103 210,103 L130,103 Q121,103 119,94 Z',
  ps4: 'M116,43 L224,43 L224,95 Q224,101 218,101 L122,101 Q116,101 116,95 Z',
  xbox: 'M116,44 L224,44 C216,58 208,80 194,86 L146,86 C132,80 124,58 116,44 Z',
  xbox360: '',
  switch_pro: ''
};
const es = new EventSource('/events');
es.onmessage = (e) => {
  const s = JSON.parse(e.data);
  const acc = s.accent || '#ff2e4c';
  const bc = s.button_colors || {};
  const col = (k) => bc[k] || acc;
  const lay = BODIES[s.layout] ? s.layout : 'xbox';
  const st = STYLES[s.style] || STYLES.obsidian;
  document.getElementById('gTop').setAttribute('stop-color', st[0]);
  document.getElementById('gMid').setAttribute('stop-color', st[1]);
  document.getElementById('gBot').setAttribute('stop-color', st[2]);
  document.getElementById('body').setAttribute('d', BODIES[lay]);
  document.getElementById('body').setAttribute('stroke', s.style === 'outline' ? acc : st[3]);
  document.getElementById('accentTrim').setAttribute('d', TRIMS[lay] || '');
  const isPs = (lay === 'ps5' || lay === 'ps4');
  const lx0 = isPs ? (lay === 'ps5' ? 122 : 120) : 84;
  const ly0 = isPs ? (lay === 'ps5' ? 139 : 143) : 101;
  const rx0 = isPs ? (lay === 'ps5' ? 218 : 220) : 214;
  const ry0 = isPs ? (lay === 'ps5' ? 139 : 143) : 149;
  const fcx = isPs ? 266 : 254, fcy = isPs ? (lay === 'ps5' ? 96 : 94) : 101, fsp = isPs ? 22.5 : 22.0;
  document.getElementById('lw').setAttribute('cx', lx0); document.getElementById('lw').setAttribute('cy', ly0);
  document.getElementById('rw').setAttribute('cx', rx0); document.getElementById('rw').setAttribute('cy', ry0);
  document.getElementById('ls').setAttribute('cx', lx0 + (s.lx||0)*11);
  document.getElementById('ls').setAttribute('cy', ly0 - (s.ly||0)*11);
  document.getElementById('ls').setAttribute('stroke', col('l3'));
  document.getElementById('rs').setAttribute('cx', rx0 + (s.rx||0)*11);
  document.getElementById('rs').setAttribute('cy', ry0 - (s.ry||0)*11);
  document.getElementById('rs').setAttribute('stroke', col('r3'));
  const ltH = Math.min(1, Math.max(0, s.lt||0)) * 36;
  const rtH = Math.min(1, Math.max(0, s.rt||0)) * 36;
  const lf = document.getElementById('ltFill'); lf.setAttribute('y', 44 - ltH); lf.setAttribute('height', ltH); lf.setAttribute('fill', col('lt'));
  const rf = document.getElementById('rtFill'); rf.setAttribute('y', 44 - rtH); rf.setAttribute('height', rtH); rf.setAttribute('fill', col('rt'));
  const btns = new Set(s.buttons || []);
  document.getElementById('lb').setAttribute('fill', btns.has(310) ? col('lb') : '#161922');
  document.getElementById('rb').setAttribute('fill', btns.has(311) ? col('rb') : '#161922');
  document.getElementById('b_a').setAttribute('cx', fcx); document.getElementById('b_a').setAttribute('cy', fcy + fsp);
  document.getElementById('b_b').setAttribute('cx', fcx + fsp); document.getElementById('b_b').setAttribute('cy', fcy);
  document.getElementById('b_x').setAttribute('cx', fcx - fsp); document.getElementById('b_x').setAttribute('cy', fcy);
  document.getElementById('b_y').setAttribute('cx', fcx); document.getElementById('b_y').setAttribute('cy', fcy - fsp);
  const leftCode = isPs ? 308 : 307, topCode = isPs ? 307 : 308;
  document.getElementById('b_a').setAttribute('fill', btns.has(304) ? col('a') : '#1b202b');
  document.getElementById('b_b').setAttribute('fill', btns.has(305) ? col('b') : '#1b202b');
  document.getElementById('b_x').setAttribute('fill', btns.has(leftCode) ? col('x') : '#1b202b');
  document.getElementById('b_y').setAttribute('fill', btns.has(topCode) ? col('y') : '#1b202b');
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
