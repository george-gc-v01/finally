import { expect, type APIRequestContext, type APIResponse, type Page } from '@playwright/test';

/** PLAN.md §7 default seed watchlist. */
export const DEFAULT_TICKERS = [
  'AAPL', 'GOOGL', 'MSFT', 'AMZN', 'TSLA', 'NVDA', 'META', 'JPM', 'V', 'NFLX',
] as const;

export type ErrorEnvelope = {
  error: { code: string; message: string; details: unknown };
};

/**
 * Restore the known starting state: $10k cash, no positions/trades/chat
 * (POST /api/portfolio/reset), and exactly the default watchlist (reset keeps
 * the watchlist, so tests that change it are undone here too).
 */
export async function restoreBaseline(request: APIRequestContext): Promise<void> {
  const reset = await request.post('/api/portfolio/reset');
  expect(reset.status(), `reset failed: ${await reset.text()}`).toBe(200);

  const wl = await request.get('/api/watchlist');
  expect(wl.status()).toBe(200);
  const current: string[] = (await wl.json()).map((e: { ticker: string }) => e.ticker);

  for (const t of current) {
    if (!(DEFAULT_TICKERS as readonly string[]).includes(t)) {
      const del = await request.delete(`/api/watchlist/${encodeURIComponent(t)}`);
      expect([204, 404]).toContain(del.status());
    }
  }
  for (const t of DEFAULT_TICKERS) {
    if (!current.includes(t)) {
      const add = await request.post('/api/watchlist', { data: { ticker: t } });
      expect([201, 409]).toContain(add.status());
    }
  }
}

export async function apiTrade(
  request: APIRequestContext,
  ticker: string,
  quantity: number,
  side: 'buy' | 'sell',
): Promise<APIResponse> {
  return request.post('/api/portfolio/trade', { data: { ticker, quantity, side } });
}

/** Trade that must succeed; returns the parsed `{trade, portfolio}` body. */
export async function apiTradeOk(
  request: APIRequestContext,
  ticker: string,
  quantity: number,
  side: 'buy' | 'sell',
): Promise<any> {
  const res = await apiTrade(request, ticker, quantity, side);
  expect(res.status(), `trade ${side} ${quantity} ${ticker}: ${await res.text()}`).toBe(200);
  return res.json();
}

export async function getPortfolio(request: APIRequestContext): Promise<any> {
  const res = await request.get('/api/portfolio');
  expect(res.status()).toBe(200);
  return res.json();
}

/** Assert a §8 error envelope with the given status and code; returns the body. */
export async function expectError(
  res: APIResponse,
  status: number,
  code: string,
): Promise<ErrorEnvelope> {
  const text = await res.text();
  expect(res.status(), `expected ${status} ${code}, got ${res.status()}: ${text}`).toBe(status);
  expect(res.headers()['content-type'] ?? '').toContain('application/json');
  const body = JSON.parse(text) as ErrorEnvelope;
  expect(body).toHaveProperty('error');
  expect(body.error.code).toBe(code);
  expect(typeof body.error.message).toBe('string');
  expect(body.error.message.length).toBeGreaterThan(0);
  if (code === 'validation_error') {
    expect(Array.isArray(body.error.details)).toBe(true);
    for (const d of body.error.details as any[]) {
      expect(d).toHaveProperty('field');
      expect(d).toHaveProperty('problem');
    }
  } else {
    expect(body.error.details).toBeNull();
  }
  return body;
}

/**
 * Parse a displayed money/number string such as "$10,000.00" or "-$12.40".
 * Returns null for placeholders like "—".
 */
export function parseNumber(text: string | null | undefined): number | null {
  if (!text) return null;
  const firstDigit = text.search(/\d/);
  const prefix = firstDigit >= 0 ? text.slice(0, firstDigit) : text;
  const negative = /[-−]/.test(prefix) || /^\s*\(.*\)\s*$/.test(text);
  const cleaned = text.replace(/[^0-9.]/g, '');
  if (!/\d/.test(cleaned)) return null;
  const n = Number(cleaned);
  if (!Number.isFinite(n)) return null;
  return negative ? -n : n;
}

/** Read a numeric value from a data-testid element (waits until it parses). */
export async function readNumber(page: Page, testId: string): Promise<number> {
  let value: number | null = null;
  await expect
    .poll(async () => {
      value = parseNumber(await page.getByTestId(testId).textContent());
      return value;
    }, { message: `${testId} should show a number` })
    .not.toBeNull();
  return value as unknown as number;
}

/** Open the app and wait until the SSE stream is connected and prices are flowing. */
export async function openApp(page: Page): Promise<void> {
  await page.goto('/');
  await expect(page.getByTestId('status-dot')).toHaveAttribute('data-state', 'connected', { timeout: 20_000 });
  await expect
    .poll(async () => parseNumber(await page.getByTestId('price-AAPL').textContent()), {
      message: 'AAPL should show a streamed price',
      timeout: 20_000,
    })
    .not.toBeNull();
}
