from datetime import date, timedelta
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.daycount import DayCount, days_30_360, icma_fraction, year_fraction

D = date
dates = st.dates(min_value=D(1990, 1, 1), max_value=D(2090, 12, 31))


@pytest.mark.parametrize(
    "d1,d2,conv,expected",
    [
        # ISDA 2006 / OpenGamma reference cases
        (D(2007, 12, 28), D(2008, 2, 28), DayCount.ACT_ACT_ISDA, Fraction(4, 365) + Fraction(58, 366)),
        (D(2007, 12, 28), D(2008, 2, 29), DayCount.ACT_ACT_ISDA, Fraction(4, 365) + Fraction(59, 366)),
        (D(2007, 10, 31), D(2008, 11, 30), DayCount.ACT_ACT_ISDA, Fraction(62, 365) + Fraction(334, 366)),
        (D(2008, 2, 1), D(2009, 5, 31), DayCount.ACT_ACT_ISDA, Fraction(335, 366) + Fraction(150, 365)),
        (D(2024, 1, 1), D(2024, 7, 1), DayCount.ACT_360, Fraction(182, 360)),
        (D(2023, 1, 1), D(2024, 1, 1), DayCount.ACT_365F, Fraction(1)),
        (D(2024, 1, 1), D(2025, 1, 1), DayCount.ACT_365F, Fraction(366, 365)),
    ],
)
def test_reference_values(d1, d2, conv, expected):
    assert year_fraction(d1, d2, conv) == expected


@pytest.mark.parametrize(
    "d1,d2,bond_basis,us,euro",
    [
        (D(2007, 1, 15), D(2007, 1, 30), 15, 15, 15),
        (D(2007, 1, 15), D(2007, 2, 15), 30, 30, 30),
        (D(2007, 1, 15), D(2007, 7, 15), 180, 180, 180),
        (D(2007, 9, 30), D(2008, 3, 31), 180, 180, 180),
        (D(2007, 9, 30), D(2007, 10, 31), 30, 30, 30),
        (D(2007, 9, 30), D(2008, 9, 30), 360, 360, 360),
        (D(2007, 1, 31), D(2007, 2, 28), 28, 28, 28),
        (D(2007, 2, 28), D(2007, 3, 31), 33, 30, 32),  # Feb EOM rules differ
        (D(2006, 8, 31), D(2007, 2, 28), 178, 178, 178),
        (D(2007, 2, 28), D(2007, 8, 31), 183, 180, 182),
        (D(2007, 2, 28), D(2008, 2, 29), 361, 360, 361),
        (D(2008, 2, 29), D(2009, 2, 28), 359, 360, 359),
        (D(2007, 1, 30), D(2007, 3, 31), 60, 60, 60),
    ],
)
def test_30_360_family(d1, d2, bond_basis, us, euro):
    assert days_30_360(d1, d2, DayCount.THIRTY_360) == bond_basis
    assert days_30_360(d1, d2, DayCount.THIRTY_360_US) == us
    assert days_30_360(d1, d2, DayCount.THIRTY_E_360) == euro


@given(dates, dates, dates)
def test_actual_conventions_are_additive(a, b, c):
    a, b, c = sorted((a, b, c))
    for conv in (DayCount.ACT_360, DayCount.ACT_365F, DayCount.ACT_ACT_ISDA):
        assert year_fraction(a, b, conv) + year_fraction(b, c, conv) == year_fraction(a, c, conv)


@given(dates, st.integers(0, 20000))
def test_non_negative_and_zero_on_same_day(d, n):
    e = d + timedelta(days=n)
    for conv in DayCount:
        if conv is DayCount.ACT_ACT_ICMA:
            continue
        yf = year_fraction(d, e, conv)
        assert yf >= 0  # 30/360 may legitimately give 0 for e.g. the 30th -> 31st
        if n == 0:
            assert yf == 0
        elif conv in (DayCount.ACT_360, DayCount.ACT_365F, DayCount.ACT_ACT_ISDA):
            assert yf > 0


def test_icma_regular_and_stubs():
    reg = (D(2026, 1, 15), D(2026, 7, 15))
    assert icma_fraction(*reg, [reg], 2) == Fraction(1, 2)
    # short stub: 30 days of a 181-day notional period
    assert icma_fraction(D(2026, 6, 15), D(2026, 7, 15), [reg], 2) == Fraction(30, 2 * 181)
    # long stub over two notional periods
    n1, n2 = (D(2025, 7, 15), D(2026, 1, 15)), reg
    yf = icma_fraction(D(2025, 10, 1), D(2026, 7, 15), [n1, n2], 2)
    assert yf == Fraction((D(2026, 1, 15) - D(2025, 10, 1)).days, 2 * 184) + Fraction(1, 2)


def test_errors_and_parsing():
    with pytest.raises(ValueError):
        year_fraction(D(2026, 1, 2), D(2026, 1, 1), DayCount.ACT_360)
    with pytest.raises(ValueError):
        year_fraction(D(2026, 1, 1), D(2026, 2, 1), DayCount.ACT_ACT_ICMA)
    assert DayCount.parse("act/365") is DayCount.ACT_365F
    assert DayCount.parse("30/360 us") is DayCount.THIRTY_360_US
    assert DayCount.parse("ACT/ACT") is DayCount.ACT_ACT_ICMA
    with pytest.raises(ValueError):
        DayCount.parse("BUS/252")
