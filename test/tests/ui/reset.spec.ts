import { test, expect } from '@playwright/test';
import { apiTradeOk, getPortfolio, openApp, readNumber, restoreBaseline } from '../helpers';

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

test('reset with the inline confirm restores $10k and empties the positions table', async ({ page, request }) => {
  await openApp(page);

  // Trade through the UI first.
  await page.getByTestId('trade-ticker').fill('AAPL');
  await page.getByTestId('trade-quantity').fill('3');
  await page.getByTestId('trade-buy').click();
  await expect(page.getByTestId('position-row-AAPL')).toBeVisible();
  await apiTradeOk(request, 'GOOGL', 2, 'buy');
  await page.reload();
  await expect(page.getByTestId('position-row-GOOGL')).toBeVisible();
  expect(await readNumber(page, 'cash-balance')).toBeLessThan(10000);

  const button = page.getByTestId('reset-button');
  await button.click();
  // Inline two-step confirm, not a browser dialog.
  await expect(button).toHaveText(/confirm/i);
  // Nothing has been reset yet.
  expect((await getPortfolio(request)).positions.length).toBe(2);

  const resetResponse = page.waitForResponse(
    (r) => r.url().endsWith('/api/portfolio/reset') && r.request().method() === 'POST',
  );
  await button.click();
  expect((await resetResponse).status()).toBe(200);

  await expect(page.locator('[data-testid^="position-row-"]')).toHaveCount(0);
  await expect.poll(() => readNumber(page, 'cash-balance')).toBe(10000);
  await expect.poll(() => readNumber(page, 'total-value')).toBe(10000);
  // Watchlist is kept.
  await expect(page.getByTestId('watchlist-row-AAPL')).toBeVisible();
  // Chat panel is cleared.
  await expect(page.getByTestId('chat-message')).toHaveCount(0);
});

test('the reset confirm expires after ~3 seconds without a second click', async ({ page, request }) => {
  await apiTradeOk(request, 'AAPL', 1, 'buy');
  await openApp(page);
  const button = page.getByTestId('reset-button');
  await button.click();
  await expect(button).toHaveText(/confirm/i);
  await expect(button).not.toHaveText(/confirm/i, { timeout: 6_000 });
  // The confirm lapsed without a second click, so nothing was reset.
  expect((await getPortfolio(request)).positions.length).toBe(1);
});
