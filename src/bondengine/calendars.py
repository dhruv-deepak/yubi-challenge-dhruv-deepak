"""Business-day calendars, roll conventions and month arithmetic."""

from __future__ import annotations

import calendar as _cal
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from typing import Iterable

__all__ = [
    "BusinessDayConvention",
    "Calendar",
    "add_months",
    "get_calendar",
    "is_month_end",
]


class BusinessDayConvention(str, Enum):
    UNADJUSTED = "unadjusted"
    FOLLOWING = "following"
    MODIFIED_FOLLOWING = "modified_following"
    PRECEDING = "preceding"
    MODIFIED_PRECEDING = "modified_preceding"

    @classmethod
    def parse(cls, text: str) -> "BusinessDayConvention":
        return cls(text.strip().lower().replace(" ", "_").replace("-", "_"))


_DIM = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def days_in_month(year: int, month: int) -> int:
    # Faster than calendar.monthrange, which also computes the weekday.
    return 29 if (month == 2 and _cal.isleap(year)) else _DIM[month - 1]


def is_month_end(d: date) -> bool:
    return d.day == days_in_month(d.year, d.month)


def add_months(d: date, months: int, eom: bool = False) -> date:
    """Shift ``d`` by whole months, clamping to month end.

    With ``eom`` set and ``d`` on a month end, the result is pinned to the
    month end of the target month (the end-of-month rule).
    """
    idx = d.month - 1 + months
    year, month = d.year + idx // 12, idx % 12 + 1
    if not 1 <= year <= 9999:
        raise ValueError("date out of range")
    last = days_in_month(year, month)
    day = last if (eom and is_month_end(d)) else min(d.day, last)
    return date(year, month, day)


@dataclass(frozen=True)
class Calendar:
    """Immutable (hence hashable and thread-safe) holiday calendar.

    Holidays are either explicit dates or recurring fixed (month, day) rules,
    so the calendar extends to any year without a hand-maintained table.
    """

    name: str
    weekend: frozenset[int] = frozenset({5, 6})  # Saturday, Sunday
    holidays: frozenset[date] = field(default_factory=frozenset)
    fixed_holidays: frozenset[tuple[int, int]] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if len(self.weekend) >= 7 or not self.weekend <= set(range(7)):
            raise ValueError("weekend must be a strict subset of weekdays 0..6")

    def is_business_day(self, d: date) -> bool:
        return (
            d.weekday() not in self.weekend
            and d not in self.holidays
            and (d.month, d.day) not in self.fixed_holidays
        )

    def _roll(self, d: date, step: int) -> date:
        # Bounded: fewer than 7 weekend days and finitely many holidays per year.
        for _ in range(400):
            if self.is_business_day(d):
                return d
            d += timedelta(days=step)
        raise RuntimeError(f"calendar {self.name} has no business day near {d}")

    def adjust(self, d: date, convention: BusinessDayConvention) -> date:
        c = BusinessDayConvention
        if convention is c.UNADJUSTED:
            return d
        if convention is c.FOLLOWING:
            return self._roll(d, 1)
        if convention is c.PRECEDING:
            return self._roll(d, -1)
        if convention is c.MODIFIED_FOLLOWING:
            out = self._roll(d, 1)
            return out if out.month == d.month else self._roll(d, -1)
        if convention is c.MODIFIED_PRECEDING:
            out = self._roll(d, -1)
            return out if out.month == d.month else self._roll(d, 1)
        raise ValueError(f"unknown convention {convention}")  # pragma: no cover

    def add_business_days(self, d: date, n: int) -> date:
        if n < 0:
            raise ValueError("n must be non-negative")
        d = self._roll(d, 1) if n == 0 else d
        while n > 0:
            d = self._roll(d + timedelta(days=1), 1)
            n -= 1
        return d

    def with_holidays(self, extra: Iterable[date]) -> "Calendar":
        return Calendar(self.name, self.weekend, self.holidays | frozenset(extra), self.fixed_holidays)


_INDIA_FIXED = frozenset({(1, 26), (5, 1), (8, 15), (10, 2), (12, 25)})

_REGISTRY = {
    "NONE": Calendar("NONE", weekend=frozenset()),
    "WEEKENDS": Calendar("WEEKENDS"),
    # Indian settlement calendar: weekends plus the fixed-date national /
    # settlement holidays. Lunar holidays (Diwali, Holi, ...) move every year
    # and are supplied as explicit dates from data, never hard-coded here.
    "IN": Calendar("IN", fixed_holidays=_INDIA_FIXED),
}


def get_calendar(name: str, extra_holidays: Iterable[date] = ()) -> Calendar:
    try:
        cal = _REGISTRY[name.upper()]
    except KeyError as exc:
        raise ValueError(f"unknown calendar {name!r}; known: {sorted(_REGISTRY)}") from exc
    extra = tuple(extra_holidays)
    return cal.with_holidays(extra) if extra else cal
