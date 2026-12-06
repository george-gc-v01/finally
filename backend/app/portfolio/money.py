"""Exact-decimal helpers (PLAN.md §8 Portfolio Valuation)."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Context, Decimal

# At least 50 significant digits for intermediate arithmetic.
CTX = Context(prec=60, rounding=ROUND_HALF_UP)

CENT = Decimal("0.01")
QTY_STEP = Decimal("0.00001")
BASIS_STEP = Decimal("0.000000000001")  # 12 decimal places
PCT_STEP = Decimal("0.0001")
ONE_DOLLAR = Decimal("1")


def dec(value: float | int | str | Decimal) -> Decimal:
    """Parse a stored REAL / JSON number via ``Decimal(str(x))``; basis TEXT directly."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(str(value))


def cents(d: Decimal) -> Decimal:
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def qty5(d: Decimal) -> Decimal:
    return d.quantize(QTY_STEP, rounding=ROUND_HALF_UP)


def basis12(d: Decimal) -> Decimal:
    return d.quantize(BASIS_STEP, rounding=ROUND_HALF_UP)


def pct4(d: Decimal) -> Decimal:
    return d.quantize(PCT_STEP, rounding=ROUND_HALF_UP)


def mul(a: Decimal, b: Decimal) -> Decimal:
    return CTX.multiply(a, b)


def div(a: Decimal, b: Decimal) -> Decimal:
    return CTX.divide(a, b)


def add(a: Decimal, b: Decimal) -> Decimal:
    return CTX.add(a, b)


def sub(a: Decimal, b: Decimal) -> Decimal:
    return CTX.subtract(a, b)


def money_float(d: Decimal) -> float:
    return float(cents(d))


def fmt_money(d: Decimal) -> str:
    return f"${cents(d):,.2f}"


def is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not (isinstance(value, float) and (math.isnan(value) or math.isinf(value)))
