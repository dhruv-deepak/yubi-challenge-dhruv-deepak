"""50-significant-digit Decimal reference pricer.

Used only as an oracle: the float64 scalar engine and the NumPy batch engine
are tested for numerical parity against it. It shares the exact Fraction
cash flows with the production engines but none of their float arithmetic.
"""

from __future__ import annotations

from decimal import Decimal, localcontext
from fractions import Fraction

from .cashflows import CompiledFlows

__all__ = ["dirty_price_ref", "PRECISION"]

PRECISION = 50


def _dec(x: Fraction) -> Decimal:
    return Decimal(x.numerator) / Decimal(x.denominator)


def dirty_price_ref(c: CompiledFlows, y: Decimal | str) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = PRECISION
        gross = 1 + Decimal(y) / c.m
        if gross <= 0:
            raise ValueError("yield at/below compounding singularity")
        total = Decimal(0)
        for a, e in zip(c.amounts, c.exponents):
            total += _dec(a) * gross ** (-_dec(e))
        return +total
