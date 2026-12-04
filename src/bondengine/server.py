"""HTTP API and web dashboard (stdlib only, no extra dependencies).

GET  /                 web dashboard (static files in ``bondengine/web``)
GET  /api/report       end-to-end pipeline report for the data directory (computed once)
GET  /api/term-sheets  term sheets of the data directory (pricer presets)
POST /api/price        {"bond": {...}, "settle": "2026-12-07", "yield_pct": 7.1}
POST /api/yield        {"bond": {...}, "settle": "2026-12-07", "clean": 101.25}
                       -> analytics + discounted cash-flow table + price/yield curve
POST /api/bench        {"size": 5000}  throughput benchmark (one at a time, size <= 20000)
GET  /health
POST /price, /yield    analytics only (compact API)
"""

from __future__ import annotations

import json
import math
import threading
from datetime import date
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .bond import Bond, parse_date
from .cashflows import _current_index, _in_ex_period, cashflows, compile_flows
from .marketdata import load_holidays
from .pricing import SolverError, analytics, dirty_price, yield_from_price

MAX_BODY = 1 << 20
MAX_BENCH = 20000
WEB_DIR = Path(__file__).parent / "web"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
_ERRORS = (KeyError, TypeError, ValueError, SolverError, ZeroDivisionError, OverflowError)


def _solve(bond: Bond, settle: date, body: dict, path: str) -> float:
    if path.endswith("/price"):
        y = float(body["yield_pct"]) / 100
        if not math.isfinite(y):
            raise ValueError("yield must be finite")
        return y
    return yield_from_price(bond, settle, float(body["clean"]))


def handle(path: str, body: dict, holidays: tuple[date, ...] = ()) -> tuple[int, dict]:
    """Compact API: analytics for one bond."""
    if path not in ("/price", "/yield"):
        return 404, {"error": "not found"}
    try:
        bond = Bond.from_dict(body["bond"], holidays)
        settle = parse_date(body["settle"])
        return 200, analytics(bond, settle, _solve(bond, settle, body, path)).as_dict()
    except _ERRORS as exc:
        return 400, {"error": f"{type(exc).__name__}: {exc}"}


def cash_flow_table(bond: Bond, settle: date, y: float) -> list[dict]:
    """Future flows per 100 outstanding, split into coupon / principal, with discounting.

    Mirrors ``compile_flows`` (same flows, same exponents), so the PVs sum to the dirty price.
    """
    c = compile_flows(bond, settle)
    flows = cashflows(bond)
    idx = _current_index(flows, settle)
    scale = Fraction(100) / flows[idx].outstanding
    if bond.frequency == 0:
        parts = [(Fraction(0), c.amounts[0])]
    else:
        ex = _in_ex_period(bond, flows[idx], settle)
        parts = []
        for j in range(idx, len(flows)):
            coupon = Fraction(0) if (j == idx and ex) else flows[j].coupon
            if coupon + flows[j].principal:
                parts.append((coupon * scale, flows[j].principal * scale))
    assert len(parts) == len(c.amounts)
    base = 1 + y / c.m
    rows = []
    for (cpn, prin), d, e in zip(parts, c.pay_dates, c.exponents_f):
        df = base ** (-e)
        amount = float(cpn + prin)
        rows.append({
            "pay_date": d.isoformat(),
            "coupon": float(cpn),
            "principal": float(prin),
            "amount": amount,
            "periods": e,
            "discount_factor": df,
            "pv": amount * df,
        })
    return rows


def price_yield_curve(bond: Bond, settle: date, y: float, half_width: float = 0.03, n: int = 61) -> list[dict]:
    c = compile_flows(bond, settle)
    lo = max(y - half_width, -0.9 * c.m)  # stay clear of the y = -m singularity
    hi = lo + 2 * half_width
    pts = []
    for i in range(n):
        yy = lo + (hi - lo) * i / (n - 1)
        pts.append({"yield": yy, "dirty": dirty_price(c, yy)})
    return pts


def price_detail(path: str, body: dict, holidays: tuple[date, ...] = ()) -> tuple[int, dict]:
    """Dashboard API: analytics + cash-flow table + price/yield curve."""
    try:
        bond = Bond.from_dict(body["bond"], holidays)
        settle = parse_date(body["settle"])
        y = _solve(bond, settle, body, path)
        a = analytics(bond, settle, y).as_dict()
        a.update(
            yield_frequency=bond.yield_frequency,
            day_count=bond.day_count.value,
            frequency=bond.frequency,
            maturity=bond.maturity.isoformat(),
            cash_flows=cash_flow_table(bond, settle, y),
            price_yield=price_yield_curve(bond, settle, y),
        )
        return 200, a
    except _ERRORS as exc:
        return 400, {"error": f"{type(exc).__name__}: {exc}"}


class App:
    """State shared by the request handlers: the data directory and its (lazily built) report."""

    def __init__(self, data_dir: Path | str = "data/sample") -> None:
        self.data_dir = Path(data_dir)
        hol = self.data_dir / "holidays.json"
        self.holidays = load_holidays(hol) if hol.exists() else ()
        self._report: dict | None = None
        self._report_lock = threading.Lock()
        self._bench_lock = threading.Lock()

    def report(self) -> dict:
        with self._report_lock:
            if self._report is None:
                from .pipeline import run_pipeline

                self._report = run_pipeline(self.data_dir)
            return self._report

    def term_sheets(self) -> dict:
        cfg = json.loads((self.data_dir / "config.json").read_text())
        sheets = json.loads((self.data_dir / "term_sheets.json").read_text())
        return {"settlement_date": self.report()["settlement_date"], "trade_date": cfg["trade_date"], "term_sheets": sheets}

    def bench(self, body: dict) -> tuple[int, dict]:
        try:
            size = int(body.get("size", 5000))
        except (TypeError, ValueError):
            return 400, {"error": "size must be an integer"}
        if not 100 <= size <= MAX_BENCH:
            return 400, {"error": f"size must be between 100 and {MAX_BENCH}"}
        if not self._bench_lock.acquire(blocking=False):
            return 409, {"error": "a benchmark is already running"}
        try:
            from .benchmark import run_benchmark

            return 200, run_benchmark(size)
        finally:
            self._bench_lock.release()

    def get(self, path: str) -> tuple[int, str, bytes]:
        path = path.split("?", 1)[0]
        if path in STATIC:
            name, ctype = STATIC[path]
            return 200, ctype, (WEB_DIR / name).read_bytes()
        if path == "/health":
            return _json(200, {"status": "ok"})
        if path == "/api/report":
            return _json(200, self.report())
        if path == "/api/term-sheets":
            return _json(200, self.term_sheets())
        return _json(404, {"error": "not found"})

    def post(self, path: str, body: dict) -> tuple[int, str, bytes]:
        if path in ("/price", "/yield"):
            return _json(*handle(path, body, self.holidays))
        if path in ("/api/price", "/api/yield"):
            return _json(*price_detail(path, body, self.holidays))
        if path == "/api/bench":
            return _json(*self.bench(body))
        return _json(404, {"error": "not found"})


def _finite(x):
    """JSON has no NaN/Infinity: send them as null rather than emitting invalid JSON."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_finite(v) for v in x]
    return x


def _json(code: int, payload: dict) -> tuple[int, str, bytes]:
    return code, "application/json", json.dumps(_finite(payload), allow_nan=False, default=str).encode()


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "bondengine"

        def _send(self, code: int, ctype: str, data: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            try:
                self._send(*app.get(self.path))
            except Exception as exc:  # pragma: no cover - surfaced to the client, not swallowed
                self._send(*_json(500, {"error": f"{type(exc).__name__}: {exc}"}))

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._send(*_json(413, {"error": "body too large"}))
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                self._send(*_json(400, {"error": "invalid JSON object"}))
                return
            try:
                self._send(*app.post(self.path, body))
            except Exception as exc:  # pragma: no cover
                self._send(*_json(500, {"error": f"{type(exc).__name__}: {exc}"}))

        def log_message(self, fmt: str, *args) -> None:  # quieter console
            if not str(args[1] if len(args) > 1 else "").startswith("2"):
                super().log_message(fmt, *args)

    return Handler


def serve(host: str = "127.0.0.1", port: int = 8080, data_dir: Path | str = "data/sample") -> None:  # pragma: no cover
    app = App(data_dir)
    app.report()  # build the report up front: fail fast on bad data, fast first page load
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    shown = "localhost" if host in ("0.0.0.0", "::") else host
    print(f"bondengine dashboard on http://{shown}:{port}  (API: /api/report, /api/price, /api/yield, /api/bench)")
    httpd.serve_forever()
