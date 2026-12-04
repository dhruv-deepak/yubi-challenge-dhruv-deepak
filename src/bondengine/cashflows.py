"""Cash-flow projection and accrued interest, in exact rational arithmetic.

A bond plus a settlement date is "compiled" once into a ``CompiledFlows``
object holding (a) the exact Fraction amounts and discount exponents and
(b) float64 mirrors for the fast kernels. Compilation is the expensive,
calendar-heavy step; it is memoised so intraday repricing only reruns the
arithmetic kernel.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from functools import lru_cache

from .bond import Bond
from .daycount import DayCount, period_units, year_fraction
from .schedule import Period

__all__ = ["CashFlow", "CompiledFlows", "cashflows", "accrued_interest", "compile_flows"]


@dataclass(frozen=True)
class CashFlow:
    period: Period
    rate: Fraction  # annual coupon percent applying to this period
    outstanding: Fraction  # face outstanding during the accrual period
    coupon: Fraction  # coupon amount (same units as face)
    principal: Fraction  # principal repaid at period end

    @property
    def total(self) -> Fraction:
        return self.coupon + self.principal


_ONE = Fraction(1)
_ZERO = Fraction(0)


def _accrual_fraction(bond: Bond, period: Period, d1: date, d2: date) -> Fraction:
    if bond.day_count is DayCount.ACT_ACT_ICMA and d1 == period.start and d2 == period.end and period.is_regular:
        return Fraction(1, bond.frequency)  # fast path: a full regular ICMA period
    return year_fraction(d1, d2, bond.day_count, notionals=period.notionals, frequency=bond.frequency or None)


def _units(period: Period, d1: date) -> Fraction:
    if d1 == period.start and period.is_regular:
        return _ONE
    return period_units(d1, period.end, period.notionals)


@lru_cache(maxsize=65536)
def cashflows(bond: Bond) -> tuple[CashFlow, ...]:
    face = bond.face
    principal_by_date: dict[date, Fraction] = {
        r.date: face * r.percent / 100 for r in bond.redemption_schedule()
    }
    out = []
    outstanding = face
    base_key, base = None, _ZERO
    for p in bond.schedule:
        rate = bond.coupon_rate_for(p.start)
        if (outstanding, rate) != base_key:  # outstanding * rate changes rarely
            base_key, base = (outstanding, rate), outstanding * rate / 100
        coupon = base * _accrual_fraction(bond, p, p.start, p.end) if rate else _ZERO
        principal = principal_by_date.get(p.end, _ZERO)
        out.append(CashFlow(p, rate, outstanding, coupon, principal))
        outstanding -= principal
    if outstanding != 0:  # guaranteed by Bond validation; asserted as an invariant
        raise AssertionError(f"{bond.id}: principal not fully repaid ({outstanding})")
    return tuple(out)


def _check_settlement(bond: Bond, settle: date) -> None:
    if settle < bond.issue_date:
        raise ValueError(f"{bond.id}: settlement {settle} precedes issue/accrual start {bond.issue_date}")
    if settle >= bond.maturity:
        raise ValueError(f"{bond.id}: settlement {settle} is on/after maturity {bond.maturity}")


def _current_index(flows: tuple[CashFlow, ...], settle: date) -> int:
    for i, cf in enumerate(flows):
        if cf.period.start <= settle < cf.period.end:
            return i
    raise ValueError(f"no accrual period contains {settle}")  # pragma: no cover


def _in_ex_period(bond: Bond, cf: CashFlow, settle: date) -> bool:
    return bond.ex_coupon_days > 0 and settle >= cf.period.end - timedelta(days=bond.ex_coupon_days)


def accrued_interest(bond: Bond, settle: date) -> Fraction:
    """Accrued interest (face units) a buyer pays at ``settle``. Negative in an ex-coupon window."""
    _check_settlement(bond, settle)
    flows = cashflows(bond)
    cf = flows[_current_index(flows, settle)]
    p = cf.period
    if _in_ex_period(bond, cf, settle):
        return -cf.outstanding * cf.rate / 100 * _accrual_fraction(bond, p, settle, p.end)
    return cf.outstanding * cf.rate / 100 * _accrual_fraction(bond, p, p.start, settle)


@dataclass(frozen=True)
class CompiledFlows:
    """Future cash flows per 100 of outstanding face, with discount exponents.

    Dirty price = sum_i amount_i * (1 + y/m) ** (-exponent_i).
    The exponent is time in compounding periods (street convention: the
    current period measured ACT/ACT-ICMA against its notional period,
    whole periods thereafter).
    """

    bond_id: str
    settle: date
    m: int  # compounding frequency of the yield
    amounts: tuple[Fraction, ...]
    exponents: tuple[Fraction, ...]
    pay_dates: tuple[date, ...]
    accrued: Fraction  # per 100 outstanding
    amounts_f: tuple[float, ...]
    exponents_f: tuple[float, ...]
    log_amounts_f: tuple[float, ...]


@lru_cache(maxsize=262144)
def compile_flows(bond: Bond, settle: date) -> CompiledFlows:
    _check_settlement(bond, settle)
    flows = cashflows(bond)
    idx = _current_index(flows, settle)
    current = flows[idx]
    scale = Fraction(100) / current.outstanding  # quote per 100 of outstanding face
    m = bond.yield_frequency
    ex = _in_ex_period(bond, current, settle)

    amounts: list[Fraction] = []
    exponents: list[Fraction] = []
    pay_dates: list[date] = []
    if bond.frequency == 0:
        t = Fraction(m) * year_fraction(settle, bond.maturity, bond.day_count)
        amounts.append(current.total * scale)
        exponents.append(t)
        pay_dates.append(current.period.pay_date)
    else:
        m_over_f = Fraction(m, bond.frequency)
        unit_scale = m_over_f != 1
        unit_amount = scale != 1
        elapsed = _units(current.period, settle)  # partial current period
        for j in range(idx, len(flows)):
            cf = flows[j]
            p = cf.period
            if j > idx:
                elapsed = elapsed + _units(p, p.start)
            amount = cf.principal if (j == idx and ex) else cf.principal + cf.coupon
            if amount:
                amounts.append(amount * scale if unit_amount else amount)
                exponents.append(elapsed * m_over_f if unit_scale else elapsed)
                pay_dates.append(p.pay_date)
    accrued = accrued_interest(bond, settle) * scale
    amounts_f = tuple(float(a) for a in amounts)
    return CompiledFlows(
        bond_id=bond.id,
        settle=settle,
        m=m,
        amounts=tuple(amounts),
        exponents=tuple(exponents),
        pay_dates=tuple(pay_dates),
        accrued=accrued,
        amounts_f=amounts_f,
        exponents_f=tuple(float(e) for e in exponents),
        log_amounts_f=tuple(math.log(a) for a in amounts_f),  # for log-space yield solving
    )
