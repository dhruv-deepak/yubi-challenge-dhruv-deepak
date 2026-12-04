"""Scalar pricing: price <-> yield, accrued, duration, convexity, DV01, elasticity.

Yields are decimals (0.0718 == 7.18%) compounded ``m`` times a year.
Prices are per 100 of outstanding face. All summations use ``math.fsum``
(exactly rounded), so results do not depend on cash-flow ordering.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import date

from .bond import Bond
from .cashflows import CompiledFlows, compile_flows

__all__ = [
    "Analytics",
    "dirty_price",
    "price_from_yield",
    "yield_from_price",
    "analytics",
    "solve_monotone",
    "SolverError",
]

YIELD_TOL = 1e-14
LOG_TOL = 1e-16  # on L = ln(1 + y/m); y error ~ m * LOG_TOL
MAX_ITER = 200


class SolverError(ArithmeticError):
    pass


def _check_yield(y: float, m: int) -> float:
    if not math.isfinite(y):
        raise ValueError(f"yield must be finite, got {y}")
    if y / m <= -1.0:
        raise ValueError(f"yield {y} is at/below the -{m} compounding singularity")
    return math.log1p(y / m)


def _safe_exp(x: float) -> float:
    try:
        return math.exp(x)
    except OverflowError:
        return math.inf


def _pv_and_derivs(c: CompiledFlows, y: float) -> tuple[float, float, float, float]:
    """Return (P, dP/dy, d2P/dy2, sum t*PV) for the compiled flows."""
    lg = _check_yield(y, c.m)
    m = c.m
    pv, d1, d2, tpv = [], [], [], []
    for a, e in zip(c.amounts_f, c.exponents_f):
        v = a * _safe_exp(-e * lg)
        pv.append(v)
        tpv.append(e * v)
        d1.append(-e * v)
        d2.append(e * (e + 1.0) * v)
    gross = 1.0 + y / m
    p = math.fsum(pv)
    return p, math.fsum(d1) / (m * gross), math.fsum(d2) / (m * m * gross * gross), math.fsum(tpv)


def dirty_price(c: CompiledFlows, y: float) -> float:
    lg = _check_yield(y, c.m)
    return math.fsum(a * _safe_exp(-e * lg) for a, e in zip(c.amounts_f, c.exponents_f))


@dataclass(frozen=True)
class Analytics:
    bond_id: str
    settle: str
    yield_: float
    clean: float
    dirty: float
    accrued: float
    macaulay: float  # years
    modified: float  # years
    convexity: float  # years^2
    dv01: float  # price change per 100 face for a 1bp fall in yield
    yield_elasticity: float  # (dP/P)/(dy/y)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["yield"] = d.pop("yield_")
        return d


def analytics_from_compiled(c: CompiledFlows, y: float) -> Analytics:
    p, dp, d2p, tpv = _pv_and_derivs(c, y)
    if not (p > 0 and math.isfinite(p)):
        raise ValueError(f"{c.bond_id}: non-finite price at yield {y}")
    accrued = float(c.accrued)
    modified = -dp / p
    return Analytics(
        bond_id=c.bond_id,
        settle=c.settle.isoformat(),
        yield_=y,
        clean=p - accrued,
        dirty=p,
        accrued=accrued,
        macaulay=tpv / p / c.m,
        modified=modified,
        convexity=d2p / p,
        dv01=-dp * 1e-4,
        yield_elasticity=-modified * y,
    )


def analytics(bond: Bond, settle: date, y: float) -> Analytics:
    return analytics_from_compiled(compile_flows(bond, settle), y)


def price_from_yield(bond: Bond, settle: date, y: float) -> tuple[float, float, float]:
    """Return (clean, dirty, accrued) per 100 outstanding face."""
    c = compile_flows(bond, settle)
    dirty = dirty_price(c, y)
    accrued = float(c.accrued)
    return dirty - accrued, dirty, accrued


def solve_monotone(f, fprime, lo: float, hi: float, x0: float, *, tol: float = YIELD_TOL) -> float:
    """Root of a strictly decreasing function on a bracket [lo, hi] (f(lo) > 0 > f(hi)).

    Newton steps are accepted only while they stay strictly inside the
    bracket; otherwise the step bisects. The bracket shrinks every iteration,
    so convergence is guaranteed (no divergence, no cycling).
    """
    x = min(max(x0, lo), hi)
    for _ in range(MAX_ITER):
        fx = f(x)
        if fx == 0.0:
            return x
        if fx > 0:
            lo = x
        else:
            hi = x
        scale = max(tol * max(1.0, abs(x)), 4.0 * math.ulp(x))  # never below float resolution
        d = fprime(x) if fprime else 0.0
        step = fx / d if (d and math.isfinite(d) and math.isfinite(fx)) else math.nan
        # Test the Newton step size *before* the bracket check: a sub-ulp step
        # makes x - step == x == lo, which would otherwise be rejected as
        # "outside the bracket" and trigger dozens of needless bisections.
        if abs(step) <= scale:
            return x - step
        nxt = x - step
        if not (lo < nxt < hi):
            nxt = 0.5 * (lo + hi)
        if hi - lo <= scale:
            return nxt
        x = nxt
    raise SolverError(f"no convergence in bracket [{lo}, {hi}]")


def _log_price_and_slope(c: CompiledFlows, L: float) -> tuple[float, float]:
    """ln P and d(ln P)/dL at L = ln(1 + y/m), via log-sum-exp (cannot overflow)."""
    terms = [la - e * L for la, e in zip(c.log_amounts_f, c.exponents_f)]
    top = max(terms)
    w = [math.exp(t - top) for t in terms]
    s = math.fsum(w)
    return top + math.log(s), -math.fsum(wi * e for wi, e in zip(w, c.exponents_f)) / s


def yield_from_compiled(c: CompiledFlows, dirty_target: float, guess: float = 0.05) -> float:
    """Yield reproducing ``dirty_target``.

    Solved in log space: h(L) = ln P(L) - ln P*, with L = ln(1 + y/m). h is
    convex (log-sum-exp) and strictly decreasing with slope in
    [-e_max, -e_min], so from any start one evaluation yields a guaranteed
    bracket, and Newton from its left end climbs monotonically to the root.
    No singularity at y = -m and no overflow for any finite price.
    """
    if not (math.isfinite(dirty_target) and dirty_target > 0):
        raise ValueError(f"{c.bond_id}: dirty price must be positive and finite, got {dirty_target}")
    log_target = math.log(dirty_target)
    e_min = c.exponents_f[0]

    def h(L: float) -> float:
        return _log_price_and_slope(c, L)[0] - log_target

    def hp(L: float) -> float:
        return _log_price_and_slope(c, L)[1]

    L0 = math.log1p(guess / c.m)
    h0 = h(L0)
    if h0 == 0.0:
        lo = hi = L0
    elif h0 > 0:  # left of the root; slope <= -e_min bounds the distance
        lo, hi = L0, L0 + h0 / e_min * (1 + 1e-12) + 1e-300
    else:
        lo, hi = L0 + h0 / e_min * (1 + 1e-12) - 1e-300, L0
    L = lo if lo == hi else solve_monotone(h, hp, lo, hi, lo, tol=LOG_TOL)
    y = c.m * math.expm1(L)
    if not (math.isfinite(y) and y / c.m > -1.0):
        raise SolverError(f"{c.bond_id}: price {dirty_target} implies a yield outside float range")
    return y


def yield_from_price(bond: Bond, settle: date, clean: float, guess: float = 0.05) -> float:
    if not (math.isfinite(clean) and clean > 0):
        raise ValueError(f"{bond.id}: clean price must be positive and finite, got {clean}")
    c = compile_flows(bond, settle)
    return yield_from_compiled(c, clean + float(c.accrued), guess)
