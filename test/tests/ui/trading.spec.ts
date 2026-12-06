import { test, expect, type Page } from '@playwright/test';
import { apiTradeOk, getPortfolio, openApp, parseNumber, readNumber, restoreBaseline } from '../helpers';

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

async function trade(page: Page, ticker: string, quantity: string, side: 'buy' | 'sell') {
  await page.getByTestId('trade-ticker').fill(ticker);
  await page.getByTestId('trade-quantity').fill(quantity);
  const response = page.waitForResponse(
    (r) => r.url().endsWith('/api/portfolio/trade') && r.request().method() === 'POST',
  );
  await page.getByTestId(side === 'buy' ? 'trade-buy' : 'trade-sell').click();
  return response;
}

test('buy shares: cash decreases, position appears, portfolio updates', async ({ page, request }) => {
  await openApp(page);
  const res = await trade(page, 'AAPL', '2', 'buy');
  expect(res.status()).toBe(200);
  const { trade: filled } = await res.json();

  const row = page.getByTestId('position-row-AAPL');
  await expect(row).toBeVisible();
  await expect(row).toContainText('AAPL');

  const expectedCash = 10000 - Math.round(filled.quantity * filled.price * 100) / 100;
  await expect.poll(async () => parseNumber(await page.getByTestId('cash-balance').textContent())).toBeCloseTo(expectedCash, 2);
  // AAPL is ~$190 in the simulator: 2 shares cost far less than $1,000.
  expect(expectedCash).toBeLessThan(10000);
  expect(expectedCash).toBeGreaterThan(9000);

  // Total value = cash + live market value, so it stays near $10k (prices move only slightly).
  const total = await readNumber(page, 'total-value');
  expect(total).toBeGreaterThan(9900);
  expect(total).toBeLessThan(10100);

  // No inline error after a successful trade (absent, hidden or empty).
  const err = page.getByTestId('trade-error');
  expect((await err.count()) === 0 || !(await err.isVisible()) || ((await err.textContent()) ?? '').trim() === '').toBe(true);

  const p = await getPortfolio(request);
  expect(p.positions.find((x: any) => x.ticker === 'AAPL')?.quantity).toBe(2);
});

test('sell shares: cash increases, position updates, then disappears', async ({ page, request }) => {
  await apiTradeOk(request, 'MSFT', 5, 'buy');
  await openApp(page);
  await expect(page.getByTestId('position-row-MSFT')).toBeVisible();
  const cashBefore = await readNumber(page, 'cash-balance');

  const partial = await trade(page, 'MSFT', '2', 'sell');
  expect(partial.status()).toBe(200);
  await expect.poll(async () => parseNumber(await page.getByTestId('cash-balance').textContent())).toBeGreaterThan(cashBefore);
  await expect(page.getByTestId('position-row-MSFT')).toBeVisible();
  await expect.poll(async () => parseNumber(await page.getByTestId('position-qty-MSFT').textContent())).toBe(3);
  expect((await getPortfolio(request)).positions.find((x: any) => x.ticker === 'MSFT')?.quantity).toBe(3);

  const full = await trade(page, 'MSFT', '3', 'sell');
  expect(full.status()).toBe(200);
  await expect(page.getByTestId('position-row-MSFT')).toHaveCount(0);
  expect((await getPortfolio(request)).positions).toEqual([]);
});

test('trade below $1 is rejected with an inline error', async ({ page, request }) => {
  await openApp(page);
  // 0.001 AAPL is ~$0.19: a clear margin under the $1 minimum.
  const res = await trade(page, 'AAPL', '0.001', 'buy');
  expect(res.status()).toBe(409);
  const body = await res.json();
  expect(body.error.code).toBe('below_minimum_trade_value');

  const err = page.getByTestId('trade-error');
  await expect(err).toBeVisible();
  await expect(err).toHaveText(body.error.message);

  await expect(page.getByTestId('position-row-AAPL')).toHaveCount(0);
  expect(await readNumber(page, 'cash-balance')).toBe(10000);
  expect((await getPortfolio(request)).cash_balance).toBe(10000);
});

test('trade error for insufficient shares is shown inline', async ({ page }) => {
  await openApp(page);
  const res = await trade(page, 'TSLA', '1', 'sell');
  expect(res.status()).toBe(409);
  const body = await res.json();
  await expect(page.getByTestId('trade-error')).toHaveText(body.error.message);
});

test('trading a ticker that is not on the watchlist works', async ({ page, request }) => {
  await openApp(page);
  const res = await trade(page, 'PYPL', '1', 'buy');
  expect(res.status()).toBe(200);
  await expect(page.getByTestId('position-row-PYPL')).toBeVisible();
  // Not added to the watchlist.
  await expect(page.getByTestId('watchlist-row-PYPL')).toHaveCount(0);
  // Its price streams in the positions table (no placeholder forever).
  await expect.poll(async () => parseNumber(await page.getByTestId('total-value').textContent())).not.toBeNull();
  await apiTradeOk(request, 'PYPL', 1, 'sell');
});
