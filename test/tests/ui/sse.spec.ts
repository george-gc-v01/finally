import { test, expect } from '@playwright/test';
import { DEFAULT_TICKERS, openApp, parseNumber, restoreBaseline } from '../helpers';

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

test('SSE resilience: dropping the stream leaves connected, restoring it recovers and prices resume', async ({ page }) => {
  // Neither page.route nor context.setOffline cuts an EventSource that is
  // already open in Chromium (they only affect new requests). So record the
  // page's EventSource instances, and to "drop" the stream close the live one
  // and fire the error event a dropped connection would. Every reconnect
  // attempt then genuinely fails at the network layer through page.route.
  await page.addInitScript(() => {
    const Native = window.EventSource;
    const instances: EventSource[] = [];
    (window as any).__e2eEventSources = instances;
    (window as any).EventSource = class extends Native {
      constructor(url: string | URL, init?: EventSourceInit) {
        super(url, init);
        instances.push(this);
      }
    };
  });
  await openApp(page);
  const dot = page.getByTestId('status-dot');

  await page.route('**/api/stream/prices', (route) => route.abort('internetdisconnected'));
  await page.evaluate(() => {
    for (const es of (window as any).__e2eEventSources as EventSource[]) {
      if (es.readyState !== EventSource.CLOSED) {
        es.close();
        es.dispatchEvent(new Event('error'));
      }
    }
  });

  await expect(dot).not.toHaveAttribute('data-state', 'connected', { timeout: 15_000 });
  await expect(dot).toHaveAttribute('data-state', /^(reconnecting|disconnected)$/);

  // Last-known prices stay visible while disconnected (never replaced by blanks).
  expect(parseNumber(await page.getByTestId('price-AAPL').textContent())).not.toBeNull();

  // Restore the connection.
  await page.unroute('**/api/stream/prices');

  await expect(dot).toHaveAttribute('data-state', 'connected', { timeout: 30_000 });

  // Prices resume: some displayed price changes after the reconnect.
  const snapshot = () =>
    Promise.all(DEFAULT_TICKERS.map(async (t) => (await page.getByTestId(`price-${t}`).textContent())?.trim()));
  const first = await snapshot();
  await expect
    .poll(async () => (await snapshot()).some((p, i) => p !== first[i]), { timeout: 15_000 })
    .toBe(true);
});

test('SSE stream contract: full snapshots with provider, market and every tracked ticker', async ({ page }) => {
  await page.goto('/');
  const event = await page.evaluate(
    () =>
      new Promise<any>((resolve, reject) => {
        const es = new EventSource('/api/stream/prices');
        const timer = setTimeout(() => {
          es.close();
          reject(new Error('no SSE event within 10s'));
        }, 10_000);
        es.onmessage = (e) => {
          clearTimeout(timer);
          es.close();
          resolve(JSON.parse(e.data));
        };
      }),
  );
  expect(event.provider).toEqual({ name: 'simulator', status: 'connected' });
  expect(event.market).toEqual({ state: 'open', session: 'regular' });
  for (const t of DEFAULT_TICKERS) {
    const p = event.prices[t];
    expect(p, t).toBeTruthy();
    expect(p.ticker).toBe(t);
    expect(p.status).toBe('live');
    expect(typeof p.price).toBe('number');
    expect(['up', 'down', 'flat']).toContain(p.direction);
    for (const k of [
      'previous_price', 'change', 'change_percent', 'previous_close', 'daily_change_percent',
      'source', 'source_timestamp', 'received_at', 'age_seconds',
    ]) {
      expect(p, `${t}.${k}`).toHaveProperty(k);
    }
  }
});

test('SSE heartbeat: events keep arriving at least every 5 seconds', async ({ page }) => {
  await page.goto('/');
  const gaps = await page.evaluate(
    () =>
      new Promise<number[]>((resolve) => {
        const times: number[] = [];
        const es = new EventSource('/api/stream/prices');
        es.onmessage = () => {
          times.push(Date.now());
          if (times.length >= 4) {
            es.close();
            resolve(times.slice(1).map((t, i) => t - times[i]));
          }
        };
        setTimeout(() => {
          es.close();
          resolve(times.slice(1).map((t, i) => t - times[i]));
        }, 16_000);
      }),
  );
  expect(gaps.length).toBeGreaterThanOrEqual(3);
  for (const g of gaps) expect(g).toBeLessThanOrEqual(5_500);
});
