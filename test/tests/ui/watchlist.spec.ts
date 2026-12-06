import { test, expect } from '@playwright/test';
import { openApp, parseNumber, restoreBaseline } from '../helpers';

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

test.afterAll(async ({ request }) => {
  await restoreBaseline(request);
});

/*
 * §10 defines no test ids for the watchlist add/remove controls; these use the
 * extra ids provided by frontend-engineer: watchlist-input,
 * watchlist-add and watchlist-remove-{TICKER} (visible on row hover).
 */
test('add and remove a ticker from the watchlist (UI controls)', async ({ page, request }) => {
  await openApp(page);
  await expect(page.getByTestId('watchlist-row-PYPL')).toHaveCount(0);

  await page.getByTestId('watchlist-input').fill('pypl');
  await page.getByTestId('watchlist-add').click();

  const row = page.getByTestId('watchlist-row-PYPL');
  await expect(row).toBeVisible();
  // The new ticker gets a streamed price.
  await expect.poll(async () => parseNumber(await page.getByTestId('price-PYPL').textContent())).toBeGreaterThan(0);
  expect((await (await request.get('/api/watchlist')).json()).map((e: any) => e.ticker)).toContain('PYPL');

  await row.hover();
  await page.getByTestId('watchlist-remove-PYPL').click();
  await expect(page.getByTestId('watchlist-row-PYPL')).toHaveCount(0);
  expect((await (await request.get('/api/watchlist')).json()).map((e: any) => e.ticker)).not.toContain('PYPL');
});

test('add and remove a ticker via the AI chat (mock)', async ({ page }) => {
  await openApp(page);

  await page.getByTestId('chat-input').fill('add PYPL');
  await page.getByTestId('chat-send').click();
  await expect(page.getByTestId('watchlist-row-PYPL')).toBeVisible();

  await page.getByTestId('chat-input').fill('remove PYPL');
  await page.getByTestId('chat-send').click();
  await expect(page.getByTestId('watchlist-row-PYPL')).toHaveCount(0);
});

test('watchlist changes made elsewhere appear after reload', async ({ page, request }) => {
  await openApp(page);
  expect((await request.post('/api/watchlist', { data: { ticker: 'DIS' } })).status()).toBe(201);
  await page.reload();
  await expect(page.getByTestId('watchlist-row-DIS')).toBeVisible();

  expect((await request.delete('/api/watchlist/DIS')).status()).toBe(204);
  await page.reload();
  await expect(page.getByTestId('watchlist-row-DIS')).toHaveCount(0);
});
