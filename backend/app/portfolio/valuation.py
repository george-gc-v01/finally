"""Backend-authoritative portfolio valuation (PLAN.md §8 Portfolio Valuation)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal

from .money import add, basis12, cents, dec, div, money_float, mul, pct4, qty5, sub


@dataclass(frozen=True)
class Holding:
    ticker: str
    quantity: Decimal  # 5 dp
    cost_basis: Decimal  # authoritative

    @classmethod
    def from_row(cls, row) -> Holding:
        return cls(row.ticker, qty5(dec(row.quantity)), Decimal(row.cost_basis))


def avg_cost(h: Holding) -> str:
    if h.quantity <= 0:
        return "0.000000000000"
    return str(basis12(div(h.cost_basis, h.quantity)))


def position_view(h: Holding, price: float | None, price_status: str) -> tuple[dict, Decimal | None]:
    """Serialized position plus its unrounded market value (None if no price)."""
    mv = pnl = pnl_pct = None
    mv_raw = None
    if price is not None:
        mv_raw = mul(h.quantity, dec(price))
        pnl_raw = sub(mv_raw, h.cost_basis)
        mv = money_float(mv_raw)
        pnl = money_float(pnl_raw)
        if h.cost_basis != 0:
            pnl_pct = float(pct4(mul(div(pnl_raw, h.cost_basis), Decimal(100))))
    return (
        {
            "ticker": h.ticker,
            "quantity": float(h.quantity),
            "cost_basis": str(h.cost_basis),
            "avg_cost": avg_cost(h),
            "current_price": price,
            "price_status": price_status,
            "market_value": mv,
            "unrealized_pnl": pnl,
            "unrealized_pnl_pct": pnl_pct,
        },
        mv_raw,
    )


def value_portfolio(
    cash: float | Decimal,
    holdings: Iterable[Holding],
    quote: Callable[[str], tuple[float | None, str]],
) -> dict:
    """GET /api/portfolio shape. ``quote(ticker) -> (price or None, status)``.

    A missing price is never valued as zero: totals become null and
    ``valuation_complete`` false.
    """
    cash_d = cents(dec(cash))
    positions = []
    mv_sum = Decimal(0)
    basis_sum = Decimal(0)
    complete = True
    for h in holdings:
        price, status = quote(h.ticker)
        view, mv_raw = position_view(h, price, status)
        positions.append(view)
        if mv_raw is None:
            complete = False
        else:
            mv_sum = add(mv_sum, mv_raw)
            basis_sum = add(basis_sum, h.cost_basis)
    return {
        "cash_balance": float(cash_d),
        "total_value": money_float(add(cash_d, mv_sum)) if complete else None,
        "market_value": money_float(mv_sum) if complete else None,
        "unrealized_pnl": money_float(sub(mv_sum, basis_sum)) if complete else None,
        "valuation_complete": complete,
        "positions": positions,
    }


def total_value_if_usable(
    cash: float | Decimal,
    holdings: Iterable[Holding],
    usable_price: Callable[[str], float | None],
) -> Decimal | None:
    """Unrounded total value if every holding has a usable (live) price, else None."""
    total = dec(cash)
    for h in holdings:
        price = usable_price(h.ticker)
        if price is None:
            return None
        total = add(total, mul(h.quantity, dec(price)))
    return total
