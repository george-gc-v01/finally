import { test, expect, type Page } from '@playwright/test';
import { getPortfolio, openApp, restoreBaseline } from '../helpers';

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

async function sendChat(page: Page, text: string) {
  await page.getByTestId('chat-input').fill(text);
  const response = page.waitForResponse((r) => r.url().endsWith('/api/chat') && r.request().method() === 'POST');
  await page.getByTestId('chat-send').click();
  const res = await response;
  expect(res.status()).toBe(200);
  return res.json();
}

test('AI chat (mock): "buy 1 AAPL" executes and appears inline', async ({ page, request }) => {
  await openApp(page);
  const body = await sendChat(page, 'buy 1 AAPL');
  expect(body.actions[0].status).toBe('executed');

  await expect(page.locator('[data-testid="chat-message"][data-role="assistant"]').filter({ hasText: 'Buying 1 AAPL.' })).toBeVisible();
  const action = page.getByTestId('chat-action');
  await expect(action).toHaveCount(1);
  await expect(action).toHaveAttribute('data-status', 'executed');
  await expect(action).toContainText('AAPL');
  await expect(action).toHaveAttribute('data-type', 'trade');

  // The executed trade refreshes the portfolio.
  await expect(page.getByTestId('position-row-AAPL')).toBeVisible();
  expect((await getPortfolio(request)).positions.find((x: any) => x.ticker === 'AAPL')?.quantity).toBe(1);
});

test('AI chat (mock): "I don\'t want to buy AAPL" executes nothing', async ({ page, request }) => {
  await openApp(page);
  const body = await sendChat(page, "I don't want to buy AAPL");
  expect(body.actions).toEqual([]);

  await expect(page.locator('[data-testid="chat-message"][data-role="assistant"]').filter({ hasText: body.message })).toBeVisible();
  await expect(page.getByTestId('chat-action')).toHaveCount(0);
  await expect(page.getByTestId('position-row-AAPL')).toHaveCount(0);
  expect((await getPortfolio(request)).positions).toEqual([]);
});

test('AI chat (mock): a failed action is shown inline with its error', async ({ page }) => {
  await openApp(page);
  const body = await sendChat(page, 'sell 5 AAPL');
  expect(body.actions[0].status).toBe('failed');

  const action = page.getByTestId('chat-action');
  await expect(action).toHaveAttribute('data-status', 'failed');
  await expect(action).toContainText(body.actions[0].error.message);
});

test('AI chat shows a loading indicator and keeps the conversation', async ({ page }) => {
  await openApp(page);
  // Delay the response so the pending state is observable.
  await page.route('**/api/chat', async (route) => {
    await new Promise((r) => setTimeout(r, 1500));
    await route.continue();
  });
  await page.getByTestId('chat-input').fill('hello');
  await page.getByTestId('chat-send').click();
  await expect(page.getByTestId('chat-loading')).toBeVisible();
  await expect(page.locator('[data-testid="chat-message"][data-role="assistant"]').filter({ hasText: 'This is a mock response from FinAlly.' })).toBeVisible();
  await page.unroute('**/api/chat');

  await sendChat(page, 'hello again');
  await expect(page.locator('[data-testid="chat-message"][data-role="assistant"]').filter({ hasText: 'This is a mock response from FinAlly.' })).toHaveCount(2);
});
