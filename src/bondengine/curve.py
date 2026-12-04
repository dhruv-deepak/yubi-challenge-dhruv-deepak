"""Zero curve: log-linear discount-factor interpolation, bootstrapping, Z-spread.

Interpolating ln(DF) linearly between nodes means piecewise-constant
instantaneous forwards: DFs stay positive, and the curve reprices every
bootstrap instrument exactly by construction.
Curve time is ACT/365F from the valuation (settlement) date to each pay date.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from typing import Sequence

from .bond import Bond
from .cashflows import CompiledFlows, compile_flows
from .pricing import SolverError, solve_monotone

__all__ = ["ZeroCurve", "bootstrap", "curve_dirty_price", "z_spread"]


def _t(valuation: date, d: date) -> float:
    return (d - valuation).days / 365.0


@dataclass(frozen=True)
class ZeroCurve:
    valuation: date
    times: tuple[float, ...]  # strictly increasing, > 0 (years)
    zeros: tuple[float, ...]  # continuously compounded zero rates

    def __post_init__(self) -> None:
        if len(self.times) != len(self.zeros) or not self.times:
            raise ValueError("curve needs >= 1 node and matching times/zeros")
        if any(t <= 0 for t in self.times) or any(b <= a for a, b in zip(self.times, self.times[1:])):
            raise ValueError("curve times must be positive and strictly increasing")
        if not all(math.isfinite(z) for z in self.zeros):
            raise ValueError("curve zero rates must be finite")

    def log_df(self, t: float) -> float:
        if t <= 0:
            return 0.0
        ts, zs = self.times, self.zeros
        i = bisect_right(ts, t)
        if i == 0:  # before first node: flat zero == flat forward from 0
            return -zs[0] * t
        if i == len(ts):  # beyond last node: extend the last forward rate
            if len(ts) == 1:
                return -zs[0] * t
            fwd = (zs[-1] * ts[-1] - zs[-2] * ts[-2]) / (ts[-1] - ts[-2])
            return -zs[-1] * ts[-1] - fwd * (t - ts[-1])
        t0, t1 = ts[i - 1], ts[i]
        l0, l1 = -zs[i - 1] * t0, -zs[i] * t1
        w = (t - t0) / (t1 - t0)
        return l0 + w * (l1 - l0)

    def df(self, t: float) -> float:
        return math.exp(self.log_df(t))

    def zero(self, t: float) -> float:
        return -self.log_df(t) / t if t > 0 else self.zeros[0]

    def forward(self, t1: float, t2: float) -> float:
        if t2 <= t1:
            raise ValueError("t2 must exceed t1")
        return (self.log_df(t1) - self.log_df(t2)) / (t2 - t1)

    def as_dict(self) -> dict:
        return {"valuation": self.valuation.isoformat(), "times": list(self.times), "zeros": list(self.zeros)}


def _curve_pv(curve: ZeroCurve, c: CompiledFlows, spread: float = 0.0) -> float:
    terms = []
    for a, d in zip(c.amounts_f, c.pay_dates):
        t = _t(curve.valuation, d)
        terms.append(a * math.exp(curve.log_df(t) - spread * t))
    return math.fsum(terms)


def curve_dirty_price(curve: ZeroCurve, bond: Bond, spread: float = 0.0) -> float:
    return _curve_pv(curve, compile_flows(bond, curve.valuation), spread)


def bootstrap(valuation: date, instruments: Sequence[tuple[Bond, float]]) -> ZeroCurve:
    """Bootstrap from (bond, clean price) pairs, one node per instrument maturity.

    Each new node's zero rate is the unique root of model_dirty(z) - market_dirty,
    which is strictly decreasing in z (only DFs beyond the previous node move).
    """
    if not instruments:
        raise ValueError("no instruments to bootstrap")
    ordered = sorted(instruments, key=lambda bp: bp[0].maturity)
    mats = [_t(valuation, b.calendar.adjust(b.maturity, b.bdc)) for b, _ in ordered]
    if any(t <= 0 for t in mats) or any(b <= a for a, b in zip(mats, mats[1:])):
        raise ValueError("bootstrap instruments need distinct maturities after the valuation date")
    times: list[float] = []
    zeros: list[float] = []
    for (bond, clean), t_n in zip(ordered, mats):
        c = compile_flows(bond, valuation)
        target = clean + float(c.accrued)
        if not (target > 0 and math.isfinite(target)):
            raise ValueError(f"{bond.id}: invalid price {clean}")
        if _t(valuation, c.pay_dates[-1]) != t_n:  # pragma: no cover - defensive
            raise ValueError(f"{bond.id}: last cash flow is not at maturity")

        def g(z: float, _c=c, _tn=t_n, _target=target) -> float:
            trial = ZeroCurve(valuation, tuple(times) + (_tn,), tuple(zeros) + (z,))
            return _curve_pv(trial, _c) - _target

        lo, hi = -0.5, 0.5
        while g(lo) <= 0:
            lo = lo * 2 - 0.5
            if lo < -50:
                raise SolverError(f"{bond.id}: cannot bracket zero rate (price too high)")
        while g(hi) >= 0:
            hi = hi * 2 + 0.5
            if hi > 50:
                raise SolverError(f"{bond.id}: cannot bracket zero rate (price too low)")
        # Pure bisection (no derivative): ~50 halvings to 1e-15, robust to kinks.
        z = solve_monotone(g, None, lo, hi, 0.5 * (lo + hi), tol=1e-15)
        times.append(t_n)
        zeros.append(z)
    return ZeroCurve(valuation, tuple(times), tuple(zeros))


def z_spread(curve: ZeroCurve, bond: Bond, clean: float) -> float:
    """Constant continuously-compounded spread over the curve that reproduces ``clean``."""
    c = compile_flows(bond, curve.valuation)
    target = clean + float(c.accrued)
    if not (target > 0 and math.isfinite(target)):
        raise ValueError(f"{bond.id}: invalid price {clean}")

    def g(s: float) -> float:
        return _curve_pv(curve, c, s) - target

    lo, hi = -0.05, 0.05
    while g(lo) <= 0:
        lo = lo * 2 - 0.05
        if lo < -50:
            raise SolverError(f"{bond.id}: cannot bracket z-spread")
    while g(hi) >= 0:
        hi = hi * 2 + 0.05
        if hi > 50:
            raise SolverError(f"{bond.id}: cannot bracket z-spread")

    def gp(s: float) -> float:
        return -math.fsum(
            _t(curve.valuation, d) * a * math.exp(curve.log_df(_t(curve.valuation, d)) - s * _t(curve.valuation, d))
            for a, d in zip(c.amounts_f, c.pay_dates)
        )

    return solve_monotone(g, gp, lo, hi, 0.0, tol=1e-15)
