import { test, expect } from '@playwright/test';
import { DEFAULT_TICKERS, apiTradeOk, expectError, getPortfolio, restoreBaseline } from '../helpers';

/** §8 watchlist endpoints and §6 ticker normalization / tracking cap. */

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

test.afterAll(async ({ request }) => {
  await restoreBaseline(request);
});

const ENTRY_KEYS = [
  'ticker', 'price', 'previous_price', 'previous_close', 'daily_change_percent', 'direction', 'status', 'age_seconds',
];

test('GET /api/watchlist lists the default tickers in insertion order with price fields', async ({ request }) => {
  const res = await request.get('/api/watchlist');
  expect(res.status()).toBe(200);
  const list = await res.json();
  expect(list.map((e: any) => e.ticker)).toEqual([...DEFAULT_TICKERS]);
  for (const e of list) {
    for (const k of ENTRY_KEYS) expect(e, `${e.ticker}.${k}`).toHaveProperty(k);
    expect(['pending', 'live', 'stale']).toContain(e.status);
    if (e.status !== 'pending') expect(typeof e.price).toBe('number');
  }
});

test('POST adds a normalized ticker (201) and DELETE removes it (204)', async ({ request }) => {
  const res = await request.post('/api/watchlist', { data: { ticker: ' pypl ' } });
  expect(res.status(), await res.text()).toBe(201);
  const entry = await res.json();
  expect(entry.ticker).toBe('PYPL');
  for (const k of ENTRY_KEYS) expect(entry).toHaveProperty(k);
  // Simulator seeds a price immediately.
  expect(typeof entry.price).toBe('number');

  const list = (await (await request.get('/api/watchlist')).json()).map((e: any) => e.ticker);
  expect(list[list.length - 1]).toBe('PYPL');

  const del = await request.delete('/api/watchlist/pypl');
  expect(del.status()).toBe(204);
  const after = (await (await request.get('/api/watchlist')).json()).map((e: any) => e.ticker);
  expect(after).not.toContain('PYPL');
});

test('hyphen class shares normalize to dot form in body and path', async ({ request }) => {
  const res = await request.post('/api/watchlist', { data: { ticker: 'brk-b' } });
  expect(res.status(), await res.text()).toBe(201);
  expect((await res.json()).ticker).toBe('BRK.B');
  await expectError(await request.post('/api/watchlist', { data: { ticker: 'BRK.B' } }), 409, 'already_exists');
  expect((await request.delete('/api/watchlist/brk-b')).status()).toBe(204);
});

test('adding a ticker already on the watchlist -> 409 already_exists (after normalization)', async ({ request }) => {
  await expectError(await request.post('/api/watchlist', { data: { ticker: 'aapl' } }), 409, 'already_exists');
});

test('removing a ticker not on the watchlist -> 404 not_found', async ({ request }) => {
  await expectError(await request.delete('/api/watchlist/ZZZZ'), 404, 'not_found');
});

test('invalid ticker -> 422 validation_error', async ({ request }) => {
  for (const ticker of ['', '   ', '1ABC', 'AB$C', 'ABCDEFGHIJK']) {
    await test.step(JSON.stringify(ticker), async () => {
      await expectError(await request.post('/api/watchlist', { data: { ticker } }), 422, 'validation_error');
    });
  }
  await expectError(await request.post('/api/watchlist', { data: {} }), 422, 'validation_error');
  await expectError(await request.post('/api/watchlist', { data: { ticker: 42 } }), 422, 'validation_error');
});

test('malformed JSON body -> 400 invalid_request', async ({ request }) => {
  const res = await request.post('/api/watchlist', {
    data: '{"ticker": ',
    headers: { 'content-type': 'application/json' },
  });
  await expectError(res, 400, 'invalid_request');
});

test('removing a held ticker returns 204 and the position stays', async ({ request }) => {
  await apiTradeOk(request, 'NFLX', 1, 'buy');
  expect((await request.delete('/api/watchlist/NFLX')).status()).toBe(204);
  const p = await getPortfolio(request);
  const pos = p.positions.find((x: any) => x.ticker === 'NFLX');
  expect(pos).toBeTruthy();
  // Still tracked, so it still has a price.
  expect(pos.current_price).not.toBeNull();
});

test('tracking cap: the 51st tracked ticker -> 409 tracking_limit_reached', async ({ request }) => {
  const extra: string[] = [];
  // 10 defaults + 40 extra = 50 tracked tickers.
  for (let i = 0; i < 40; i++) {
    const t = `ZQ${String.fromCharCode(65 + Math.floor(i / 26))}${String.fromCharCode(65 + (i % 26))}`;
    const res = await request.post('/api/watchlist', { data: { ticker: t } });
    expect(res.status(), `${t}: ${await res.text()}`).toBe(201);
    extra.push(t);
  }
  await expectError(await request.post('/api/watchlist', { data: { ticker: 'ZZZZ' } }), 409, 'tracking_limit_reached');
  // A buy of an untracked ticker at the cap is rejected too.
  await expectError(
    await request.post('/api/portfolio/trade', { data: { ticker: 'ZZZY', quantity: 1, side: 'buy' } }),
    409,
    'tracking_limit_reached',
  );
  // Removing one frees a slot.
  expect((await request.delete(`/api/watchlist/${extra[0]}`)).status()).toBe(204);
  expect((await request.post('/api/watchlist', { data: { ticker: 'ZZZZ' } })).status()).toBe(201);
});
