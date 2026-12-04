"""Regenerate data/sample/quotes.csv and bids.csv (seeded, reproducible).

Quotes: a Nelson-Siegel "true" sovereign curve plus a credit spread per bond,
rounded to 4 dp, with a bid/ask around the mid. A handful of deliberately
bad rows exercise the market-data validator.

Bids: investors with reservation yields drawn from a skewed distribution,
amounts in whole lots, arrival sequence shuffled.

Usage:  python scripts/make_sample_data.py
"""

from __future__ import annotations

import csv
import math
import random
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bondengine.calendars import get_calendar  # noqa: E402
from bondengine.cashflows import compile_flows  # noqa: E402
from bondengine.marketdata import load_holidays, load_term_sheets  # noqa: E402
from bondengine.bond import parse_date  # noqa: E402

DATA = ROOT / "data" / "sample"
SPREAD_BP = {
    "NCD-AAA-7.85-2029": 85, "NCD-AA-9.50-2028-M": 190, "NCD-A-10.25-2030-AMORT": 340,
    "NCD-AA-STEPUP-2031": 160, "ZCB-AA-2028": 150, "NCD-AA-8.75-2032-LSTUB": 175,
    "NCD-AAA-8.10-2027-A360": 70, "SDL-7.32-2036": 45,
}


def ns_zero(t: float) -> float:
    """Nelson-Siegel continuously-compounded zero rate."""
    b0, b1, b2, tau = 0.0735, -0.0135, -0.004, 2.5
    x = t / tau
    f = (1 - math.exp(-x)) / x
    return b0 + b1 * f + b2 * (f - math.exp(-x))


def main() -> None:
    rng = random.Random(2026)
    holidays = load_holidays(DATA / "holidays.json")
    bonds, meta = load_term_sheets(DATA / "term_sheets.json", holidays)
    settle = get_calendar("IN", holidays).add_business_days(parse_date("2026-12-04"), 1)
    rows = []
    for b in bonds:
        if b.id == "NCD-BBB-11.00-2029-ISDA":
            continue  # intentionally unquoted
        c = compile_flows(b, settle)
        s = SPREAD_BP.get(b.id, 0) / 1e4
        dirty = 0.0
        for a, d in zip(c.amounts_f, c.pay_dates):
            t = (d - settle).days / 365.0
            dirty += a * math.exp(-(ns_zero(t) + s) * t)
        mid = round(dirty - float(c.accrued) + rng.uniform(-0.01, 0.01), 4)
        half = 0.0125 if meta[b.id]["role"] == "benchmark" else 0.10
        rows.append({"id": b.id, "quote_date": "2026-12-04", "bid": f"{mid - half:.4f}", "ask": f"{mid + half:.4f}"})
    stale = (settle - timedelta(days=9)).isoformat()
    rows += [
        {"id": "GS-7.10-2034", "quote_date": "2026-12-03", "bid": "99.0000", "ask": "99.0500"},  # superseded
        {"id": "GS-9.99-2099", "quote_date": "2026-12-04", "bid": "100.0", "ask": "100.1"},  # unknown id
        {"id": "SDL-7.32-2036", "quote_date": stale, "bid": "100.0", "ask": "100.1"},  # stale
        {"id": "NCD-AAA-7.85-2029", "quote_date": "2026-12-04", "bid": "101.20", "ask": "100.90"},  # crossed
        {"id": "ZCB-AA-2028", "quote_date": "2026-12-04", "bid": "nan", "ask": "88.0"},  # non-finite
        {"id": "NCD-AA-9.50-2028-M", "quote_date": "2026-12-04", "bid": "12.00", "ask": "12.10"},  # fat finger
        {"id": "GS-6.40-2029", "quote_date": "2026-12-09", "bid": "99.5", "ask": "99.6"},  # future-dated
    ]
    with (DATA / "quotes.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "quote_date", "bid", "ask"])
        w.writeheader()
        w.writerows(rows)

    lot = 100_000
    bids = []
    for i in range(40):
        reservation = 7.55 + rng.gammavariate(2.0, 0.09)  # percent
        y = round(reservation * 100) / 100  # bids in whole basis points
        amount = rng.choice([2, 5, 5, 10, 10, 15, 25, 40, 60, 75]) * 10_000_000 // lot * lot
        bids.append({"bid_id": f"B{i + 1:03d}", "investor": f"INV{rng.randint(1, 30):02d}",
                     "yield_pct": f"{y:.2f}", "amount": amount, "seq": 0})
    order = list(range(len(bids)))
    rng.shuffle(order)
    for seq, i in enumerate(order, start=1):
        bids[i]["seq"] = seq
    with (DATA / "bids.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["bid_id", "investor", "yield_pct", "amount", "seq"])
        w.writeheader()
        w.writerows(bids)
    print(f"wrote {len(rows)} quotes and {len(bids)} bids to {DATA}")


if __name__ == "__main__":
    main()
