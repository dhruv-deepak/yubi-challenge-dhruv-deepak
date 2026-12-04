"""Term-sheet model: an immutable, validated description of a fixed-income bond."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from functools import cached_property
from typing import Any, Mapping

from .calendars import BusinessDayConvention, Calendar, get_calendar
from .daycount import DayCount
from .schedule import VALID_FREQUENCIES, Period, generate_schedule

__all__ = ["Bond", "Redemption", "CouponStep", "parse_date", "exact"]


def parse_date(value: Any) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def exact(value: Any) -> Fraction:
    """Parse a number into an exact Fraction. Floats are rejected on purpose:
    ``0.1`` is not one tenth in binary, and term sheets are decimal documents."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"pass decimal strings, not floats/bools, for exact amounts: {value!r}")
    return Fraction(str(value).strip())


@dataclass(frozen=True)
class Redemption:
    date: date
    percent: Fraction  # percent of original face repaid on this date


@dataclass(frozen=True)
class CouponStep:
    start: date  # applies to periods whose accrual starts on/after this date
    rate: Fraction  # annual coupon, percent


@dataclass(frozen=True)
class Bond:
    id: str
    issue_date: date
    maturity: date
    coupon: Fraction  # annual coupon, percent (7.18 means 7.18%)
    frequency: int  # coupons per year; 0 for zero-coupon
    day_count: DayCount
    calendar: Calendar = field(default_factory=lambda: get_calendar("WEEKENDS"))
    bdc: BusinessDayConvention = BusinessDayConvention.FOLLOWING
    eom: bool = False
    first_coupon: date | None = None
    long_first_stub: bool = False
    redemptions: tuple[Redemption, ...] = ()  # empty -> 100% bullet at maturity
    coupon_steps: tuple[CouponStep, ...] = ()
    ex_coupon_days: int = 0  # calendar days before a coupon date with no entitlement
    settlement_days: int = 1
    face: Fraction = Fraction(100)
    compounding: int = 0  # yield compounding; 0 -> coupon frequency (or 1 for zeros)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("bond id is required")
        if self.maturity <= self.issue_date:
            raise ValueError(f"{self.id}: maturity must be after issue date")
        if self.coupon < 0:
            raise ValueError(f"{self.id}: coupon must be non-negative")
        if self.frequency not in (0, *VALID_FREQUENCIES):
            raise ValueError(f"{self.id}: invalid frequency {self.frequency}")
        if self.frequency == 0 and (self.coupon != 0 or self.coupon_steps):
            raise ValueError(f"{self.id}: a zero-frequency bond must have a zero coupon")
        if self.frequency == 0 and self.day_count is DayCount.ACT_ACT_ICMA:
            raise ValueError(f"{self.id}: ACT/ACT ICMA needs a coupon frequency")
        if self.face <= 0:
            raise ValueError(f"{self.id}: face must be positive")
        if self.ex_coupon_days < 0 or self.settlement_days < 0:
            raise ValueError(f"{self.id}: ex_coupon_days / settlement_days must be >= 0")
        if self.compounding not in (0, *VALID_FREQUENCIES):
            raise ValueError(f"{self.id}: invalid compounding {self.compounding}")
        steps = self.coupon_steps
        if any(s.rate < 0 for s in steps) or list(steps) != sorted(steps, key=lambda s: s.start):
            raise ValueError(f"{self.id}: coupon steps must be sorted with non-negative rates")
        if len({s.start for s in steps}) != len(steps):
            raise ValueError(f"{self.id}: duplicate coupon step dates")
        if self.redemptions:
            reds = self.redemptions
            if list(reds) != sorted(reds, key=lambda r: r.date) or len({r.date for r in reds}) != len(reds):
                raise ValueError(f"{self.id}: redemption dates must be strictly increasing")
            if any(r.percent <= 0 for r in reds):
                raise ValueError(f"{self.id}: redemption percents must be positive")
            if sum(r.percent for r in reds) != 100:
                raise ValueError(f"{self.id}: redemptions must sum to exactly 100%")
            if reds[-1].date != self.maturity:
                raise ValueError(f"{self.id}: final redemption must fall on maturity")
            ends = {p.end for p in self.schedule}
            stray = [r.date for r in reds if r.date not in ends]
            if stray:
                raise ValueError(f"{self.id}: redemption dates {stray} are not coupon dates")

    def __getstate__(self) -> dict:
        # Drop memoised derived state (the schedule) so bonds pickle small when
        # shipped to worker processes; it is recomputed deterministically.
        return {k: v for k, v in self.__dict__.items() if k != "schedule"}

    # -- derived -------------------------------------------------------------
    @cached_property
    def schedule(self) -> tuple[Period, ...]:
        return generate_schedule(
            self.issue_date,
            self.maturity,
            self.frequency,
            calendar=self.calendar,
            bdc=self.bdc,
            first_coupon=self.first_coupon,
            eom=self.eom,
            long_first_stub=self.long_first_stub,
        )

    @property
    def yield_frequency(self) -> int:
        if self.compounding:
            return self.compounding
        return self.frequency or 1

    def coupon_rate_for(self, accrual_start: date) -> Fraction:
        rate = self.coupon
        for step in self.coupon_steps:
            if step.start <= accrual_start:
                rate = step.rate
        return rate

    def redemption_schedule(self) -> tuple[Redemption, ...]:
        return self.redemptions or (Redemption(self.maturity, Fraction(100)),)

    def settlement_date(self, trade_date: date) -> date:
        return self.calendar.add_business_days(trade_date, self.settlement_days)

    # -- (de)serialisation ---------------------------------------------------
    @classmethod
    def from_dict(cls, d: Mapping[str, Any], holidays: tuple[date, ...] = ()) -> "Bond":
        known = {
            "id", "issue_date", "maturity", "coupon", "frequency", "day_count", "calendar",
            "business_day", "eom", "first_coupon", "long_first_stub", "redemptions",
            "coupon_steps", "ex_coupon_days", "settlement_days", "face", "compounding",
            "role", "description", "issuer",
        }
        unknown = set(d) - known
        if unknown:
            raise ValueError(f"unknown term-sheet fields: {sorted(unknown)}")
        return cls(
            id=str(d["id"]),
            issue_date=parse_date(d["issue_date"]),
            maturity=parse_date(d["maturity"]),
            coupon=exact(d.get("coupon", "0")),
            frequency=int(d["frequency"]),
            day_count=DayCount.parse(d["day_count"]),
            calendar=get_calendar(d.get("calendar", "WEEKENDS"), holidays),
            bdc=BusinessDayConvention.parse(d.get("business_day", "following")),
            eom=bool(d.get("eom", False)),
            first_coupon=parse_date(d["first_coupon"]) if d.get("first_coupon") else None,
            long_first_stub=bool(d.get("long_first_stub", False)),
            redemptions=tuple(
                Redemption(parse_date(r["date"]), exact(r["percent"])) for r in d.get("redemptions", ())
            ),
            coupon_steps=tuple(
                CouponStep(parse_date(s["from"]), exact(s["coupon"])) for s in d.get("coupon_steps", ())
            ),
            ex_coupon_days=int(d.get("ex_coupon_days", 0)),
            settlement_days=int(d.get("settlement_days", 1)),
            face=exact(d.get("face", "100")),
            compounding=int(d.get("compounding", 0)),
        )
