"""Market-data ingestion with validation.

Bad ticks never crash the pipeline and never reach the pricer: every quote is
either accepted (with a mid price) or rejected with an explicit reason.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .bond import Bond, parse_date
from .cashflows import compile_flows
from .pricing import SolverError, yield_from_compiled

__all__ = ["Quote", "Rejection", "load_term_sheets", "load_quotes", "validate_quotes", "load_holidays"]


@dataclass(frozen=True)
class Quote:
    bond_id: str
    quote_date: date
    bid: float  # clean price per 100
    ask: float

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)


@dataclass(frozen=True)
class Rejection:
    row: int
    bond_id: str
    reason: str


def load_holidays(path: Path) -> tuple[date, ...]:
    if not path.exists():
        return ()
    return tuple(sorted(parse_date(d) for d in json.loads(path.read_text())))


def load_term_sheets(path: Path, holidays: tuple[date, ...] = ()) -> tuple[list[Bond], dict[str, dict]]:
    raw = json.loads(path.read_text())
    bonds, meta, seen = [], {}, set()
    for entry in raw:
        bond = Bond.from_dict(entry, holidays)
        if bond.id in seen:
            raise ValueError(f"duplicate bond id {bond.id}")
        seen.add(bond.id)
        bonds.append(bond)
        meta[bond.id] = {k: entry.get(k) for k in ("role", "issuer", "description")}
    return bonds, meta


def _num(text: str) -> float:
    v = float(text)
    if not math.isfinite(v):
        raise ValueError("non-finite")
    return v


def load_quotes(path: Path) -> list[dict]:
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))


def validate_quotes(
    rows: list[dict],
    bonds: dict[str, Bond],
    settle: date,
    *,
    as_of: date | None = None,
    max_age_days: int = 3,
    max_spread: float = 2.0,
    yield_bounds: tuple[float, float] = (-0.05, 1.0),
) -> tuple[dict[str, Quote], list[Rejection]]:
    as_of = as_of or settle  # quote ages are measured from the trade (as-of) date
    accepted: dict[str, tuple[int, Quote]] = {}
    rejected: list[Rejection] = []
    for i, row in enumerate(rows, start=2):  # row 1 is the CSV header
        bid_id = (row.get("id") or "").strip()

        def reject(reason: str) -> None:
            rejected.append(Rejection(i, bid_id, reason))

        if bid_id not in bonds:
            reject("unknown instrument")
            continue
        try:
            qd = parse_date(row["quote_date"])
            bid, ask = _num(row["bid"]), _num(row["ask"])
        except (KeyError, ValueError, TypeError):
            reject("malformed / missing / non-finite field")
            continue
        if qd > as_of:
            reject(f"quote dated in the future ({qd})")
            continue
        if (as_of - qd).days > max_age_days:
            reject(f"stale quote ({(as_of - qd).days} days old)")
            continue
        if bid <= 0 or ask <= 0:
            reject("non-positive price")
            continue
        if bid > ask:
            reject(f"crossed market (bid {bid} > ask {ask})")
            continue
        if ask - bid > max_spread:
            reject(f"bid/ask spread {ask - bid:.4f} exceeds {max_spread}")
            continue
        q = Quote(bid_id, qd, bid, ask)
        bond = bonds[bid_id]
        try:
            c = compile_flows(bond, settle)
            y = yield_from_compiled(c, q.mid + float(c.accrued))
        except (ValueError, SolverError) as exc:
            reject(f"unpriceable: {exc}")
            continue
        if not yield_bounds[0] <= y <= yield_bounds[1]:
            reject(f"implausible implied yield {y:.4%}")
            continue
        prev = accepted.get(bid_id)
        if prev is None or qd > prev[1].quote_date:
            accepted[bid_id] = (i, q)  # latest quote wins
        if prev is not None:
            loser = prev[0] if qd > prev[1].quote_date else i
            rejected.append(Rejection(loser, bid_id, "superseded duplicate quote"))
    return {k: v[1] for k, v in accepted.items()}, sorted(rejected, key=lambda r: r.row)
