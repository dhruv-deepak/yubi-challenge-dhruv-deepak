"""Throughput / latency benchmark on a seeded out-of-sample random universe."""

from __future__ import annotations

import os
import platform
import statistics
import time
from datetime import date

import numpy as np

from . import fast
from .cashflows import cashflows, compile_flows
from .generator import random_universe
from .pricing import dirty_price, yield_from_compiled
from .reference import dirty_price_ref

__all__ = ["run_benchmark"]


def _pct(samples_ns: list[int], q: float) -> float:
    return float(np.percentile(np.array(samples_ns), q)) / 1000.0  # microseconds


def run_benchmark(n_bonds: int = 20000, settle: date = date(2026, 12, 7), seed: int = 7) -> dict:
    def fresh_universe() -> list:
        # Cold start for every timing: clear memo caches and build new Bond objects
        # (no cached schedules), otherwise forked workers would inherit warm caches.
        cashflows.cache_clear()
        compile_flows.cache_clear()
        return [b for b in random_universe(n_bonds, settle, seed) if b.issue_date <= settle < b.maturity]

    rng = np.random.default_rng(seed)
    workers = min(8, os.cpu_count() or 1)
    universe = fresh_universe()
    t0 = time.perf_counter()
    par = fast.compile_batch(universe, settle, workers=workers)
    t_compile_par = time.perf_counter() - t0

    universe = fresh_universe()
    t0 = time.perf_counter()
    compiled = [compile_flows(b, settle) for b in universe]
    t_compile = time.perf_counter() - t0
    batch = fast.batch_from_compiled(compiled)
    parallel_identical = bool(
        np.array_equal(par.amounts, batch.amounts) and np.array_equal(par.exponents, batch.exponents)
        and np.array_equal(par.accrued, batch.accrued)
    )
    yields = rng.uniform(-0.01, 0.20, batch.size)

    kernel_runs = []
    for _ in range(5):
        t0 = time.perf_counter()
        dirty = fast.dirty_prices(batch, yields)
        kernel_runs.append(time.perf_counter() - t0)
    t_kernel = statistics.median(kernel_runs)

    clean = dirty - batch.accrued
    solve_runs = []
    for _ in range(3):
        t0 = time.perf_counter()
        solved = fast.solve_yields(batch, clean)
        solve_runs.append(time.perf_counter() - t0)
    t_solve = statistics.median(solve_runs)
    roundtrip_err = float(np.max(np.abs(solved - yields)))

    t0 = time.perf_counter()
    fast.risk(batch, yields)
    t_risk = time.perf_counter() - t0

    # Scalar latency and three-way numerical parity on a sample.
    sample = list(range(0, batch.size, max(1, batch.size // 500)))
    lat_price, lat_yield = [], []
    max_parity_scalar = max_parity_ref = 0.0
    for i in sample:
        c = compiled[i]
        s = time.perf_counter_ns()
        p = dirty_price(c, float(yields[i]))
        lat_price.append(time.perf_counter_ns() - s)
        s = time.perf_counter_ns()
        yield_from_compiled(c, p)
        lat_yield.append(time.perf_counter_ns() - s)
        max_parity_scalar = max(max_parity_scalar, abs(p - dirty[i]) / p)
        ref = float(dirty_price_ref(c, float(yields[i])))
        max_parity_ref = max(max_parity_ref, abs(p - ref) / ref)

    flows = int(batch.amounts.size)
    return {
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "platform": platform.platform(),
            "processor": platform.processor() or platform.machine(),
            "cpu_count": os.cpu_count(),
            "kernel_threads": 1,
        },
        "universe": {"bonds": batch.size, "cash_flows": flows, "seed": seed, "settle": settle.isoformat()},
        "compile": {"seconds": t_compile, "bonds_per_sec": batch.size / t_compile},
        "compile_parallel": {
            "workers": workers,
            "seconds": t_compile_par,
            "bonds_per_sec": batch.size / t_compile_par,
            "bit_identical_to_serial": parallel_identical,
        },
        "batch_price": {"seconds": t_kernel, "bonds_per_sec": batch.size / t_kernel, "flows_per_sec": flows / t_kernel},
        "batch_yield_solve": {
            "seconds": t_solve,
            "bonds_per_sec": batch.size / t_solve,
            "max_roundtrip_yield_error": roundtrip_err,
        },
        "batch_risk": {"seconds": t_risk, "bonds_per_sec": batch.size / t_risk},
        "scalar_latency_us": {
            "price_p50": _pct(lat_price, 50),
            "price_p99": _pct(lat_price, 99),
            "yield_p50": _pct(lat_yield, 50),
            "yield_p99": _pct(lat_yield, 99),
        },
        "parity": {
            "sample": len(sample),
            "max_rel_diff_scalar_vs_batch": max_parity_scalar,
            "max_rel_diff_scalar_vs_decimal50": max_parity_ref,
        },
    }
