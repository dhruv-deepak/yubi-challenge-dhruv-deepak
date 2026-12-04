"""Day-count conventions.

Every year fraction is returned as an exact ``fractions.Fraction``. Floating
point is only introduced later, at discounting time, so accrued interest and
coupon amounts are reproducible to the last digit on every platform.

References: ISDA 2006 Definitions s.4.16, ICMA Rule 251, SIFMA (SIA) 30/360.
"""

from __future__ import annotations

import calendar as _cal
from datetime import date
from enum import Enum
from fractions import Fraction
from typing import Sequence

__all__ = ["DayCount", "year_fraction", "days_30_360", "icma_fraction"]


class DayCount(str, Enum):
    ACT_360 = "ACT/360"
    ACT_365F = "ACT/365F"
    ACT_ACT_ISDA = "ACT/ACT ISDA"
    ACT_ACT_ICMA = "ACT/ACT ICMA"
    THIRTY_360 = "30/360"  # ISDA 2006 4.16(f) "Bond Basis"
    THIRTY_360_US = "30/360 US"  # SIA, includes end-of-February rules
    THIRTY_E_360 = "30E/360"  # ISDA 2006 4.16(g) "Eurobond Basis"

    @classmethod
    def parse(cls, text: str) -> "DayCount":
        key = text.strip().upper().replace(" ", "").replace("_", "")
        for member in cls:
            if member.value.upper().replace(" ", "") == key:
                return member
        aliases = {
            "ACT/365": cls.ACT_365F,
            "ACT/365FIXED": cls.ACT_365F,
            "ACT/ACT": cls.ACT_ACT_ICMA,
            "ACT/ACTISMA": cls.ACT_ACT_ICMA,
            "30/360BONDBASIS": cls.THIRTY_360,
            "30/360ISDA": cls.THIRTY_360,
            "30/360SIA": cls.THIRTY_360_US,
            "30E/360ICMA": cls.THIRTY_E_360,
        }
        if key in aliases:
            return aliases[key]
        raise ValueError(f"unknown day-count convention: {text!r}")

    @property
    def needs_reference_period(self) -> bool:
        return self is DayCount.ACT_ACT_ICMA


def _last_of_feb(d: date) -> bool:
    return d.month == 2 and d.day == _cal.monthrange(d.year, 2)[1]


def days_30_360(d1: date, d2: date, convention: DayCount) -> int:
    """Day count numerator for the 30/360 family (may be negative only if d2 < d1)."""
    y1, m1, a = d1.year, d1.month, d1.day
    y2, m2, b = d2.year, d2.month, d2.day
    if convention is DayCount.THIRTY_360:
        if a == 31:
            a = 30
        if b == 31 and a == 30:
            b = 30
    elif convention is DayCount.THIRTY_360_US:
        # SIA rules, applied strictly in this order.
        if _last_of_feb(d1) and _last_of_feb(d2):
            b = 30
        if _last_of_feb(d1):
            a = 30
        if b == 31 and a >= 30:
            b = 30
        if a == 31:
            a = 30
    elif convention is DayCount.THIRTY_E_360:
        a = min(a, 30)
        b = min(b, 30)
    else:  # pragma: no cover - guarded by caller
        raise ValueError(f"{convention} is not a 30/360 convention")
    return 360 * (y2 - y1) + 30 * (m2 - m1) + (b - a)


def _act_act_isda(d1: date, d2: date) -> Fraction:
    total = Fraction(0)
    start = d1
    while start < d2:
        boundary = date(start.year + 1, 1, 1)
        end = boundary if boundary < d2 else d2
        basis = 366 if _cal.isleap(start.year) else 365
        total += Fraction((end - start).days, basis)
        start = end
    return total


def icma_fraction(
    d1: date,
    d2: date,
    notionals: Sequence[tuple[date, date]],
    frequency: int,
) -> Fraction:
    """ACT/ACT ICMA year fraction of [d1, d2] measured against notional regular periods.

    ``notionals`` must cover [d1, d2]. Each notional period contributes
    overlap_days / (frequency * notional_days), which reduces to exactly
    1/frequency for a regular full period and handles short and long stubs.
    """
    if frequency <= 0:
        raise ValueError("ACT/ACT ICMA requires a positive coupon frequency")
    return Fraction(period_units(d1, d2, notionals), frequency)


def period_units(d1: date, d2: date, notionals: Sequence[tuple[date, date]]) -> Fraction:
    """Length of [d1, d2] in coupon-period units (1 == one full regular period)."""
    if d2 < d1:
        raise ValueError(f"end {d2} precedes start {d1}")
    total = Fraction(0)
    for ns, ne in notionals:
        lo = d1 if d1 > ns else ns
        hi = d2 if d2 < ne else ne
        if hi > lo:
            total += Fraction((hi - lo).days, (ne - ns).days)
    return total


def year_fraction(
    d1: date,
    d2: date,
    convention: DayCount,
    *,
    notionals: Sequence[tuple[date, date]] | None = None,
    frequency: int | None = None,
) -> Fraction:
    """Exact year fraction between d1 and d2 (d2 >= d1)."""
    if d2 < d1:
        raise ValueError(f"end {d2} precedes start {d1}")
    if d1 == d2:
        return Fraction(0)
    if convention is DayCount.ACT_360:
        return Fraction((d2 - d1).days, 360)
    if convention is DayCount.ACT_365F:
        return Fraction((d2 - d1).days, 365)
    if convention is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(d1, d2)
    if convention is DayCount.ACT_ACT_ICMA:
        if notionals is None or frequency is None:
            raise ValueError("ACT/ACT ICMA needs notional reference periods and a frequency")
        return icma_fraction(d1, d2, notionals, frequency)
    return Fraction(days_30_360(d1, d2, convention), 360)
