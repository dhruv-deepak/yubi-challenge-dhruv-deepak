import random
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from bondengine import fast
from bondengine.cashflows import compile_flows
from bondengine.generator import random_universe
from bondengine.pricing import analytics_from_compiled, dirty_price, yield_from_compiled

from conftest import SETTLE

N = 1500


@pytest.fixture(scope="module")
def universe():
    bonds = [b for b in random_universe(N, SETTLE, seed=99) if b.issue_date <= SETTLE < b.maturity]
    compiled = [compile_flows(b, SETTLE) for b in bonds]
    yields = np.random.default_rng(5).uniform(-0.015, 0.30, len(compiled))
    return compiled, fast.batch_from_compiled(compiled), yields


def test_batch_matches_scalar_engine(universe):
    compiled, batch, y = universe
    dirty = fast.dirty_prices(batch, y)
    scalar = np.array([dirty_price(c, float(yi)) for c, yi in zip(compiled, y)])
    np.testing.assert_allclose(dirty, scalar, rtol=1e-13, atol=0)


def test_batch_risk_matches_scalar(universe):
    compiled, batch, y = universe
    r = fast.risk(batch, y)
    for i in range(0, batch.size, 37):
        a = analytics_from_compiled(compiled[i], float(y[i]))
        for key in ("dirty", "clean", "macaulay", "modified", "convexity", "dv01", "yield_elasticity"):
            assert r[key][i] == pytest.approx(getattr(a, key), rel=1e-11, abs=1e-14)


def test_batch_yield_round_trip(universe):
    compiled, batch, y = universe
    clean = fast.dirty_prices(batch, y) - batch.accrued
    solved = fast.solve_yields(batch, clean)
    assert np.max(np.abs(solved - y)) < 1e-11
    for i in range(0, batch.size, 53):  # and agrees with the scalar solver
        assert solved[i] == pytest.approx(yield_from_compiled(compiled[i], clean[i] + batch.accrued[i]), abs=1e-12)


def test_bitwise_permutation_and_composition_invariance(universe):
    """A bond's price must not depend on which other bonds share its batch, or their order."""
    compiled, batch, y = universe
    base = fast.dirty_prices(batch, y)
    perm = list(range(batch.size))
    random.Random(3).shuffle(perm)
    shuffled = fast.dirty_prices(fast.batch_from_compiled([compiled[i] for i in perm]), y[perm])
    assert np.array_equal(shuffled, base[perm])  # exact, not approximate
    sub = perm[: batch.size // 3]
    part = fast.dirty_prices(fast.batch_from_compiled([compiled[i] for i in sub]), y[sub])
    assert np.array_equal(part, base[sub])


def test_thread_safety_identical_results(universe):
    compiled, batch, y = universe
    expected = fast.dirty_prices(batch, y)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: fast.dirty_prices(batch, y), range(16)))
    assert all(np.array_equal(r, expected) for r in results)


def test_batch_is_immutable(universe):
    _, batch, _ = universe
    with pytest.raises(ValueError):
        batch.amounts[0] = 1.0


def test_input_validation(universe):
    _, batch, y = universe
    with pytest.raises(ValueError):
        fast.dirty_prices(batch, y[:-1])
    bad = y.copy()
    bad[0] = np.nan
    with pytest.raises(ValueError):
        fast.dirty_prices(batch, bad)
    with pytest.raises(ValueError):
        fast.solve_yields(batch, np.full(batch.size, -500.0))


def test_empty_batch():
    b = fast.batch_from_compiled([])
    assert fast.dirty_prices(b, np.array([])).shape == (0,)


def test_batch_solver_converges_at_extreme_yields(universe):
    compiled, batch, _ = universe
    y = np.random.default_rng(11).uniform(-0.9, 3.0, batch.size)
    dirty = fast.dirty_prices(batch, y)
    keep = np.where((dirty - batch.accrued > 0) & (dirty > 1e-8))[0]
    sub = fast.batch_from_compiled([compiled[i] for i in keep])
    solved = fast.solve_yields(sub, dirty[keep] - batch.accrued[keep])
    assert np.max(np.abs(solved - y[keep]) / np.maximum(1, np.abs(y[keep]))) < 1e-11


def test_parallel_compile_is_bit_identical_to_serial():
    bonds = [b for b in random_universe(400, SETTLE, seed=5) if b.issue_date <= SETTLE < b.maturity]
    serial = fast.compile_batch(bonds, SETTLE)
    par = fast.compile_batch(bonds, SETTLE, workers=2)
    for field in ("amounts", "exponents", "row", "m", "accrued", "log_amounts", "e_min", "e_max"):
        assert np.array_equal(getattr(serial, field), getattr(par, field)), field
    assert serial.ids == par.ids
