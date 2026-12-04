import random
from datetime import date
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.bond import Bond
from bondengine.calendars import get_calendar
from bondengine.daycount import DayCount
from bondengine.demand import Bid, clear_book, demand_curve, fit_elasticity
from bondengine.marketdata import validate_quotes
from bondengine.pricing import price_from_yield

D = date
WK = get_calendar("WEEKENDS")
SETTLE = D(2026, 12, 7)
TRADE = D(2026, 12, 4)
G = Bond("G", D(2025, 1, 10), D(2035, 1, 10), Fraction("7"), 2, DayCount.THIRTY_360, calendar=WK)


def row(**kw):
    base = {"id": "G", "quote_date": "2026-12-04", "bid": "100.00", "ask": "100.05"}
    base.update(kw)
    return base


@pytest.mark.parametrize(
    "r,reason",
    [
        (row(id="NOPE"), "unknown instrument"),
        (row(bid="abc"), "malformed"),
        (row(bid="nan"), "malformed"),
        (row(ask="inf"), "malformed"),
        (row(quote_date="2026-12-05"), "future"),
        (row(quote_date="2026-11-20"), "stale"),
        (row(bid="-1", ask="1"), "non-positive"),
        (row(bid="100.2", ask="100.1"), "crossed"),
        (row(bid="90", ask="100"), "spread"),
        (row(bid="1.00", ask="1.01"), "implausible"),
        ({"id": "G"}, "malformed"),
    ],
)
def test_each_bad_tick_is_rejected_with_reason(r, reason):
    accepted, rejected = validate_quotes([r], {"G": G}, SETTLE, as_of=TRADE)
    assert not accepted
    assert len(rejected) == 1 and reason in rejected[0].reason


def test_latest_duplicate_wins_deterministically():
    rows = [row(quote_date="2026-12-03", bid="99", ask="99.1"), row(), row(bid="101", ask="101.1")]
    accepted, rejected = validate_quotes(rows, {"G": G}, SETTLE, as_of=TRADE)
    assert accepted["G"].bid == 100.0  # latest date; ties keep the first row seen
    assert sorted(r.row for r in rejected) == [2, 4]


# ---------------------------------------------------------------------------------------------
lots = st.integers(1, 40)
bid_lists = st.lists(st.tuples(st.integers(700, 760), lots), min_size=1, max_size=40)


def make_bids(spec, lot=100):
    return [Bid(f"B{i:03d}", f"I{i % 7}", Fraction(y, 100), n * lot, i) for i, (y, n) in enumerate(spec)]


@given(bid_lists, st.integers(1, 300), st.sampled_from(["pro_rata", "time"]))
def test_book_clearing_invariants(spec, size_lots, tie_break):
    lot = 100
    bids = make_bids(spec, lot)
    res = clear_book(bids, size_lots * lot, lot, tie_break)
    alloc = res.allocations
    total = sum(b.amount for b in bids)
    assert res.allocated == sum(alloc.values()) == min(size_lots * lot, total)  # never over-allocated
    for b in bids:
        a = alloc[b.bid_id]
        assert 0 <= a <= b.amount and a % lot == 0  # whole lots, never above the bid
        if b.yield_pct < res.cutoff_yield_pct:
            assert a == b.amount  # inside the cut-off: filled in full
        if b.yield_pct > res.cutoff_yield_pct:
            assert a == 0  # outside the cut-off: nothing
    if tie_break == "pro_rata":  # marginal bids rationed within one lot of exact pro-rata
        marg = [b for b in bids if b.yield_pct == res.cutoff_yield_pct]
        left = size_lots * lot - sum(alloc[b.bid_id] for b in bids if b.yield_pct < res.cutoff_yield_pct)
        tot = sum(b.amount for b in marg)
        if tot > left:
            for b in marg:
                assert abs(alloc[b.bid_id] - left * b.amount / tot) < lot


@given(bid_lists, st.integers(1, 300), st.randoms())
def test_book_clearing_is_order_independent(spec, size_lots, rnd):
    bids = make_bids(spec)
    shuffled = bids[:]
    rnd.shuffle(shuffled)
    assert clear_book(bids, size_lots * 100, 100) == clear_book(shuffled, size_lots * 100, 100)


def test_book_validation():
    with pytest.raises(ValueError):
        clear_book(make_bids([(750, 1)]), 150, 100)  # size not a lot multiple
    with pytest.raises(ValueError):
        clear_book([Bid("A", "X", Fraction(7), 150, 1)], 1000, 100)
    with pytest.raises(ValueError):
        clear_book(make_bids([(750, 1)]) * 2, 1000, 100)  # duplicate bid ids


def test_undersubscribed_book_fills_everyone():
    bids = make_bids([(720, 3), (740, 2)])
    res = clear_book(bids, 100_000, 100)
    assert res.allocated == 500 and not res.fully_subscribed and res.cutoff_yield_pct == Fraction(740, 100)


def test_elasticity_recovers_known_demand_curve():
    """Synthetic book whose cumulative demand follows Q = A * P^eps exactly."""
    issue = Bond("N", D(2026, 12, 10), D(2031, 12, 10), Fraction("7.70"), 1, DayCount.ACT_365F, calendar=WK)
    eps, A = -150.0, 1e9
    bids, prev = [], 0.0
    for i, bp in enumerate(range(760, 800, 2)):
        p = price_from_yield(issue, issue.issue_date, bp / 1e4)[0]
        q = A * (p / 100) ** eps
        bids.append(Bid(f"B{i}", "X", Fraction(bp, 100), round(q - prev), i))
        prev += round(q - prev)
    fit = fit_elasticity(bids, issue, issue.issue_date)
    assert fit.epsilon == pytest.approx(eps, rel=1e-3) and fit.r2 > 0.9999
    assert demand_curve(bids)[-1][1] == sum(b.amount for b in bids)


def test_elasticity_needs_enough_points():
    issue = Bond("N", D(2026, 12, 10), D(2031, 12, 10), Fraction("7.70"), 1, DayCount.ACT_365F, calendar=WK)
    with pytest.raises(ValueError):
        fit_elasticity(make_bids([(770, 1), (771, 1)]), issue, issue.issue_date)


def test_random_seed_does_not_leak():
    random.seed(0)  # demand / validation code must not depend on global RNG state
    a = clear_book(make_bids([(750, 5), (750, 7), (751, 3)]), 900, 100)
    random.seed(1)
    assert clear_book(make_bids([(750, 5), (750, 7), (751, 3)]), 900, 100) == a
