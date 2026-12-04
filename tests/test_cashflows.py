from datetime import date, timedelta
from fractions import Fraction

import pytest
from hypothesis import given

from bondengine.bond import Bond, CouponStep, Redemption
from bondengine.calendars import get_calendar
from bondengine.cashflows import accrued_interest, cashflows, compile_flows
from bondengine.daycount import DayCount

from conftest import SETTLE, bonds_at

D = date
IN = get_calendar("IN")


def gsec(**kw):
    base = dict(id="GS", issue_date=D(2024, 4, 8), maturity=D(2034, 4, 8), coupon=Fraction("7.10"),
                frequency=2, day_count=DayCount.THIRTY_360, calendar=IN)
    base.update(kw)
    return Bond(**base)


@given(bonds_at())
def test_principal_is_conserved_exactly(bond):
    flows = cashflows(bond)
    assert sum(cf.principal for cf in flows) == bond.face  # exact rational equality
    outstanding = bond.face
    for cf in flows:
        assert cf.outstanding == outstanding and cf.coupon >= 0 and cf.principal >= 0
        outstanding -= cf.principal
    assert outstanding == 0


@given(bonds_at())
def test_accrued_bounds(bond):
    flows = cashflows(bond)
    cf = next(c for c in flows if c.period.start <= SETTLE < c.period.end)
    ai = accrued_interest(bond, SETTLE)
    if bond.ex_coupon_days and SETTLE >= cf.period.end - timedelta(days=bond.ex_coupon_days):
        assert -cf.coupon <= ai <= 0
    else:
        assert 0 <= ai <= cf.coupon


@given(bonds_at())
def test_compiled_flows_well_formed(bond):
    c = compile_flows(bond, SETTLE)
    assert len(c.amounts) >= 1
    assert all(a > 0 for a in c.amounts)
    assert all(e > 0 for e in c.exponents)  # every flow is strictly in the future
    assert list(c.exponents) == sorted(c.exponents) and len(set(c.exponents)) == len(c.exponents)


def test_regular_coupons_are_exact():
    for dc in (DayCount.THIRTY_360, DayCount.THIRTY_E_360, DayCount.ACT_ACT_ICMA):
        flows = cashflows(gsec(day_count=dc))
        assert all(cf.coupon == Fraction("3.55") for cf in flows)  # 7.10 / 2, no rounding anywhere


def test_accrued_examples():
    b = gsec()
    # 30/360: 2026-10-08 -> 2026-12-07 is 30*2 + (7 - 8) = 59 days
    assert accrued_interest(b, D(2026, 12, 7)) == Fraction("7.10") * 59 / 360


def test_accrued_zero_on_coupon_date_and_full_before():
    b = gsec()
    assert accrued_interest(b, D(2026, 10, 8)) == 0
    assert accrued_interest(b, D(2026, 10, 7)) == Fraction("7.10") * 179 / 360


def test_ex_coupon_window_negative_accrued():
    b = gsec(ex_coupon_days=15)
    # coupon date 2027-04-08, window starts 2027-03-24
    assert accrued_interest(b, D(2027, 3, 23)) > 0
    ai = accrued_interest(b, D(2027, 3, 24))
    assert ai == -Fraction("7.10") * 14 / 360
    c = compile_flows(b, D(2027, 3, 24))
    c_cum = compile_flows(gsec(), D(2027, 3, 24))
    assert len(c.amounts) == len(c_cum.amounts) - 1  # the imminent coupon belongs to the seller


def test_amortising_and_step_up():
    b = Bond("AM", D(2025, 1, 31), D(2030, 1, 31), Fraction("10.25"), 4, DayCount.ACT_ACT_ICMA, calendar=IN, eom=True,
             redemptions=tuple(Redemption(D(y, 1, 31), Fraction(25)) for y in (2027, 2028, 2029, 2030)))
    flows = cashflows(b)
    after = [cf for cf in flows if cf.period.start >= D(2027, 1, 31)][0]
    assert after.outstanding == 75 and after.coupon == Fraction(75) * Fraction("10.25") / 100 / 4
    c = compile_flows(b, D(2027, 3, 1))  # quoted per 100 of *outstanding* face (75 left)
    future = [cf for cf in flows if cf.period.end > D(2027, 3, 1)]
    assert sum(c.amounts) == sum(cf.total for cf in future) * Fraction(100, 75)
    assert sum(cf.principal for cf in future) * Fraction(100, 75) == 100

    s = gsec(coupon_steps=(CouponStep(D(2027, 4, 8), Fraction("8.00")),))
    rates = {cf.period.start: cf.rate for cf in cashflows(s)}
    assert rates[D(2026, 10, 8)] == Fraction("7.10") and rates[D(2027, 4, 8)] == Fraction(8)


def test_settlement_bounds():
    b = gsec()
    with pytest.raises(ValueError):
        accrued_interest(b, D(2024, 4, 7))
    with pytest.raises(ValueError):
        compile_flows(b, D(2034, 4, 8))
    accrued_interest(b, D(2024, 4, 8))  # settle on issue date is fine
    compile_flows(b, D(2034, 4, 7))  # one day before maturity is fine


@pytest.mark.parametrize(
    "kw",
    [
        dict(maturity=D(2024, 4, 8)),
        dict(coupon=Fraction(-1)),
        dict(frequency=5),
        dict(frequency=0),  # zero frequency with a coupon
        dict(redemptions=(Redemption(D(2034, 4, 8), Fraction(99)),)),
        dict(redemptions=(Redemption(D(2030, 1, 1), Fraction(50)), Redemption(D(2034, 4, 8), Fraction(50)))),
        dict(redemptions=(Redemption(D(2033, 4, 8), Fraction(100)),)),
        dict(coupon_steps=(CouponStep(D(2027, 1, 1), Fraction(-1)),)),
        dict(face=Fraction(0)),
        dict(id=""),
    ],
)
def test_term_sheet_validation(kw):
    with pytest.raises(ValueError):
        gsec(**kw)


def test_from_dict_rejects_floats_and_unknown_fields():
    good = {"id": "X", "issue_date": "2026-01-01", "maturity": "2030-01-01", "coupon": "7.5",
            "frequency": 2, "day_count": "30/360"}
    Bond.from_dict(good)
    with pytest.raises(TypeError):
        Bond.from_dict({**good, "coupon": 7.5})
    with pytest.raises(ValueError):
        Bond.from_dict({**good, "cupon": "7.5"})
