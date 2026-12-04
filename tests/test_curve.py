import math
from datetime import date
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.bond import Bond
from bondengine.calendars import get_calendar
from bondengine.cashflows import compile_flows
from bondengine.curve import ZeroCurve, bootstrap, curve_dirty_price, z_spread
from bondengine.daycount import DayCount
from bondengine.pricing import SolverError, price_from_yield

from conftest import SETTLE, bonds_at

D = date
WK = get_calendar("WEEKENDS")


def ladder():
    out = [Bond("Z1", D(2026, 6, 1), D(2027, 6, 1), Fraction(0), 0, DayCount.ACT_365F, calendar=WK)]
    for i, (yrs, cpn) in enumerate([(2, "6.2"), (3, "6.4"), (5, "6.6"), (7, "6.9"), (10, "7.1"), (20, "7.3"), (30, "7.2")]):
        out.append(Bond(f"G{i}", D(2025, 3, 15), D(2025 + yrs + 1, 3, 15), Fraction(cpn), 2, DayCount.THIRTY_360, calendar=WK))
    return out


@given(st.lists(st.floats(-0.01, 0.15), min_size=8, max_size=8))
def test_bootstrap_recovers_generating_curve(forwards):
    """Arbitrage-free market generated from a random 'true' curve (piecewise-flat forwards,
    nodes at the instrument maturities): the bootstrap must reprice every instrument and
    recover the true zero rates exactly."""
    bonds = ladder()
    times = sorted((b.calendar.adjust(b.maturity, b.bdc) - SETTLE).days / 365.0 for b in bonds)
    acc, zeros, prev = 0.0, [], 0.0
    for t, f in zip(times, forwards):
        acc += f * (t - prev)
        zeros.append(acc / t)
        prev = t
    truth = ZeroCurve(SETTLE, tuple(times), tuple(zeros))
    quotes = [(b, curve_dirty_price(truth, b) - float(compile_flows(b, SETTLE).accrued)) for b in bonds]
    curve = bootstrap(SETTLE, quotes)
    assert curve.zeros == pytest.approx(truth.zeros, abs=1e-12)
    for b, clean in quotes:
        model = curve_dirty_price(curve, b) - float(compile_flows(b, SETTLE).accrued)
        assert model == pytest.approx(clean, abs=1e-9)
        assert z_spread(curve, b, clean) == pytest.approx(0.0, abs=1e-10)


def test_bootstrap_refuses_arbitrage_quotes():
    # Regression (found by Hypothesis): 0% yields to 20y then 6.25% at 30y. Coupons paid
    # before the 20y node alone exceed the 30y price, so no positive-DF curve exists.
    bonds = ladder()
    ys = [0.0] * 7 + [0.0625]
    quotes = [(b, price_from_yield(b, SETTLE, y)[0]) for b, y in zip(bonds, ys)]
    with pytest.raises(SolverError):
        bootstrap(SETTLE, quotes)


def test_discount_factors_positive_and_decreasing_for_positive_forwards():
    bonds = ladder()
    quotes = [(b, price_from_yield(b, SETTLE, 0.06 + 0.002 * i)[0]) for i, b in enumerate(bonds)]
    curve = bootstrap(SETTLE, quotes)
    ts = [0.01 * k for k in range(1, 6000)]
    dfs = [curve.df(t) for t in ts]
    assert all(0 < d <= 1 for d in dfs)
    assert all(b < a for a, b in zip(dfs, dfs[1:]))
    assert curve.df(0) == 1.0


def test_flat_curve_matches_yield_pricing():
    """On a flat continuously-compounded curve r, a zero's annual yield is exp(r) - 1."""
    r = 0.07
    curve = ZeroCurve(SETTLE, (1.0, 50.0), (r, r))
    z = Bond("Z", D(2026, 1, 1), D(2031, 12, 7), Fraction(0), 0, DayCount.ACT_365F, calendar=get_calendar("NONE"))
    t = (z.maturity - SETTLE).days / 365
    assert curve_dirty_price(curve, z) == pytest.approx(100 * math.exp(-r * t), rel=1e-14)
    assert price_from_yield(z, SETTLE, math.exp(r) - 1)[1] == pytest.approx(curve_dirty_price(curve, z), rel=1e-12)


@given(bonds_at(), st.floats(-0.02, 0.05))
def test_z_spread_round_trip(bond, s):
    curve = ZeroCurve(SETTLE, (0.5, 2.0, 5.0, 10.0, 30.0), (0.060, 0.063, 0.066, 0.070, 0.072))
    c = compile_flows(bond, SETTLE)
    clean = curve_dirty_price(curve, bond, s) - float(c.accrued)
    if clean + float(c.accrued) > 0:
        assert z_spread(curve, bond, clean) == pytest.approx(s, abs=1e-10)


def test_curve_validation():
    with pytest.raises(ValueError):
        ZeroCurve(SETTLE, (1.0, 1.0), (0.05, 0.06))
    with pytest.raises(ValueError):
        ZeroCurve(SETTLE, (), ())
    with pytest.raises(ValueError):
        bootstrap(SETTLE, [])
    b = ladder()[1]
    with pytest.raises(ValueError):
        bootstrap(SETTLE, [(b, 100.0), (b, 101.0)])  # duplicate maturity
