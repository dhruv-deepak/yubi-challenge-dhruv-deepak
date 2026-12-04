"""Seeded random term-sheet generator for out-of-sample and stress testing.

Covers every convention the engine supports: all day counts, frequencies,
stubs, EOM, amortisation, step-ups, ex-coupon windows and zero coupons.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from fractions import Fraction

from .bond import Bond, CouponStep, Redemption
from .calendars import BusinessDayConvention, get_calendar
from .daycount import DayCount
from .schedule import generate_schedule

__all__ = ["random_bond", "random_universe"]

_DAYCOUNTS = list(DayCount)
_BDCS = list(BusinessDayConvention)
_CALS = ["WEEKENDS", "IN", "NONE"]


def random_bond(rng: random.Random, settle: date, idx: int = 0) -> Bond:
    zero = rng.random() < 0.1
    freq = 0 if zero else rng.choice([1, 2, 2, 4, 12])
    dcs = [d for d in _DAYCOUNTS if not (zero and d is DayCount.ACT_ACT_ICMA)]
    issue = settle - timedelta(days=rng.randint(0, 3650))
    maturity = settle + timedelta(days=rng.randint(2, 365 * 30))
    eom = rng.random() < 0.2
    if eom:  # snap maturity to a month end so the EOM rule matters
        nxt = date(maturity.year + (maturity.month == 12), maturity.month % 12 + 1, 1)
        maturity = nxt - timedelta(days=1)
        if maturity <= settle:
            maturity = settle + timedelta(days=40)
    coupon = Fraction(0) if zero else Fraction(rng.randint(0, 1500), 100)
    cal = get_calendar(rng.choice(_CALS))
    bdc = rng.choice(_BDCS)
    long_stub = rng.random() < 0.15
    kwargs = dict(
        id=f"RND{idx:07d}",
        issue_date=issue,
        maturity=maturity,
        coupon=coupon,
        frequency=freq,
        day_count=rng.choice(dcs),
        calendar=cal,
        bdc=bdc,
        eom=eom,
        long_first_stub=long_stub,
        ex_coupon_days=rng.choice([0, 0, 0, 7, 15]) if freq else 0,
        settlement_days=rng.choice([0, 1, 2]),
    )
    if freq:
        sched = generate_schedule(issue, maturity, freq, calendar=cal, bdc=bdc, eom=eom, long_first_stub=long_stub)
        if rng.random() < 0.15 and len(sched) >= 3:  # amortising
            k = rng.randint(2, min(4, len(sched)))
            dates = sorted(rng.sample([p.end for p in sched[:-1]], k - 1)) + [maturity]
            cuts = sorted(rng.sample(range(1, 100), k - 1))
            pct = [Fraction(b - a) for a, b in zip([0, *cuts], [*cuts, 100])]
            kwargs["redemptions"] = tuple(Redemption(d, p) for d, p in zip(dates, pct))
        if rng.random() < 0.15 and len(sched) >= 2:  # step-up
            start = sched[rng.randrange(1, len(sched))].start
            kwargs["coupon_steps"] = (CouponStep(start, coupon + Fraction(rng.randint(25, 200), 100)),)
    return Bond(**kwargs)


def random_universe(n: int, settle: date, seed: int = 7) -> list[Bond]:
    rng = random.Random(seed)
    return [random_bond(rng, settle, i) for i in range(n)]
