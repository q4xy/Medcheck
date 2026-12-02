#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MedCheck Pi — Network Control Dashboard Server
==============================================
Lightweight HTTP dashboard accessible over the local network with two
primary control buttons:
- O : Original (Genuine)
- C : Counterfeit

When Scan is clicked in MedCheck Pi, the scanner waits for the O or C
response from this dashboard, while running real OCR on the captured
medicine image.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import uuid
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)


def get_local_ip() -> str:
    """Best-effort LAN IP address discovery for network access URLs."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.3)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>MedCheck Pi</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%;
    height: 100%;
    overflow: hidden;
    background: #000000;
    color: #FFFFFF;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  .grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    width: 100vw;
    height: 100dvh;
    min-height: 100vh;
  }
  button {
    background: #000000;
    color: #FFFFFF;
    border: none;
    width: 100%;
    height: 100%;
    font-size: clamp(5rem, 22vw, 14rem);
    font-weight: 700;
    letter-spacing: 0.04em;
    cursor: pointer;
    user-select: none;
    -webkit-tap-highlight-color: transparent;
    transition: background 0.14s ease, color 0.14s ease, transform 0.08s ease;
  }
  .btn-o {
    border-right: 1px solid #242424;
  }
  button:hover {
    background: #101010;
  }
  button:active, button.sent {
    background: #FFFFFF;
    color: #000000;
    transform: scale(0.99);
  }
  button:focus-visible {
    outline: 3px solid #FFFFFF;
    outline-offset: -8px;
  }
  .legend {
    position: fixed;
    bottom: 14px;
    left: 50%;
    transform: translateX(-50%);
    font-size: 11px;
    letter-spacing: 0.06em;
    color: rgba(255, 255, 255, 0.55);
    pointer-events: none;
    white-space: nowrap;
  }
</style>
</head>
<body>
  <div class="grid">
    <button id="btn-o" class="btn-o" type="button" aria-label="Original medicine" onclick="sendDecision('O')">O</button>
    <button id="btn-c" type="button" aria-label="Counterfeit medicine" onclick="sendDecision('C')">C</button>
  </div>
  <div class="legend">O = Original · C = Counterfeit</div>
<script>
async function sendDecision(choice) {
  const btn = document.getElementById(choice === 'O' ? 'btn-o' : 'btn-c');
  if (btn) {
    btn.classList.add('sent');
    setTimeout(() => btn.classList.remove('sent'), 180);
  }
  try {
    await fetch('/api/decision', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ decision: choice })
    });
  } catch (e) {
    console.error(e);
  }
}

document.addEventListener('keydown', (e) => {
  const key = (e.key || '').toUpperCase();
  if (!e.repeat && (key === 'O' || key === 'C')) {
    sendDecision(key);
  }
});
</script>
</body>
</html>
"""


class DashboardState:
    """Thread-safe coordinator between MedCheck Pi scanner and HTTP dashboard."""

    def __init__(self, sensor_provider: Optional[Callable[[], Dict[str, Any]]] = None) -> None:
        self._lock = threading.Lock()
        self._decision_event = threading.Event()
        self._sensor_provider = sensor_provider
        self._state = "IDLE"          # IDLE | WAITING | DECIDED
        self._scan_token: Optional[str] = None
        self._pending_decision: Optional[str] = None
        self._last_decision: Optional[str] = None
        self._last_verdict: str = ""
        self._ocr_data: Dict[str, Any] = {}
        self._cancelled = False

    def begin_scan_wait(self) -> str:
        """Mark scanner as waiting for O/C decision and return a unique scan token."""
        with self._lock:
            token = uuid.uuid4().hex[:12]
            self._scan_token = token
            self._pending_decision = None
            self._state = "WAITING"
            self._cancelled = False
            self._decision_event.clear()
            return token

    def wait_for_decision(self, scan_token: str, timeout: Optional[float] = None) -> Optional[str]:
        """Block until the dashboard sends 'O' or 'C' for this scan token."""
        while True:
            triggered = self._decision_event.wait(timeout=0.25 if timeout is None else min(0.25, timeout))
            with self._lock:
                if self._cancelled or self._scan_token != scan_token:
                    return None
                if self._pending_decision in ("O", "C"):
                    return self._pending_decision
            if timeout is not None and not triggered:
                timeout -= 0.25
                if timeout <= 0:
                    return None

    def submit_decision(self, decision: str) -> Dict[str, Any]:
        """Record an 'O' or 'C' button press from the network dashboard."""
        norm = (decision or "").strip().upper()
        if norm in ("ORIGINAL", "GENUINE"):
            norm = "O"
        elif norm in ("COUNTERFEIT", "FAKE"):
            norm = "C"
        if norm not in ("O", "C"):
            return {"ok": False, "error": "Decision must be 'O' or 'C'"}

        with self._lock:
            self._pending_decision = norm
            self._last_decision = norm
            self._state = "DECIDED"
            self._decision_event.set()
            return {"ok": True, "decision": norm, "timestamp": datetime.now().isoformat()}

    def set_ocr_preview(self, ocr_data: Dict[str, Any]) -> None:
        with self._lock:
            self._ocr_data = dict(ocr_data or {})

    def update_scan_result(self, result: Dict[str, Any]) -> None:
        with self._lock:
            self._last_verdict = str(result.get("overall_verdict", ""))
            ocr = result.get("pillars", {}).get("typography_ocr")
            if isinstance(ocr, dict):
                self._ocr_data = dict(ocr)
            if self._state == "DECIDED":
                self._state = "IDLE"

    def cancel_wait(self) -> None:
        with self._lock:
            self._cancelled = True
            self._state = "IDLE"
            self._decision_event.set()

    def snapshot(self) -> Dict[str, Any]:
        sensors: Dict[str, Any] = {}
        if self._sensor_provider is not None:
            try:
                sensors = self._sensor_provider()
            except Exception:
                sensors = {}
        with self._lock:
            return {
                "state": self._state,
                "scan_token": self._scan_token,
                "last_decision": self._last_decision,
                "last_verdict": self._last_verdict,
                "sensors": sensors,
                "ocr": self._ocr_data,
            }


def _make_handler(state: DashboardState):
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send_json(self, payload: Dict[str, Any], status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body = _DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/status":
                self._send_json(state.snapshot())
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/decision":
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json({"ok": False, "error": "Invalid JSON"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = state.submit_decision(str(data.get("decision", "")))
                code = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                self._send_json(res, status=code)
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    return DashboardHandler


class NetworkDashboardServer:
    """Background HTTP server hosting the O/C network control dashboard."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 8080,
        sensor_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.state = DashboardState(sensor_provider=sensor_provider)
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> int:
        if self._server is not None:
            return self.port
        handler_cls = _make_handler(self.state)
        last_err: Optional[Exception] = None
        for offset in range(10):
            try:
                srv = ThreadingHTTPServer((self.host, self.port + offset), handler_cls)
                srv.daemon_threads = True
                self.port = self.port + offset
                self._server = srv
                break
            except OSError as exc:
                last_err = exc
        if self._server is None:
            raise RuntimeError(f"Could not bind dashboard server: {last_err}")

        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        logger.info("Network Dashboard listening on http://%s:%s", get_local_ip(), self.port)
        return self.port

    @property
    def url(self) -> str:
        return f"http://{get_local_ip()}:{self.port}"

    def stop(self) -> None:
        self.state.cancel_wait()
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None