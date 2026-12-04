import json

import pytest

from bondengine.cli import main
from bondengine.pipeline import run_pipeline
from bondengine.server import handle

from conftest import DATA


@pytest.fixture(scope="module")
def report():
    return run_pipeline(DATA)


def test_end_to_end_sample(report):
    md = report["market_data"]
    reasons = " | ".join(r["reason"] for r in md["rejected"])
    for expected in ("unknown", "stale", "crossed", "non-finite", "implausible", "future", "superseded"):
        assert expected in reasons
    assert md["unquoted_bonds"] == ["NCD-BBB-11.00-2029-ISDA"]
    assert report["curve"]["max_abs_repricing_error"] < 1e-9
    for b in report["bonds"]:
        assert abs(b["dirty"] - b["clean"] - b["accrued"]) < 1e-5  # rounded to 6dp in the report
        if b["role"] == "benchmark":
            assert abs(b["z_spread_bps"]) < 1e-3  # benchmarks sit on their own curve
        else:
            assert b["z_spread_bps"] > 0  # credit bonds price below the sovereign curve
    ni = report["new_issue"]
    assert ni["allocated"] == ni["size"] and ni["elasticity"]["epsilon"] < 0
    assert ni["greenshoe"]["yield_to_clear_pct"] > ni["cutoff_yield_pct"]  # more size needs more yield


def test_pipeline_is_deterministic(report):
    assert json.dumps(run_pipeline(DATA), sort_keys=True) == json.dumps(report, sort_keys=True)


def test_cli_run_exits_cleanly(tmp_path):
    assert main(["run", "--data", str(DATA), "--out", str(tmp_path), "--bench-size", "300"]) == 0
    saved = json.loads((tmp_path / "report.json").read_text())
    assert saved["benchmark"]["parity"]["max_rel_diff_scalar_vs_decimal50"] < 1e-12
    assert (tmp_path / "report.md").read_text(encoding="utf-8").startswith("# Bond Pricing Engine")


def test_cli_price(tmp_path, capsys):
    bond = {"id": "X", "issue_date": "2026-01-15", "maturity": "2036-01-15", "coupon": "5",
            "frequency": 2, "day_count": "30/360"}
    p = tmp_path / "bond.json"
    p.write_text(json.dumps(bond))
    assert main(["price", "--bond", str(p), "--settle", "2026-01-15", "--yield", "6"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["clean"] == pytest.approx(92.5612626, abs=1e-6)
    assert main(["price", "--bond", str(p), "--settle", "2026-01-15"]) == 2


def test_http_api_handler():
    bond = {"id": "X", "issue_date": "2026-01-15", "maturity": "2036-01-15", "coupon": "5",
            "frequency": 2, "day_count": "30/360"}
    code, body = handle("/price", {"bond": bond, "settle": "2026-01-15", "yield_pct": 5})
    assert code == 200 and body["clean"] == pytest.approx(100, abs=1e-11)
    code, body = handle("/yield", {"bond": bond, "settle": "2026-01-15", "clean": 100})
    assert code == 200 and body["yield"] == pytest.approx(0.05, abs=1e-13)
    assert handle("/yield", {"bond": bond, "settle": "2026-01-15", "clean": -3})[0] == 400
    assert handle("/price", {"bond": {**bond, "coupon": 5.0}, "settle": "2026-01-15", "yield_pct": 5})[0] == 400
    assert handle("/nope", {})[0] == 404
