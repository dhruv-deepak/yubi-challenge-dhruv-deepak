import math
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from bondengine.bond import Bond
from bondengine.calendars import BusinessDayConvention, get_calendar
from bondengine.cashflows import compile_flows
from bondengine.daycount import DayCount
from bondengine.pricing import (
    SolverError,
    analytics,
    dirty_price,
    price_from_yield,
    yield_from_compiled,
    yield_from_price,
)
from bondengine.reference import dirty_price_ref

from conftest import SETTLE, bonds_at

D = date
WK = get_calendar("WEEKENDS")
yields = st.floats(min_value=-0.02, max_value=0.40, allow_nan=False)


def bullet(coupon="5", freq=2, dc=DayCount.THIRTY_360, issue=D(2026, 1, 15), years=10, **kw):
    return Bond("B", issue, issue.replace(year=issue.year + years), Fraction(coupon), freq, dc, calendar=WK, **kw)


# --- closed forms and textbook values ---------------------------------------------------------

def test_textbook_annuity_value():
    # 10y 5% semi-annual at 6% on a coupon date: 2.5 * a(20, 3%) + 100 * 1.03^-20
    clean, dirty, ai = price_from_yield(bullet(), D(2026, 1, 15), 0.06)
    expected = 2.5 * (1 - 1.03**-20) / 0.03 + 100 * 1.03**-20
    assert ai == 0 and clean == pytest.approx(expected, abs=1e-12)
    assert clean == pytest.approx(92.5612626, abs=1e-6)


@pytest.mark.parametrize("dc", [DayCount.THIRTY_360, DayCount.ACT_ACT_ICMA, DayCount.THIRTY_E_360])
@pytest.mark.parametrize("freq", [1, 2, 4, 12])
def test_par_bond_prices_at_par_on_coupon_dates(dc, freq):
    b = bullet(coupon="7.35", freq=freq, dc=dc)
    for settle in (b.issue_date, b.schedule[3].end, b.schedule[-2].end):
        clean, _, ai = price_from_yield(b, settle, 0.0735)
        assert ai == 0 and clean == pytest.approx(100.0, abs=1e-11)


def test_zero_coupon_closed_form():
    z = Bond("Z", D(2026, 1, 1), D(2031, 1, 1), Fraction(0), 0, DayCount.ACT_365F, calendar=WK, compounding=1)
    t = (D(2031, 1, 1) - SETTLE).days / 365
    clean, dirty, ai = price_from_yield(z, SETTLE, 0.08)
    assert ai == 0 and dirty == pytest.approx(100 / 1.08**t, rel=1e-14)


def test_dirty_price_drops_by_the_coupon_across_a_coupon_date():
    b = bullet(coupon="8")
    pay = b.schedule[4].end
    before = price_from_yield(b, pay - timedelta(days=1), 0.07)[1]
    after = price_from_yield(b, pay, 0.07)[1]
    # one day of carry at 7% on ~104 is ~0.019; the coupon (4.0) is paid away
    assert before - after == pytest.approx(4.0, abs=0.03)


# --- invariants over random term sheets (every convention) -------------------------------------

@given(bonds_at(), yields)
def test_price_yield_round_trip(bond, y):
    c = compile_flows(bond, SETTLE)
    p = dirty_price(c, y)
    assume(1e-6 < p < 1e7)
    assert yield_from_compiled(c, p) == pytest.approx(y, abs=1e-11)


@given(bonds_at(), yields, st.floats(1e-4, 0.05))
def test_price_strictly_decreasing_and_convex(bond, y, h):
    c = compile_flows(bond, SETTLE)
    lo, mid, hi = dirty_price(c, y - h), dirty_price(c, y), dirty_price(c, y + h)
    assert lo > mid > hi > 0
    assert lo + hi - 2 * mid >= -1e-9 * mid  # convexity (up to rounding)


@given(bonds_at(), yields)
def test_clean_dirty_accrued_identity_and_risk_signs(bond, y):
    a = analytics(bond, SETTLE, y)
    assert a.dirty == a.clean + a.accrued or abs(a.dirty - a.clean - a.accrued) <= 1e-12 * a.dirty
    assert a.macaulay > 0 and a.modified > 0 and a.convexity > 0 and a.dv01 > 0
    # Macaulay duration cannot exceed time to final cash flow
    c = compile_flows(bond, SETTLE)
    assert a.macaulay <= c.exponents_f[-1] / c.m + 1e-12


@given(bonds_at(), st.floats(0.0, 0.25))
def test_duration_and_convexity_match_finite_differences(bond, y):
    c = compile_flows(bond, SETTLE)
    a = analytics(bond, SETTLE, y)
    h = 1e-5
    up, dn = dirty_price(c, y + h), dirty_price(c, y - h)
    assert a.modified == pytest.approx(-(up - dn) / (2 * h * a.dirty), rel=1e-6)
    h = 1e-4  # larger step for the second difference keeps rounding noise down
    up, dn = dirty_price(c, y + h), dirty_price(c, y - h)
    assert a.convexity == pytest.approx((up + dn - 2 * a.dirty) / (h * h * a.dirty), rel=1e-3, abs=1e-6)
    assert a.yield_elasticity == pytest.approx(-a.modified * y)


@given(bonds_at(), st.floats(-0.01, 0.30))
def test_numerical_parity_with_50_digit_decimal_reference(bond, y):
    c = compile_flows(bond, SETTLE)
    fast = dirty_price(c, y)
    ref = dirty_price_ref(c, Decimal(y))
    assert abs(Decimal(fast) - ref) / ref < Decimal("1e-13")


@given(bonds_at(), yields)
def test_deterministic(bond, y):
    assert analytics(bond, SETTLE, y) == analytics(bond, SETTLE, y)


# --- edge and adversarial inputs ---------------------------------------------------------------

def test_extreme_but_valid_yields():
    b = bullet(years=30)
    c = compile_flows(b, SETTLE)
    for y in (-1.9, -0.5, -0.019, 0.0, 1e-12, 5.0, 50.0, 1e4):
        _, dirty, _ = price_from_yield(b, SETTLE, y)
        assert math.isfinite(dirty) and dirty > 0
        # at absurd yields the clean price goes negative, so round-trip on dirty
        assert yield_from_compiled(c, dirty) == pytest.approx(y, rel=1e-9, abs=1e-12)


def test_negative_yield_premium_and_deep_discount_prices():
    b = bullet(coupon="0.5", years=40)
    assert yield_from_price(b, SETTLE, 140.0) < 0
    assert yield_from_price(b, SETTLE, 0.5) > 0.1


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_prices_rejected(bad):
    with pytest.raises(ValueError):
        yield_from_price(bullet(), SETTLE, bad)


@pytest.mark.parametrize("bad", [-2.0, -2.5, float("nan"), float("inf")])
def test_invalid_yields_rejected(bad):
    with pytest.raises(ValueError):
        price_from_yield(bullet(), SETTLE, bad)  # y/m <= -1 is the compounding singularity


def test_one_day_to_maturity_and_settle_on_issue():
    b = bullet(years=1)
    clean, _, _ = price_from_yield(b, b.maturity - timedelta(days=1), 0.07)
    assert 99.9 < clean < 100.1
    assert yield_from_price(b, b.issue_date, 100.0) == pytest.approx(0.05, abs=1e-13)


def test_absurd_price_reports_solver_error_not_garbage():
    # a 1-day bond at 1e9 needs a yield below the compounding singularity in float range
    b = bullet(years=1)
    with pytest.raises(SolverError):
        yield_from_price(b, b.maturity - timedelta(days=1), 1e300)


def test_regression_far_from_root_newton():
    """Found by Hypothesis: price-space Newton needed >200 iterations for a 29y monthly
    bond at -1.5625% (far-from-root Newton on an exponential makes only linear progress).
    The log-space solver converges in a handful of steps."""
    b = Bond("RND0000068", D(2025, 9, 9), D(2054, 2, 25), Fraction(221, 25), 12, DayCount.THIRTY_360_US,
             calendar=get_calendar("IN"), bdc=BusinessDayConvention.MODIFIED_FOLLOWING)
    c = compile_flows(b, SETTLE)
    assert yield_from_compiled(c, dirty_price(c, -0.015625)) == pytest.approx(-0.015625, abs=1e-13)


@pytest.mark.parametrize("y", [-0.9, 1.0, 3.0, 11.0])
def test_regression_tolerance_below_one_ulp(y):
    """Found by stress run: with L = ln(1+y/m) near 1, a fixed 1e-16 tolerance on L is
    below one ulp, so convergence was never declared. Tolerance is now ulp-aware."""
    c = compile_flows(bullet(coupon="9", freq=1, years=25), SETTLE)
    assert yield_from_compiled(c, dirty_price(c, y)) == pytest.approx(y, rel=1e-12)
