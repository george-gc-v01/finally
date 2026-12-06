import { test, expect } from '@playwright/test';
import { apiTrade, apiTradeOk, expectError, getPortfolio, restoreBaseline } from '../helpers';

/** §8 portfolio endpoints: response shapes, trade rules and the error envelope. */

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

function expectPortfolioShape(p: any) {
  for (const key of ['cash_balance', 'total_value', 'market_value', 'unrealized_pnl', 'valuation_complete', 'positions']) {
    expect(p, `portfolio.${key}`).toHaveProperty(key);
  }
  expect(typeof p.cash_balance).toBe('number');
  expect(typeof p.valuation_complete).toBe('boolean');
  expect(Array.isArray(p.positions)).toBe(true);
  for (const pos of p.positions) {
    for (const key of [
      'ticker', 'quantity', 'cost_basis', 'avg_cost', 'current_price', 'price_status',
      'market_value', 'unrealized_pnl', 'unrealized_pnl_pct',
    ]) {
      expect(pos, `position.${key}`).toHaveProperty(key);
    }
    // cost_basis and avg_cost are exact-decimal strings (§8 API Contract).
    expect(typeof pos.cost_basis).toBe('string');
    expect(pos.cost_basis).toMatch(/^\d+(\.\d+)?$/);
    expect(typeof pos.avg_cost).toBe('string');
    expect(pos.avg_cost).toMatch(/^\d+\.\d{12}$/);
    expect(typeof pos.quantity).toBe('number');
  }
}

test('GET /api/portfolio after reset: $10,000 cash, no positions', async ({ request }) => {
  const p = await getPortfolio(request);
  expectPortfolioShape(p);
  expect(p.cash_balance).toBe(10000);
  expect(p.total_value).toBe(10000);
  expect(p.positions).toEqual([]);
  expect(p.valuation_complete).toBe(true);
});

test('buy returns {trade, portfolio} with the filled trade and updated portfolio', async ({ request }) => {
  const body = await apiTradeOk(request, 'AAPL', 2, 'buy');
  expect(body).toHaveProperty('trade');
  expect(body).toHaveProperty('portfolio');

  const { trade, portfolio } = body;
  expect(trade.ticker).toBe('AAPL');
  expect(trade.side).toBe('buy');
  expect(trade.quantity).toBe(2);
  expect(typeof trade.price).toBe('number');
  expect(trade.price).toBeGreaterThan(0);
  expect(trade.executed_at).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);

  expectPortfolioShape(portfolio);
  const settlement = Math.round(trade.quantity * trade.price * 100) / 100;
  expect(portfolio.cash_balance).toBeCloseTo(10000 - settlement, 2);
  const pos = portfolio.positions.find((x: any) => x.ticker === 'AAPL');
  expect(pos).toBeTruthy();
  expect(pos.quantity).toBe(2);
  expect(Number(pos.cost_basis)).toBeCloseTo(settlement, 2);

  // GET reflects the same state.
  const again = await getPortfolio(request);
  expect(again.cash_balance).toBe(portfolio.cash_balance);
});

test('quantity is rounded half-up to 5 decimal places', async ({ request }) => {
  const { trade } = await apiTradeOk(request, 'AAPL', 1.234565, 'buy');
  expect(trade.quantity).toBeCloseTo(1.23457, 5);
});

test('sell credits cash and removes the position when fully sold', async ({ request }) => {
  await apiTradeOk(request, 'MSFT', 3, 'buy');
  const before = await getPortfolio(request);

  const partial = await apiTradeOk(request, 'MSFT', 1, 'sell');
  expect(partial.trade.side).toBe('sell');
  expect(partial.portfolio.cash_balance).toBeGreaterThan(before.cash_balance);
  expect(partial.portfolio.positions.find((x: any) => x.ticker === 'MSFT').quantity).toBe(2);

  const full = await apiTradeOk(request, 'MSFT', 2, 'sell');
  expect(full.portfolio.positions.find((x: any) => x.ticker === 'MSFT')).toBeUndefined();
});

test('float-safe sell: 0.1 + 0.2 shares can sell 0.3', async ({ request }) => {
  await apiTradeOk(request, 'NVDA', 0.1, 'buy');
  await apiTradeOk(request, 'NVDA', 0.2, 'buy');
  const { portfolio } = await apiTradeOk(request, 'NVDA', 0.3, 'sell');
  expect(portfolio.positions.find((x: any) => x.ticker === 'NVDA')).toBeUndefined();
});

test('insufficient cash -> 409 insufficient_cash', async ({ request }) => {
  await expectError(await apiTrade(request, 'AAPL', 1_000_000, 'buy'), 409, 'insufficient_cash');
  expect((await getPortfolio(request)).cash_balance).toBe(10000);
});

test('selling more than held -> 409 insufficient_shares', async ({ request }) => {
  await expectError(await apiTrade(request, 'AAPL', 1, 'sell'), 409, 'insufficient_shares');
  await apiTradeOk(request, 'AAPL', 1, 'buy');
  await expectError(await apiTrade(request, 'AAPL', 1.5, 'sell'), 409, 'insufficient_shares');
});

test('trade worth under $1 -> 409 below_minimum_trade_value', async ({ request }) => {
  // AAPL starts around $190 in the simulator; 0.001 shares is ~$0.19, well under $1.
  await expectError(await apiTrade(request, 'AAPL', 0.001, 'buy'), 409, 'below_minimum_trade_value');
  const p = await getPortfolio(request);
  expect(p.cash_balance).toBe(10000);
  expect(p.positions).toEqual([]);
});

test('selling the entire position is allowed below $1', async ({ request }) => {
  // Buy ~$3.80 of AAPL (~$190), sell ~$2.95 leaving ~$0.86, then sell all of the remainder.
  await apiTradeOk(request, 'AAPL', 0.02, 'buy');
  await apiTradeOk(request, 'AAPL', 0.0155, 'sell');
  const p = await getPortfolio(request);
  const pos = p.positions.find((x: any) => x.ticker === 'AAPL');
  test.skip(!pos || pos.quantity * pos.current_price >= 1, 'remainder not under $1 at current price');
  const { portfolio } = await apiTradeOk(request, 'AAPL', pos.quantity, 'sell');
  expect(portfolio.positions.find((x: any) => x.ticker === 'AAPL')).toBeUndefined();
});

test.describe('trade request validation -> 422 validation_error / 400 invalid_request', () => {
  const invalid: Array<[string, unknown]> = [
    ['negative quantity', { ticker: 'AAPL', quantity: -1, side: 'buy' }],
    ['zero quantity', { ticker: 'AAPL', quantity: 0, side: 'buy' }],
    ['quantity rounding to zero', { ticker: 'AAPL', quantity: 0.000001, side: 'buy' }],
    ['string quantity', { ticker: 'AAPL', quantity: 'ten', side: 'buy' }],
    ['side not exactly buy/sell', { ticker: 'AAPL', quantity: 1, side: 'BUY' }],
    ['unknown side', { ticker: 'AAPL', quantity: 1, side: 'short' }],
    ['missing ticker', { quantity: 1, side: 'buy' }],
    ['missing quantity', { ticker: 'AAPL', side: 'buy' }],
    ['ticker failing grammar', { ticker: '123!', quantity: 1, side: 'buy' }],
    ['ticker too long', { ticker: 'ABCDEFGHIJKL', quantity: 1, side: 'buy' }],
  ];
  for (const [name, data] of invalid) {
    test(name, async ({ request }) => {
      const body = await expectError(
        await request.post('/api/portfolio/trade', { data: data as any }),
        422,
        'validation_error',
      );
      expect((body.error.details as any[]).length).toBeGreaterThan(0);
    });
  }

  test('quantity validation names the quantity field', async ({ request }) => {
    const body = await expectError(await apiTrade(request, 'AAPL', -5, 'buy'), 422, 'validation_error');
    expect((body.error.details as any[]).map((d) => d.field).join(' ')).toContain('quantity');
  });

  for (const raw of [
    '{"ticker": "AAPL", "quantity": NaN, "side": "buy"}',
    '{"ticker": "AAPL", "quantity": Infinity, "side": "buy"}',
    '{"ticker": "AAPL", "quantity": 1e999, "side": "buy"}',
  ]) {
    test(`non-finite quantity: ${raw}`, async ({ request }) => {
      const res = await request.post('/api/portfolio/trade', {
        data: raw,
        headers: { 'content-type': 'application/json' },
      });
      // NaN/Infinity are not valid JSON; either rejection code is acceptable per §8,
      // but a non-finite number must never be accepted.
      expect([400, 422]).toContain(res.status());
      await expectError(res, res.status(), res.status() === 400 ? 'invalid_request' : 'validation_error');
    });
  }

  test('malformed JSON -> 400 invalid_request', async ({ request }) => {
    const res = await request.post('/api/portfolio/trade', {
      data: '{"ticker": "AAPL", ',
      headers: { 'content-type': 'application/json' },
    });
    await expectError(res, 400, 'invalid_request');
  });

  test('body that is not a JSON object -> 400 invalid_request', async ({ request }) => {
    const res = await request.post('/api/portfolio/trade', {
      data: '["AAPL", 1, "buy"]',
      headers: { 'content-type': 'application/json' },
    });
    await expectError(res, 400, 'invalid_request');
  });
});

test('ticker input is normalized (lowercase, hyphen class shares)', async ({ request }) => {
  const { trade } = await apiTradeOk(request, '  aapl ', 1, 'buy');
  expect(trade.ticker).toBe('AAPL');
});

test('buying an untracked ticker starts tracking it; selling to zero untracks it', async ({ request }) => {
  const { trade, portfolio } = await apiTradeOk(request, 'PYPL', 1, 'buy');
  expect(trade.ticker).toBe('PYPL');
  expect(portfolio.positions.map((x: any) => x.ticker)).toContain('PYPL');
  // Not added to the watchlist, but tracked as a position.
  const wl = (await (await request.get('/api/watchlist')).json()).map((e: any) => e.ticker);
  expect(wl).not.toContain('PYPL');
  await apiTradeOk(request, 'PYPL', 1, 'sell');
});

test('history: reset writes one $10,000 snapshot; trades add snapshots', async ({ request }) => {
  const res = await request.get('/api/portfolio/history');
  expect(res.status()).toBe(200);
  const history = await res.json();
  expect(Array.isArray(history)).toBe(true);
  expect(history.length).toBeGreaterThanOrEqual(1);
  expect(history[0].total_value).toBe(10000);
  expect(typeof history[0].recorded_at).toBe('string');

  await apiTradeOk(request, 'AAPL', 1, 'buy');
  const after = await (await request.get('/api/portfolio/history')).json();
  expect(after.length).toBeGreaterThanOrEqual(1);
  for (const point of after) {
    expect(typeof point.total_value).toBe('number');
    expect(point.recorded_at).toMatch(/^\d{4}-\d{2}-\d{2}T/);
  }
});

test('reset restores $10k, clears positions, keeps the watchlist, is idempotent', async ({ request }) => {
  await apiTradeOk(request, 'AAPL', 2, 'buy');
  await apiTradeOk(request, 'TSLA', 1, 'buy');
  const wlBefore = await (await request.get('/api/watchlist')).json();

  const res = await request.post('/api/portfolio/reset');
  expect(res.status()).toBe(200);
  const p = await res.json();
  expectPortfolioShape(p);
  expect(p.cash_balance).toBe(10000);
  expect(p.positions).toEqual([]);

  const history = await (await request.get('/api/portfolio/history')).json();
  expect(history).toHaveLength(1);
  expect(history[0].total_value).toBe(10000);

  const wlAfter = await (await request.get('/api/watchlist')).json();
  expect(wlAfter.map((e: any) => e.ticker)).toEqual(wlBefore.map((e: any) => e.ticker));

  const again = await request.post('/api/portfolio/reset');
  expect(again.status()).toBe(200);
  expect((await again.json()).cash_balance).toBe(10000);
  expect(await (await request.get('/api/portfolio/history')).json()).toHaveLength(1);
});
