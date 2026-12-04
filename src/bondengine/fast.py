"""Vectorised batch engine (NumPy) for high-throughput repricing.

A universe of bonds is compiled once per settlement date into flat
(ragged) arrays. Pricing and yield solving are then pure array arithmetic
with no Python-level loop over bonds or cash flows.

Determinism: per-bond sums use ``np.bincount`` (sequential accumulation), so
each bond's result depends only on its own flows: batch composition and
ordering cannot change a single bit of any price.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date
from typing import Sequence

import numpy as np

from .bond import Bond
from .cashflows import CompiledFlows, compile_flows
from .pricing import LOG_TOL, MAX_ITER, SolverError

__all__ = ["Batch", "compile_batch", "batch_from_compiled", "dirty_prices", "solve_yields", "risk"]


@dataclass(frozen=True)
class Batch:
    """Ragged (CSR-style) layout: all cash flows of all bonds in flat arrays.

    ``row[i]`` is the bond index of flow ``i``. Avoids padding every bond to
    the longest schedule (a 30y monthly bond would otherwise inflate the
    whole batch to 360 columns).
    """

    ids: tuple[str, ...]
    amounts: np.ndarray  # (F,) float64
    exponents: np.ndarray  # (F,) float64
    row: np.ndarray  # (F,) int64, non-decreasing
    m: np.ndarray  # (N,) compounding frequency
    accrued: np.ndarray  # (N,)
    log_amounts: np.ndarray  # (F,) ln(amount), for log-space yield solving
    e_min: np.ndarray  # (N,) first (smallest) exponent per bond
    e_max: np.ndarray  # (N,) last (largest) exponent per bond
    log_amax: np.ndarray  # (N,) max ln(amount) per bond

    @property
    def size(self) -> int:
        return len(self.ids)


def _frozen(a: np.ndarray) -> np.ndarray:
    a.setflags(write=False)
    return a


def batch_from_compiled(compiled: Sequence[CompiledFlows]) -> Batch:
    counts = np.array([len(c.amounts_f) for c in compiled], dtype=np.int64)
    total = int(counts.sum())
    amounts = np.fromiter((a for c in compiled for a in c.amounts_f), np.float64, total)
    exps = np.fromiter((e for c in compiled for e in c.exponents_f), np.float64, total)
    log_a = np.fromiter((la for c in compiled for la in c.log_amounts_f), np.float64, total)
    starts = np.concatenate(([0], np.cumsum(counts)[:-1])) if len(compiled) else np.zeros(0, np.int64)
    return Batch(
        ids=tuple(c.bond_id for c in compiled),
        amounts=_frozen(amounts),
        exponents=_frozen(exps),
        row=_frozen(np.repeat(np.arange(len(compiled), dtype=np.int64), counts)),
        m=_frozen(np.array([c.m for c in compiled], dtype=np.float64)),
        accrued=_frozen(np.array([float(c.accrued) for c in compiled])),
        log_amounts=_frozen(log_a),
        e_min=_frozen(exps[starts] if total else np.zeros(0)),  # exponents ascend within a bond
        e_max=_frozen(exps[starts + counts - 1] if total else np.zeros(0)),
        log_amax=_frozen(np.maximum.reduceat(log_a, starts) if total else np.zeros(0)),
    )


def compile_batch(bonds: Sequence[Bond], settle: date, workers: int = 1) -> Batch:
    """Compile a universe. ``workers > 1`` shards the (pure, CPU-bound) compile step
    across processes; each worker returns a compact NumPy chunk and chunks are
    concatenated in input order, so the batch is bit-identical to the serial one."""
    if workers <= 1 or len(bonds) < 2 * workers:
        return batch_from_compiled([compile_flows(b, settle) for b in bonds])
    chunk = -(-len(bonds) // (workers * 2))
    parts = [list(bonds[i : i + chunk]) for i in range(0, len(bonds), chunk)]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return _concat(list(pool.map(_compile_chunk, parts, [settle] * len(parts))))


def _compile_chunk(bonds: list[Bond], settle: date) -> Batch:
    return batch_from_compiled([compile_flows(b, settle) for b in bonds])


def _concat(parts: list[Batch]) -> Batch:
    offsets = np.cumsum([0] + [p.size for p in parts[:-1]])
    cat = np.concatenate
    return Batch(
        ids=tuple(i for p in parts for i in p.ids),
        amounts=_frozen(cat([p.amounts for p in parts])),
        exponents=_frozen(cat([p.exponents for p in parts])),
        row=_frozen(cat([p.row + off for p, off in zip(parts, offsets)])),
        m=_frozen(cat([p.m for p in parts])),
        accrued=_frozen(cat([p.accrued for p in parts])),
        log_amounts=_frozen(cat([p.log_amounts for p in parts])),
        e_min=_frozen(cat([p.e_min for p in parts])),
        e_max=_frozen(cat([p.e_max for p in parts])),
        log_amax=_frozen(cat([p.log_amax for p in parts])),
    )


def _log_gross(batch: Batch, y: np.ndarray) -> np.ndarray:
    y = np.asarray(y, dtype=np.float64)
    if y.shape != (batch.size,):
        raise ValueError(f"expected {batch.size} yields, got shape {y.shape}")
    ratio = y / batch.m
    if not np.all(np.isfinite(ratio)) or np.any(ratio <= -1.0):
        raise ValueError("yields must be finite and above the -m compounding singularity")
    return np.log1p(ratio)


def _kernel(batch: Batch, lg: np.ndarray, order: int) -> tuple[np.ndarray, ...]:
    """Per-bond sums of a*v, e*a*v and (order 2) e(e+1)*a*v, with v = (1+y/m)^-e.

    ``np.bincount`` accumulates sequentially in flow order, so each bond's sum
    depends only on its own flows: bit-identical regardless of batch layout.
    """
    n = batch.size
    e = batch.exponents
    with np.errstate(over="ignore"):
        pv = batch.amounts * np.exp(-e * lg[batch.row])
    p = np.bincount(batch.row, pv, minlength=n)
    epv = e * pv
    s1 = np.bincount(batch.row, epv, minlength=n)
    s2 = np.bincount(batch.row, (e + 1.0) * epv, minlength=n) if order > 1 else None
    return p, s1, s2


def dirty_prices(batch: Batch, yields: np.ndarray) -> np.ndarray:
    return _kernel(batch, _log_gross(batch, yields), 1)[0]


def risk(batch: Batch, yields: np.ndarray) -> dict[str, np.ndarray]:
    y = np.asarray(yields, dtype=np.float64)
    p, s1, s2 = _kernel(batch, _log_gross(batch, y), 2)
    gross = 1.0 + y / batch.m
    dp = -s1 / (batch.m * gross)
    modified = -dp / p
    return {
        "dirty": p,
        "clean": p - batch.accrued,
        "macaulay": s1 / p / batch.m,
        "modified": modified,
        "convexity": s2 / (batch.m * batch.m * gross * gross) / p,
        "dv01": -dp * 1e-4,
        "yield_elasticity": -modified * y,
    }


def _log_price(batch: Batch, L: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per-bond ln P(L) and d ln P / dL by log-sum-exp; cannot overflow.

    Shift per bond by an upper bound of its terms: ln a_max + max(-e_min L, -e_max L).
    """
    shift = batch.log_amax + np.maximum(-batch.e_min * L, -batch.e_max * L)
    w = np.exp(batch.log_amounts - batch.exponents * L[batch.row] - shift[batch.row])
    s = np.bincount(batch.row, w, minlength=batch.size)
    se = np.bincount(batch.row, w * batch.exponents, minlength=batch.size)
    return shift + np.log(s), -se / s


def solve_yields(batch: Batch, clean: np.ndarray, guess: float = 0.05) -> np.ndarray:
    """Vectorised log-space safeguarded Newton (see pricing.yield_from_compiled)."""
    clean = np.asarray(clean, dtype=np.float64)
    if clean.shape != (batch.size,):
        raise ValueError("price vector shape mismatch")
    target = clean + batch.accrued
    if not (np.all(np.isfinite(target)) and np.all(target > 0) and np.all(clean > 0)):
        raise ValueError("clean and dirty prices must be positive and finite")
    log_target = np.log(target)
    m = batch.m
    L = np.log1p(np.full(batch.size, guess) / m)
    h0 = _log_price(batch, L)[0] - log_target
    # One evaluation brackets every root: |slope| >= e_min.
    reach = h0 / batch.e_min * (1 + 1e-12)
    lo = np.where(h0 > 0, L, L + reach - 1e-300)
    hi = np.where(h0 > 0, L + reach + 1e-300, L)
    x = np.where(h0 == 0, L, lo)  # start at the left end: monotone Newton
    active = h0 != 0
    for _ in range(MAX_ITER):
        if not active.any():
            break
        lp, slope = _log_price(batch, x)
        hx = lp - log_target
        lo = np.where(active & (hx > 0), x, lo)
        hi = np.where(active & (hx < 0), x, hi)
        step = hx / slope
        nxt = x - step
        tol = np.maximum(LOG_TOL * np.maximum(1.0, np.abs(x)), 4.0 * np.spacing(np.abs(x)))
        tiny = np.abs(step) <= tol
        ok = tiny | ((nxt > lo) & (nxt < hi))
        nxt = np.where(ok, nxt, 0.5 * (lo + hi))
        done = (hx == 0) | tiny | (hi - lo <= tol)
        x = np.where(active & (hx != 0), nxt, x)
        active &= ~done
    else:
        if active.any():
            raise SolverError(f"{int(active.sum())} yields did not converge")
    y = m * np.expm1(x)
    if not (np.all(np.isfinite(y)) and np.all(y / m > -1.0)):
        raise SolverError("some prices imply yields outside float range")
    return y
