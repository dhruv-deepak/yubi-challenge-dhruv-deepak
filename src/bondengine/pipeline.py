"""End-to-end run on a data directory: ingest -> validate -> curve -> price -> book-build -> report."""

from __future__ import annotations

import csv
import json
import math
from fractions import Fraction
from pathlib import Path

from .bond import Bond, parse_date
from .calendars import get_calendar
from .cashflows import cashflows, compile_flows
from .curve import bootstrap, curve_dirty_price, z_spread
from .demand import Bid, clear_book, fit_elasticity, yield_to_clear
from .marketdata import load_holidays, load_quotes, load_term_sheets, validate_quotes
from .pricing import analytics_from_compiled, yield_from_compiled

__all__ = ["run_pipeline", "load_bids"]


def load_bids(path: Path) -> list[Bid]:
    with path.open(newline="") as fh:
        return [
            Bid(r["bid_id"], r["investor"], Fraction(r["yield_pct"]), int(r["amount"]), int(r["seq"]))
            for r in csv.DictReader(fh)
        ]


def _r(x: float, nd: int = 6) -> float:
    return round(x, nd) + 0.0 if math.isfinite(x) else x  # + 0.0 normalises -0.0


def run_pipeline(data_dir: Path) -> dict:
    cfg = json.loads((data_dir / "config.json").read_text())
    holidays = load_holidays(data_dir / "holidays.json")
    cal = get_calendar(cfg.get("calendar", "IN"), holidays)
    trade_date = parse_date(cfg["trade_date"])
    settle = cal.add_business_days(trade_date, int(cfg.get("settlement_days", 1)))

    bonds, meta = load_term_sheets(data_dir / "term_sheets.json", holidays)
    by_id = {b.id: b for b in bonds}
    quotes, rejects = validate_quotes(
        load_quotes(data_dir / "quotes.csv"), by_id, settle, as_of=trade_date, max_age_days=int(cfg.get("max_quote_age_days", 3))
    )

    # 1. Curve from validated benchmark quotes.
    bench = [(by_id[i], q.mid) for i, q in quotes.items() if meta[i]["role"] == "benchmark"]
    curve = bootstrap(settle, bench)
    curve_check = []
    for b, px in sorted(bench, key=lambda bp: bp[0].maturity):
        model_clean = curve_dirty_price(curve, b) - float(compile_flows(b, settle).accrued)
        curve_check.append({"id": b.id, "market_clean": px, "model_clean": _r(model_clean, 10), "error": model_clean - px})

    # 2. Price every quoted bond: yield, risk, z-spread.
    priced = []
    for bond_id in sorted(quotes):
        b, q = by_id[bond_id], quotes[bond_id]
        c = compile_flows(b, settle)
        y = yield_from_compiled(c, q.mid + float(c.accrued))
        a = analytics_from_compiled(c, y)
        row = {k: _r(v) if isinstance(v, float) else v for k, v in a.as_dict().items()}
        row.update(
            role=meta[bond_id]["role"],
            day_count=b.day_count.value,
            frequency=b.frequency,
            bid=q.bid,
            ask=q.ask,
            z_spread_bps=_r(z_spread(curve, b, q.mid) * 1e4, 3),
            next_cash_flows=[
                {"pay_date": d.isoformat(), "amount": _r(float(x), 6)} for d, x in list(zip(c.pay_dates, c.amounts))[:3]
            ],
        )
        priced.append(row)
    unquoted = sorted(set(by_id) - set(quotes))

    # 3. Primary issue: book build + price elasticity of demand.
    issue_cfg = cfg["new_issue"]
    bids = load_bids(data_dir / "bids.csv")
    book = clear_book(bids, int(issue_cfg["size"]), int(issue_cfg["lot"]), issue_cfg.get("tie_break", "pro_rata"))
    template = Bond.from_dict({**issue_cfg["term_sheet"], "coupon": str(book.cutoff_yield_pct)}, holidays)
    fit = fit_elasticity(bids, template, template.issue_date)
    greenshoe = float(issue_cfg.get("greenshoe_multiple", 1.5)) * int(issue_cfg["size"])
    y_greenshoe = yield_to_clear(fit, greenshoe, template, template.issue_date)
    first_cf = cashflows(template)[0]
    # Semi-elasticity per bp of yield: d ln Q / dy = eps * d ln P / dy = -eps * ModDur.
    mod_dur = analytics_from_compiled(compile_flows(template, template.issue_date), float(book.cutoff_yield_pct) / 100).modified
    per_bp = -fit.epsilon * mod_dur * 1e-4

    return {
        "trade_date": trade_date.isoformat(),
        "settlement_date": settle.isoformat(),
        "market_data": {
            "rows": len(load_quotes(data_dir / "quotes.csv")),
            "accepted": len(quotes),
            "rejected": [{"row": r.row, "id": r.bond_id, "reason": r.reason} for r in rejects],
            "unquoted_bonds": unquoted,
        },
        "curve": {
            "nodes": [
                {"t_years": _r(t), "zero_cc_pct": _r(z * 100, 6)} for t, z in zip(curve.times, curve.zeros)
            ],
            "repricing": curve_check,
            "max_abs_repricing_error": max(abs(c["error"]) for c in curve_check),
        },
        "bonds": priced,
        "new_issue": {
            "id": template.id,
            "size": book.issue_size,
            "total_demand": book.total_demand,
            "subscription_x": _r(book.subscription, 4),
            "cutoff_yield_pct": float(book.cutoff_yield_pct),
            "allocated": book.allocated,
            "allocations": {k: v for k, v in sorted(book.allocations.items()) if v},
            "first_coupon": {"date": first_cf.period.pay_date.isoformat(), "amount_per_100": _r(float(first_cf.coupon), 8)},
            "elasticity": {
                "epsilon": _r(fit.epsilon, 4),
                "stderr": _r(fit.stderr, 4),
                "r2": _r(fit.r2, 4),
                "points": fit.n,
                "demand_change_per_bp_pct": _r(per_bp * 100, 3),
                "interpretation": f"each 1 bp lower yield (higher price) cuts demand by ~{per_bp * 100:.1f}%",
            },
            "greenshoe": {"size": greenshoe, "yield_to_clear_pct": _r(y_greenshoe * 100, 4)},
            # Raw material for the dashboard's demand chart: the cumulative book and the fit.
            "fit_points": [
                {"yield_pct": _r(y, 4), "clean": _r(px), "demand": int(d), "fitted": _r(fit.demand_at_price(px), 0)}
                for y, px, d in fit.points
            ],
            "bids": [
                {"bid_id": b.bid_id, "investor": b.investor, "yield_pct": float(b.yield_pct),
                 "amount": b.amount, "allocated": book.allocations.get(b.bid_id, 0)}
                for b in sorted(bids, key=lambda b: (b.yield_pct, b.seq))
            ],
        },
    }

