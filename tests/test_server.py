"""Web dashboard / HTTP API: routing, invariants of the payloads, and failure handling."""

import json
import math
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from bondengine.server import App, make_handler

from conftest import DATA


@pytest.fixture(scope="module")
def app():
    return App(DATA)


@pytest.fixture(scope="module")
def sheets(app):
    return json.loads(app.get("/api/term-sheets")[2])


def _post(app, path, body):
    code, ctype, data = app.post(path, body)
    assert ctype == "application/json"
    return code, json.loads(data)


def test_static_assets_served(app):
    for path, marker in (("/", b"<!DOCTYPE html>"), ("/app.js", b"use strict"), ("/style.css", b"--series-1")):
        code, ctype, data = app.get(path)
        assert code == 200 and marker in data
    assert app.get("/../pyproject.toml")[0] == 404  # whitelist: no path traversal
    assert app.get("/web/app.js")[0] == 404


def test_report_endpoint_matches_pipeline(app):
    code, _, data = app.get("/api/report")
    r = json.loads(data)
    assert code == 200 and r["settlement_date"] == "2026-12-07"
    ni = r["new_issue"]
    assert sum(b["allocated"] for b in ni["bids"]) == ni["allocated"] == ni["size"]
    assert all(b["allocated"] == 0 for b in ni["bids"] if b["yield_pct"] > ni["cutoff_yield_pct"])
    demand = [p["demand"] for p in ni["fit_points"]]
    assert demand == sorted(demand)  # cumulative book is non-decreasing in yield


def test_every_term_sheet_prices_and_pvs_sum_to_dirty(app, sheets):
    settle = sheets["settlement_date"]
    for ts in sheets["term_sheets"]:
        code, a = _post(app, "/api/price", {"bond": ts, "settle": settle, "yield_pct": 7.25})
        assert code == 200, a
        flows = a["cash_flows"]
        assert flows and all(f["pay_date"] > settle for f in flows)
        assert math.isclose(sum(f["pv"] for f in flows), a["dirty"], rel_tol=1e-12)
        for f in flows:
            assert f["coupon"] >= 0 and f["principal"] >= 0
            assert math.isclose(f["coupon"] + f["principal"], f["amount"], rel_tol=1e-15)
        py = [p["dirty"] for p in a["price_yield"]]
        assert all(x > y for x, y in zip(py, py[1:]))  # strictly decreasing in yield
        assert all(py[i - 1] + py[i + 1] >= 2 * py[i] - 1e-9 for i in range(1, len(py) - 1))  # convex


def test_yield_endpoint_round_trips(app, sheets):
    settle = sheets["settlement_date"]
    ts = next(t for t in sheets["term_sheets"] if t["id"] == "NCD-A-10.25-2030-AMORT")
    _, priced = _post(app, "/api/price", {"bond": ts, "settle": settle, "yield_pct": 9.5})
    code, solved = _post(app, "/api/yield", {"bond": ts, "settle": settle, "clean": priced["clean"]})
    assert code == 200 and abs(solved["yield"] - 0.095) < 1e-12
    # Amortising bond: principal repaid after settlement is exactly the outstanding (per 100).
    assert math.isclose(sum(f["principal"] for f in solved["cash_flows"]), 100.0, rel_tol=1e-14)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"bond": {"id": "X"}, "settle": "2026-12-07", "yield_pct": 7},
        {"bond": {"id": "X", "issue_date": "2026-01-15", "maturity": "2036-01-15", "coupon": 5.0,
                  "frequency": 2, "day_count": "30/360"}, "settle": "2026-12-07", "yield_pct": 7},  # float coupon
        {"bond": {"id": "X", "issue_date": "2026-01-15", "maturity": "2036-01-15", "coupon": "5",
                  "frequency": 2, "day_count": "30/360"}, "settle": "2037-01-01", "yield_pct": 7},  # after maturity
        {"bond": {"id": "X", "issue_date": "2026-01-15", "maturity": "2036-01-15", "coupon": "5",
                  "frequency": 2, "day_count": "30/360"}, "settle": "2026-12-07", "yield_pct": "nan"},
        {"bond": {"id": "X", "issue_date": "2026-01-15", "maturity": "2036-01-15", "coupon": "5",
                  "frequency": 2, "day_count": "30/360"}, "settle": "2026-12-07", "clean": -500},
    ],
)
def test_bad_requests_are_400_not_500(app, body):
    for path in ("/api/price", "/api/yield", "/price", "/yield"):
        code, payload = _post(app, path, body)
        assert code == 400 and payload["error"]


def test_bench_size_is_bounded(app):
    assert _post(app, "/api/bench", {"size": 10**9})[0] == 400
    assert _post(app, "/api/bench", {"size": "many"})[0] == 400
    assert _post(app, "/api/unknown", {})[0] == 404


def test_http_round_trip():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(DATA)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/health") as res:
            assert json.load(res) == {"status": "ok"}
            assert res.headers["X-Content-Type-Options"] == "nosniff"
        req = urllib.request.Request(f"{base}/api/price", data=b"[1, 2]", method="POST")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        assert err.value.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
