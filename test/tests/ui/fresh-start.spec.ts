import { test, expect } from '@playwright/test';
import { DEFAULT_TICKERS, parseNumber, readNumber, restoreBaseline } from '../helpers';

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

test('fresh start: default watchlist, $10k, streaming prices, Simulator / connected / market open', async ({ page }) => {
  await page.goto('/');

  for (const t of DEFAULT_TICKERS) {
    await expect(page.getByTestId(`watchlist-row-${t}`)).toBeVisible();
  }

  expect(await readNumber(page, 'cash-balance')).toBe(10000);
  // No positions, so total value equals cash.
  expect(await readNumber(page, 'total-value')).toBe(10000);

  await expect(page.getByTestId('status-dot')).toHaveAttribute('data-state', 'connected', { timeout: 20_000 });
  await expect(page.getByTestId('provider-name')).toHaveText(/simulator/i);
  await expect(page.getByTestId('market-badge')).toHaveText(/market open/i);

  // Every default ticker shows a real price (simulator prices are never pending for long).
  for (const t of DEFAULT_TICKERS) {
    await expect
      .poll(async () => parseNumber(await page.getByTestId(`price-${t}`).textContent()), { message: `price-${t}` })
      .toBeGreaterThan(0);
  }

  // Prices stream: at least one of the default tickers changes its displayed price.
  const snapshot = async () =>
    Promise.all(DEFAULT_TICKERS.map(async (t) => (await page.getByTestId(`price-${t}`).textContent())?.trim()));
  const first = await snapshot();
  await expect
    .poll(async () => (await snapshot()).some((p, i) => p !== first[i]), {
      message: 'some price should change within 15s',
      timeout: 15_000,
    })
    .toBe(true);
});
