"""Portfolio, trade and watchlist services (PLAN.md §6, §8).

Mutations: validate input → optional pre-lock symbol lookup (no side effects)
→ take the coordinator lock → epoch check → recheck rules → one SQLite
transaction → reconcile (runs to completion even if the request is cancelled).
"""

from __future__ import annotations

import logging
from decimal import Decimal

from app.context import AppContext
from app.db import repository as repo
from app.db import to_iso, utc_now
from app.errors import ApiError, not_found, validation_error
from app.market import LookupResult, ProviderUnavailableError
from app.market.symbols import normalize_ticker

from .money import (
    ONE_DOLLAR,
    QTY_STEP,
    add,
    basis12,
    cents,
    dec,
    div,
    fmt_money,
    is_finite_number,
    mul,
    qty5,
    sub,
)
from .valuation import Holding, total_value_if_usable, value_portfolio

logger = logging.getLogger(__name__)

PROVIDER_UNAVAILABLE_MSG = "Couldn't reach the market data provider — try again"


# --------------------------------------------------------------------- inputs


def parse_quantity(raw: object) -> Decimal:
    if not is_finite_number(raw):
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            raise validation_error("quantity", "must be a finite number")
        raise validation_error("quantity", "must be a number")
    if raw <= 0:
        raise validation_error("quantity", "must be > 0")
    q = qty5(dec(raw))
    if q < QTY_STEP:
        raise validation_error("quantity", "must be at least 0.00001 after rounding")
    return q


def parse_side(raw: object) -> str:
    if raw not in ("buy", "sell"):
        raise validation_error("side", "must be 'buy' or 'sell'")
    return raw  # type: ignore[return-value]


# -------------------------------------------------------------------- lookups


async def lookup_symbol(ctx: AppContext, ticker: str) -> LookupResult:
    """Side-effect-free validation + provisional quote, or 404 / 503."""
    try:
        results = await ctx.lookup.lookup([ticker])
    except ProviderUnavailableError as exc:
        logger.warning("Symbol lookup failed for %s: %s", ticker, exc)
        raise ApiError(503, "provider_unavailable", PROVIDER_UNAVAILABLE_MSG) from exc
    r = results.get(ticker)
    if r is None or not r.supported:
        raise ApiError(404, "unknown_symbol", f"{ticker} is not a supported US stock or ETF")
    return r


# ---------------------------------------------------------------- read models


def _holdings(conn) -> list[Holding]:
    return [Holding.from_row(p) for p in repo.list_positions(conn)]


def _quote_fn(ctx: AppContext):
    now = ctx.cache.now()

    def quote(ticker: str) -> tuple[float | None, str]:
        d = ctx.cache.serialize(ticker, now)
        if d is None:
            return None, "pending"
        return d["price"], d["status"]

    return quote


def get_portfolio(ctx: AppContext) -> dict:
    with ctx.db.read() as conn:
        cash = repo.get_cash_balance(conn)
        holdings = _holdings(conn)
    return value_portfolio(cash, holdings, _quote_fn(ctx))


def watchlist_item(ctx: AppContext, ticker: str) -> dict:
    d = ctx.cache.serialize(ticker) or {}
    return {
        "ticker": ticker,
        "price": d.get("price"),
        "previous_price": d.get("previous_price"),
        "previous_close": d.get("previous_close"),
        "daily_change_percent": d.get("daily_change_percent"),
        "baseline_status": d.get("baseline_status", "pending"),
        "direction": d.get("direction", "flat"),
        "status": d.get("status", "pending"),
        "age_seconds": d.get("age_seconds"),
    }


def get_watchlist(ctx: AppContext) -> list[dict]:
    with ctx.db.read() as conn:
        tickers = repo.list_watchlist_tickers(conn)
    return [watchlist_item(ctx, t) for t in tickers]


def get_history(ctx: AppContext) -> list[dict]:
    with ctx.db.read() as conn:
        snaps = repo.get_snapshot_history(conn)
    return [{"total_value": s.total_value, "recorded_at": s.recorded_at} for s in snaps]


def market_summary(ctx: AppContext) -> dict:
    return {
        "provider": {"name": ctx.cache.provider_name, "status": ctx.cache.provider_status},
        "market": ctx.cache.market_status().to_dict(),
    }


# ---------------------------------------------------------------------- trade


def _price_unavailable(ticker: str) -> ApiError:
    return ApiError(409, "price_unavailable_or_stale",
                    f"No fresh price for {ticker} right now — try again in a moment")


async def execute_trade(
    ctx: AppContext,
    ticker: object,
    quantity: object,
    side: object,
    *,
    expected_epoch: int | None = None,
) -> dict:
    t = normalize_ticker(ticker)
    q = parse_quantity(quantity)
    s = parse_side(side)
    cache, coord = ctx.cache, ctx.coordinator

    # Buys of untracked tickers: request-local provisional lookup, no side effects.
    lookup: LookupResult | None = None
    try:
        if s == "buy" and not cache.is_tracked(t):
            lookup = await lookup_symbol(ctx, t)

        async with coord.lock:
            coord.check_epoch(expected_epoch)
            tracked = cache.is_tracked(t)
            price = cache.usable_price(t) if tracked else None
            if price is None and lookup is not None and cache.is_lookup_eligible(lookup):
                price = lookup.price
            if s == "buy" and not tracked and coord.tracked_count() >= coord.max_tracked:
                raise ApiError(409, "tracking_limit_reached",
                               f"Can't track more than {coord.max_tracked} tickers")
            if s == "buy" and price is None and not tracked and lookup is None:
                # Became untracked between the check and the lock: look up is required.
                raise _price_unavailable(t)

            with ctx.db.transaction() as conn:
                trade_row, holdings, cash = _apply_trade(conn, t, q, s, price)
                fill_price = trade_row.price
                total = total_value_if_usable(
                    cash, holdings,
                    lambda x: fill_price if x == t else cache.usable_price(x),
                )
                if total is not None:
                    repo.upsert_trade_snapshot(conn, cents(total),
                                               recorded_at=trade_row.executed_at)
                else:
                    logger.info("Trade %s %s committed without a snapshot: a holding has "
                                "no usable price", s, t)
            await coord.reconcile({t: lookup} if lookup is not None else None)
    finally:
        lookup = None  # discard request-local provisional data

    return {
        "trade": {
            "ticker": trade_row.ticker,
            "side": trade_row.side,
            "quantity": trade_row.quantity,
            "price": trade_row.price,
            "executed_at": trade_row.executed_at,
        },
        "portfolio": get_portfolio(ctx),
    }


def _apply_trade(conn, ticker: str, q: Decimal, side: str, price: float | None):
    """Business rules + writes inside the caller's transaction."""
    cash = cents(dec(repo.get_cash_balance(conn)))
    pos = repo.get_position(conn, ticker)
    held = qty5(dec(pos.quantity)) if pos else Decimal(0)
    basis = Decimal(pos.cost_basis) if pos else Decimal(0)

    if side == "sell" and q > held:
        raise ApiError(409, "insufficient_shares",
                       f"Insufficient shares: trying to sell {q.normalize():f} {ticker}, "
                       f"have {held.normalize():f}")
    if price is None:
        raise _price_unavailable(ticker)

    notional = mul(q, dec(price))
    settlement = cents(notional)
    full_sale = side == "sell" and q == held
    if notional < ONE_DOLLAR and not full_sale:
        raise ApiError(409, "below_minimum_trade_value",
                       f"Minimum trade value is $1 (this trade is worth "
                       f"{fmt_money(notional)})")

    if side == "buy":
        if settlement > cash:
            raise ApiError(409, "insufficient_cash",
                           f"Insufficient cash: need {fmt_money(settlement)}, "
                           f"have {fmt_money(cash)}")
        new_cash = sub(cash, settlement)
        new_qty = qty5(add(held, q))
        new_basis = add(basis, settlement)
        repo.upsert_position(conn, ticker, new_qty, new_basis)
    else:
        new_cash = add(cash, settlement)
        remaining = qty5(sub(held, q))
        if full_sale or remaining < QTY_STEP:
            repo.delete_position(conn, ticker)
        else:
            new_basis = basis12(div(mul(basis, remaining), held))
            repo.upsert_position(conn, ticker, remaining, new_basis)
    repo.set_cash_balance(conn, new_cash)
    trade = repo.insert_trade(conn, ticker, side, q, price)
    holdings = _holdings(conn)
    return trade, holdings, new_cash


# ------------------------------------------------------------------ watchlist


async def add_to_watchlist(ctx: AppContext, ticker: object, *,
                           expected_epoch: int | None = None) -> dict:
    t = normalize_ticker(ticker)
    coord = ctx.coordinator

    def check_rules(conn) -> bool:
        """Raises already_exists / tracking_limit_reached; returns whether t is tracked."""
        if repo.watchlist_contains(conn, t):
            raise ApiError(409, "already_exists", f"{t} is already on the watchlist")
        tracked = repo.get_tracked_tickers(conn)
        if t not in tracked and len(tracked) >= coord.max_tracked:
            raise ApiError(409, "tracking_limit_reached",
                           f"Can't track more than {coord.max_tracked} tickers")
        return t in tracked

    with ctx.db.read() as conn:
        already_tracked = check_rules(conn)

    lookup: LookupResult | None = None
    try:
        if not already_tracked:
            lookup = await lookup_symbol(ctx, t)
        async with coord.lock:
            coord.check_epoch(expected_epoch)
            with ctx.db.transaction() as conn:
                check_rules(conn)
                repo.add_watchlist_ticker(conn, t, added_at=to_iso(utc_now()))
            await coord.reconcile({t: lookup} if lookup is not None else None)
    finally:
        lookup = None
    return watchlist_item(ctx, t)


async def remove_from_watchlist(ctx: AppContext, ticker: object, *,
                                expected_epoch: int | None = None) -> None:
    t = normalize_ticker(ticker)
    coord = ctx.coordinator
    async with coord.lock:
        coord.check_epoch(expected_epoch)
        with ctx.db.transaction() as conn:
            removed = repo.remove_watchlist_ticker(conn, t)
        if not removed:
            raise not_found(f"{t} is not on the watchlist")
        await coord.reconcile()


# ---------------------------------------------------------------------- reset


async def reset_portfolio(ctx: AppContext) -> dict:
    coord = ctx.coordinator
    async with coord.lock:
        with ctx.db.transaction() as conn:
            repo.reset_portfolio(conn)
        coord.bump_epoch()
        await coord.reconcile()
    return get_portfolio(ctx)


# ------------------------------------------------------------------ snapshots


async def record_periodic_snapshot(ctx: AppContext) -> bool:
    """Write the periodic snapshot (inside the coordinator lock) if every holding
    has a usable price; otherwise skip and log. Returns True if written."""
    async with ctx.coordinator.lock:
        with ctx.db.transaction() as conn:
            cash = repo.get_cash_balance(conn)
            holdings = _holdings(conn)
            total = total_value_if_usable(cash, holdings, ctx.cache.usable_price)
            if total is None:
                logger.info("Periodic snapshot skipped: a holding has no usable price")
                return False
            return repo.insert_periodic_snapshot(conn, cents(total))
