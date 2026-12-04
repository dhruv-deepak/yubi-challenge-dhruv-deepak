from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.calendars import BusinessDayConvention as BDC
from bondengine.calendars import Calendar, add_months, get_calendar, is_month_end
from bondengine.schedule import generate_schedule

D = date
IN = get_calendar("IN")
WK = get_calendar("WEEKENDS")


def test_add_months_clamps_and_eom():
    assert add_months(D(2026, 1, 31), 1) == D(2026, 2, 28)
    assert add_months(D(2024, 1, 31), 1) == D(2024, 2, 29)
    assert add_months(D(2026, 2, 28), 1) == D(2026, 3, 28)
    assert add_months(D(2026, 2, 28), 1, eom=True) == D(2026, 3, 31)
    assert add_months(D(2026, 3, 31), -1, eom=True) == D(2026, 2, 28)
    assert add_months(D(2026, 11, 15), 3) == D(2027, 2, 15)
    assert add_months(D(2026, 1, 15), -13) == D(2024, 12, 15)


def test_business_day_conventions():
    sat = D(2026, 1, 31)  # Saturday, month end
    assert WK.adjust(sat, BDC.FOLLOWING) == D(2026, 2, 2)
    assert WK.adjust(sat, BDC.MODIFIED_FOLLOWING) == D(2026, 1, 30)
    assert WK.adjust(sat, BDC.PRECEDING) == D(2026, 1, 30)
    assert WK.adjust(D(2026, 8, 1), BDC.MODIFIED_PRECEDING) == D(2026, 8, 3)
    assert WK.adjust(sat, BDC.UNADJUSTED) == sat
    # India: Independence Day (fixed rule, any year) and Republic Day
    assert not IN.is_business_day(D(2031, 8, 15))
    assert IN.adjust(D(2027, 1, 26), BDC.FOLLOWING) == D(2027, 1, 27)
    # Friday trade, T+1 -> Monday
    assert IN.add_business_days(D(2026, 12, 4), 1) == D(2026, 12, 7)
    assert IN.with_holidays([D(2026, 12, 7)]).add_business_days(D(2026, 12, 4), 1) == D(2026, 12, 8)


def test_calendar_rejects_all_weekend():
    with pytest.raises(ValueError):
        Calendar("BAD", weekend=frozenset(range(7)))
    with pytest.raises(ValueError):
        get_calendar("XX")


def _check_schedule_invariants(periods, issue, maturity, cal, bdc):
    assert periods[0].start == issue
    assert periods[-1].end == maturity
    for a, b in zip(periods, periods[1:]):
        assert a.end == b.start  # contiguous, no gaps or overlaps
    for p in periods:
        assert p.start < p.end
        assert p.pay_date == cal.adjust(p.end, bdc)
        if bdc is not BDC.UNADJUSTED:
            assert cal.is_business_day(p.pay_date)
        ns = p.notionals
        assert ns[0][0] <= p.start and ns[-1][1] >= p.end  # notionals cover the period
        for x, y in zip(ns, ns[1:]):
            assert x[1] == y[0]


@given(
    st.dates(D(2000, 1, 1), D(2060, 1, 1)),
    st.integers(1, 365 * 40),
    st.sampled_from([1, 2, 4, 12]),
    st.booleans(),
    st.booleans(),
    st.sampled_from(list(BDC)),
)
def test_schedule_invariants(issue, days, freq, eom, long_stub, bdc):
    maturity = issue + timedelta(days=days)
    periods = generate_schedule(issue, maturity, freq, calendar=IN, bdc=bdc, eom=eom, long_first_stub=long_stub)
    _check_schedule_invariants(periods, issue, maturity, IN, bdc)
    assert all(p.is_regular for p in periods[1:])  # only the first period may be a stub
    if long_stub and len(periods) > 1 and not periods[0].is_regular:
        assert len(periods[0].notionals) == 2


@given(st.dates(D(2000, 1, 1), D(2060, 1, 1)), st.integers(30, 365 * 30), st.sampled_from([1, 2, 4, 12]))
def test_forward_schedule_with_first_coupon(issue, days, freq):
    maturity = issue + timedelta(days=days)
    first = issue + timedelta(days=min(days, 20 + days // 7))
    periods = generate_schedule(issue, maturity, freq, calendar=WK, bdc=BDC.FOLLOWING, first_coupon=first)
    _check_schedule_invariants(periods, issue, maturity, WK, BDC.FOLLOWING)
    assert periods[0].end == first
    assert all(p.is_regular for p in periods[1:-1])


def test_eom_rule_prevents_day_drift():
    # A 31st anchor must not drift to the 28th after February (iterated add_months would).
    periods = generate_schedule(D(2025, 1, 31), D(2030, 1, 31), 4, calendar=WK, bdc=BDC.UNADJUSTED, eom=True)
    assert all(is_month_end(p.end) for p in periods)
    assert [p.end.month for p in periods[:4]] == [4, 7, 10, 1]
    no_eom = generate_schedule(D(2025, 8, 31), D(2027, 8, 31), 4, calendar=WK, bdc=BDC.UNADJUSTED)
    # clamped per date but always re-anchored at maturity, so the 31st comes back
    assert [p.end.day for p in no_eom] == [30, 28, 31, 31, 30, 28, 31, 31]


def test_stub_types():
    short = generate_schedule(D(2026, 7, 1), D(2032, 5, 25), 2, calendar=WK, bdc=BDC.UNADJUSTED)
    assert short[0].end == D(2026, 11, 25) and len(short[0].notionals) == 1 and not short[0].is_regular
    long = generate_schedule(D(2026, 7, 1), D(2032, 5, 25), 2, calendar=WK, bdc=BDC.UNADJUSTED, long_first_stub=True)
    assert long[0].end == D(2027, 5, 25) and len(long[0].notionals) == 2
    assert len(long) == len(short) - 1


def test_zero_coupon_and_bad_inputs():
    (p,) = generate_schedule(D(2026, 1, 1), D(2027, 1, 1), 0, calendar=WK, bdc=BDC.FOLLOWING)
    assert (p.start, p.end) == (D(2026, 1, 1), D(2027, 1, 1))
    with pytest.raises(ValueError):
        generate_schedule(D(2026, 1, 1), D(2026, 1, 1), 2, calendar=WK, bdc=BDC.FOLLOWING)
    with pytest.raises(ValueError):
        generate_schedule(D(2026, 1, 1), D(2027, 1, 1), 5, calendar=WK, bdc=BDC.FOLLOWING)
    with pytest.raises(ValueError):
        generate_schedule(D(2026, 1, 1), D(2027, 1, 1), 2, calendar=WK, bdc=BDC.FOLLOWING, first_coupon=D(2028, 1, 1))
