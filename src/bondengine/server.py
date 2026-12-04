"""Minimal JSON-over-HTTP API (stdlib only, no extra dependencies).

POST /price   {"bond": {...term sheet...}, "settle": "2026-12-07", "yield_pct": 7.1}
POST /yield   {"bond": {...}, "settle": "2026-12-07", "clean": 101.25}
GET  /health
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .bond import Bond, parse_date
from .pricing import SolverError, analytics, yield_from_price

MAX_BODY = 1 << 20


def handle(path: str, body: dict) -> tuple[int, dict]:
    if path not in ("/price", "/yield"):
        return 404, {"error": "not found"}
    try:
        bond = Bond.from_dict(body["bond"])
        settle = parse_date(body["settle"])
        if path == "/price":
            y = float(body["yield_pct"]) / 100
        else:
            y = yield_from_price(bond, settle, float(body["clean"]))
        return 200, analytics(bond, settle, y).as_dict()
    except (KeyError, TypeError, ValueError, SolverError) as exc:
        return 400, {"error": f"{type(exc).__name__}: {exc}"}


class _Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        self._send(200, {"status": "ok"}) if self.path == "/health" else self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._send(413, {"error": "body too large"})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid JSON"})
            return
        self._send(*handle(self.path, body))


def serve(host: str = "127.0.0.1", port: int = 8080) -> None:  # pragma: no cover
    httpd = ThreadingHTTPServer((host, port), _Handler)
    print(f"bondengine API on http://{host}:{port}  (POST /price, POST /yield, GET /health)")
    httpd.serve_forever()
