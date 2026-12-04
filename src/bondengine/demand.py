"""Primary-issue demand: book clearing and price elasticity of demand.

Models an electronic book-build: investors bid (yield, amount). The issuer
accepts the cheapest money first (lowest yields) until the issue size is
filled; the marginal yield is the cut-off coupon. Bids at the cut-off are
rationed pro-rata (largest-remainder, in whole lots) or by time priority.

The bids also trace a demand curve Q(P): demand at price P is everything bid
at a yield <= y(P). A constant-elasticity fit ln Q = a + eps ln P gives the
price elasticity of demand, used to answer "what yield clears size S?".
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from typing import Sequence

import numpy as np

from .bond import Bond
from .pricing import price_from_yield, yield_from_price

__all__ = ["Bid", "BookResult", "clear_book", "demand_curve", "ElasticityFit", "fit_elasticity"]


@dataclass(frozen=True)
class Bid:
    bid_id: str
    investor: str
    yield_pct: Fraction  # bid yield, percent
    amount: int  # currency units, multiple of the lot size
    seq: int  # arrival sequence (time priority)


@dataclass(frozen=True)
class BookResult:
    cutoff_yield_pct: Fraction | None
    issue_size: int
    allocated: int
    total_demand: int
    allocations: dict[str, int] = field(default_factory=dict)

    @property
    def subscription(self) -> float:
        return self.total_demand / self.issue_size

    @property
    def fully_subscribed(self) -> bool:
        return self.allocated == self.issue_size


def _validate(bids: Sequence[Bid], issue_size: int, lot: int) -> None:
    if lot <= 0 or issue_size <= 0 or issue_size % lot:
        raise ValueError("issue size and lot size must be positive, size a multiple of lot")
    ids = set()
    for b in bids:
        if b.bid_id in ids:
            raise ValueError(f"duplicate bid id {b.bid_id}")
        ids.add(b.bid_id)
        if b.amount <= 0 or b.amount % lot:
            raise ValueError(f"bid {b.bid_id}: amount must be a positive multiple of {lot}")
        if b.yield_pct <= 0:
            raise ValueError(f"bid {b.bid_id}: yield must be positive")


def clear_book(bids: Sequence[Bid], issue_size: int, lot: int, tie_break: str = "pro_rata") -> BookResult:
    """Uniform cut-off book clearing. Pure integer arithmetic in lots: exact, order-independent."""
    _validate(bids, issue_size, lot)
    if tie_break not in ("pro_rata", "time"):
        raise ValueError("tie_break must be 'pro_rata' or 'time'")
    ordered = sorted(bids, key=lambda b: (b.yield_pct, b.seq, b.bid_id))
    alloc = {b.bid_id: 0 for b in bids}
    remaining = issue_size // lot
    cutoff = None
    i = 0
    while i < len(ordered) and remaining > 0:
        level = ordered[i].yield_pct
        group = []
        while i < len(ordered) and ordered[i].yield_pct == level:
            group.append(ordered[i])
            i += 1
        lots = {b.bid_id: b.amount // lot for b in group}
        level_lots = sum(lots.values())
        cutoff = level
        if level_lots <= remaining:
            for b in group:
                alloc[b.bid_id] = b.amount
            remaining -= level_lots
            continue
        if tie_break == "time":
            for b in group:  # already in (seq, id) order
                take = min(lots[b.bid_id], remaining)
                alloc[b.bid_id] = take * lot
                remaining -= take
        else:
            base = {k: remaining * q // level_lots for k, q in lots.items()}
            rem = {k: remaining * q % level_lots for k, q in lots.items()}
            leftover = remaining - sum(base.values())
            order = sorted(group, key=lambda b: (-rem[b.bid_id], b.seq, b.bid_id))
            for b in order[:leftover]:
                base[b.bid_id] += 1
            for k, q in base.items():
                alloc[k] = q * lot
            remaining = 0
    allocated = sum(alloc.values())
    return BookResult(cutoff, issue_size, allocated, sum(b.amount for b in bids), alloc)


def demand_curve(bids: Sequence[Bid]) -> list[tuple[Fraction, int]]:
    """Cumulative demand at each distinct bid yield (non-decreasing in yield)."""
    out: list[tuple[Fraction, int]] = []
    total = 0
    for b in sorted(bids, key=lambda b: b.yield_pct):
        total += b.amount
        if out and out[-1][0] == b.yield_pct:
            out[-1] = (b.yield_pct, total)
        else:
            out.append((b.yield_pct, total))
    return out


@dataclass(frozen=True)
class ElasticityFit:
    epsilon: float  # d ln Q / d ln P (negative: demand falls as price rises)
    intercept: float
    stderr: float
    r2: float
    n: int
    points: tuple[tuple[float, float, float], ...]  # (yield %, clean price, cumulative demand)

    def demand_at_price(self, price: float) -> float:
        return math.exp(self.intercept + self.epsilon * math.log(price))

    def price_for_demand(self, quantity: float) -> float:
        return math.exp((math.log(quantity) - self.intercept) / self.epsilon)


def fit_elasticity(bids: Sequence[Bid], template: Bond, settle: date) -> ElasticityFit:
    """Constant-elasticity demand fit, prices computed on the issue's own term sheet.

    ``template`` is the bond being issued (its coupon is the reference coupon);
    each bid yield is converted to the clean price that yield implies.
    """
    curve = demand_curve(bids)
    if len(curve) < 3:
        raise ValueError("need at least 3 distinct bid yields to fit elasticity")
    pts = []
    for y_pct, q in curve:
        clean, _, _ = price_from_yield(template, settle, float(y_pct) / 100)
        pts.append((float(y_pct), clean, float(q)))
    x = np.log([p for _, p, _ in pts])
    yv = np.log([q for _, _, q in pts])
    xm, ym = x.mean(), yv.mean()
    sxx = float(((x - xm) ** 2).sum())
    if sxx == 0:
        raise ValueError("degenerate price range")
    slope = float(((x - xm) * (yv - ym)).sum()) / sxx
    intercept = float(ym - slope * xm)
    resid = yv - (intercept + slope * x)
    ssr = float((resid**2).sum())
    sst = float(((yv - ym) ** 2).sum())
    n = len(pts)
    stderr = math.sqrt(ssr / (n - 2) / sxx) if n > 2 else math.nan
    r2 = 1 - ssr / sst if sst > 0 else 1.0
    return ElasticityFit(slope, intercept, stderr, r2, n, tuple(pts))


def yield_to_clear(fit: ElasticityFit, size: float, template: Bond, settle: date) -> float:
    """Yield (decimal) at which the fitted demand curve absorbs ``size``."""
    return yield_from_price(template, settle, fit.price_for_demand(size))
