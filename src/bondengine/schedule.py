"""Coupon schedule generation (regular periods, short/long stubs, EOM rule).

Dates are always generated from a fixed anchor (``anchor +/- k * step``)
rather than by iterating ``add_months`` on the previous date; iterating would
let a 31st-of-month anchor drift permanently to the 28th after February.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .calendars import BusinessDayConvention, Calendar, add_months

__all__ = ["Period", "generate_schedule", "VALID_FREQUENCIES"]

VALID_FREQUENCIES = (1, 2, 3, 4, 6, 12)


@dataclass(frozen=True)
class Period:
    start: date  # unadjusted accrual start
    end: date  # unadjusted accrual end
    pay_date: date  # business-day adjusted payment date
    notionals: tuple[tuple[date, date], ...]  # regular reference periods covering [start, end]

    @property
    def is_regular(self) -> bool:
        return self.notionals == ((self.start, self.end),)


def _backward_notionals(anchor: date, k_end: int, start: date, step: int, eom: bool) -> tuple:
    """Regular periods on the grid ``anchor - k*step`` that cover [start, grid(k_end)]."""
    out = []
    k = k_end
    while True:
        ne = add_months(anchor, -k * step, eom)
        ns = add_months(anchor, -(k + 1) * step, eom)
        out.append((ns, ne))
        if ns <= start:
            break
        k += 1
    out.reverse()
    return tuple(out)


def generate_schedule(
    issue: date,
    maturity: date,
    frequency: int,
    *,
    calendar: Calendar,
    bdc: BusinessDayConvention,
    first_coupon: date | None = None,
    eom: bool = False,
    long_first_stub: bool = False,
) -> tuple[Period, ...]:
    if maturity <= issue:
        raise ValueError("maturity must be after issue date")
    adj = lambda d: calendar.adjust(d, bdc)  # noqa: E731

    if frequency == 0:  # zero coupon: one accrual period
        return (Period(issue, maturity, adj(maturity), ((issue, maturity),)),)
    if frequency not in VALID_FREQUENCIES:
        raise ValueError(f"frequency must be 0 or one of {VALID_FREQUENCIES}")
    step = 12 // frequency

    if first_coupon is None:
        # Roll backward from maturity: the market default.
        ends: list[date] = [maturity]
        k = 1
        while True:
            d = add_months(maturity, -k * step, eom)
            if d <= issue:
                break
            ends.append(d)
            k += 1
        ends.reverse()  # ends[i] == grid(len(ends) - 1 - i)
        n = len(ends)
        stub = d != issue
        if stub and long_first_stub and n >= 2:
            ends.pop(0)
        first = ends[0]
        k_first = n - 1 if len(ends) == n else n - 2
        periods = [Period(issue, first, adj(first), _backward_notionals(maturity, k_first, issue, step, eom))]
        for s, e in zip(ends, ends[1:]):  # later periods are regular grid intervals
            periods.append(Period(s, e, adj(e), ((s, e),)))
        return tuple(periods)

    # Explicit first coupon: roll forward from it (any final stub is short).
    if not issue < first_coupon <= maturity:
        raise ValueError("first_coupon must lie in (issue, maturity]")
    ends = [first_coupon]
    k = 1
    if first_coupon < maturity:
        while True:
            d = add_months(first_coupon, k * step, eom)
            if d >= maturity:
                break
            ends.append(d)
            k += 1
        ends.append(maturity)
    periods = [Period(issue, first_coupon, adj(first_coupon), _backward_notionals(first_coupon, 0, issue, step, eom))]
    for i in range(1, len(ends)):
        s, e = ends[i - 1], ends[i]
        natural_end = add_months(first_coupon, i * step, eom)
        periods.append(Period(s, e, adj(e), ((s, natural_end),)))
    return tuple(periods)
