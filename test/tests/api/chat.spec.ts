import { test, expect } from '@playwright/test';
import { expectError, getPortfolio, restoreBaseline } from '../helpers';

/** §8/§9 POST /api/chat with LLM_MOCK=true (deterministic mock command parser). */

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

test.afterAll(async ({ request }) => {
  await restoreBaseline(request);
});

async function chat(request: any, message: string) {
  const res = await request.post('/api/chat', { data: { message } });
  expect(res.status(), await res.text()).toBe(200);
  const body = await res.json();
  expect(typeof body.message).toBe('string');
  expect(Array.isArray(body.actions)).toBe(true);
  expect(body.error).toBe(false);
  return body;
}

test('"buy 1 AAPL" executes a trade action with the actual fill', async ({ request }) => {
  const body = await chat(request, 'buy 1 AAPL');
  expect(body.message).toBe('Buying 1 AAPL.');
  expect(body.actions).toHaveLength(1);
  const a = body.actions[0];
  expect(a).toMatchObject({ index: 0, type: 'trade', ticker: 'AAPL', side: 'buy', status: 'executed', error: null });
  expect(a.quantity).toBe(1);
  expect(typeof a.price).toBe('number');

  const p = await getPortfolio(request);
  expect(p.positions.find((x: any) => x.ticker === 'AAPL')?.quantity).toBe(1);
});

test('"buy AAPL" defaults the quantity to 1', async ({ request }) => {
  const body = await chat(request, 'Buy AAPL');
  expect(body.actions).toHaveLength(1);
  expect(body.actions[0]).toMatchObject({ type: 'trade', side: 'buy', ticker: 'AAPL', quantity: 1, status: 'executed' });
});

test('"I don\'t want to buy AAPL" executes nothing', async ({ request }) => {
  const body = await chat(request, "I don't want to buy AAPL");
  expect(body.actions).toEqual([]);
  expect((await getPortfolio(request)).positions).toEqual([]);
});

test('incidental keyword mentions produce no actions', async ({ request }) => {
  for (const msg of ['should I buy or sell?', "what's a buyback?", 'hello there']) {
    await test.step(msg, async () => {
      expect((await chat(request, msg)).actions).toEqual([]);
    });
  }
  expect((await chat(request, 'hello there')).message).toBe('This is a mock response from FinAlly.');
});

test('malformed command gives guidance and no actions ("add 5 AAPL", "please add to my watchlist")', async ({ request }) => {
  expect((await chat(request, 'add 5 AAPL')).actions).toEqual([]);
  const guidance = await chat(request, 'please add to my watchlist');
  expect(guidance.actions).toEqual([]);
  expect(guidance.message.toLowerCase()).toContain('add');
});

test('only the first command runs ("buy AAPL; add MSFT")', async ({ request }) => {
  const body = await chat(request, 'buy AAPL; add PYPL');
  expect(body.actions).toHaveLength(1);
  expect(body.actions[0].type).toBe('trade');
  const wl = (await (await request.get('/api/watchlist')).json()).map((e: any) => e.ticker);
  expect(wl).not.toContain('PYPL');
});

test('"buy 0.5 BRK.B" is one valid command (decimal and dotted ticker)', async ({ request }) => {
  const body = await chat(request, 'buy 0.5 BRK.B');
  expect(body.actions).toHaveLength(1);
  expect(body.actions[0]).toMatchObject({ type: 'trade', ticker: 'BRK.B', side: 'buy', quantity: 0.5 });
});

test('watchlist add/remove through chat, with failure reported per action', async ({ request }) => {
  const added = await chat(request, 'add pypl');
  expect(added.message).toBe('Added PYPL to your watchlist.');
  expect(added.actions[0]).toMatchObject({ index: 0, type: 'watchlist_add', ticker: 'PYPL', status: 'executed' });

  const dup = await chat(request, 'add PYPL');
  expect(dup.actions[0]).toMatchObject({ type: 'watchlist_add', status: 'failed' });
  expect(dup.actions[0].error.code).toBe('already_exists');

  const removed = await chat(request, 'remove PYPL');
  expect(removed.message).toBe('Removed PYPL from your watchlist.');
  expect(removed.actions[0]).toMatchObject({ type: 'watchlist_remove', ticker: 'PYPL', status: 'executed' });
});

test('failed trade action carries the §8 error code and a null price', async ({ request }) => {
  const body = await chat(request, 'sell 5 AAPL');
  expect(body.actions).toHaveLength(1);
  expect(body.actions[0]).toMatchObject({ type: 'trade', status: 'failed', price: null });
  expect(body.actions[0].error.code).toBe('insufficient_shares');
  expect(typeof body.actions[0].error.message).toBe('string');
});

test('empty or whitespace message -> 422 validation_error', async ({ request }) => {
  await expectError(await request.post('/api/chat', { data: { message: '' } }), 422, 'validation_error');
  await expectError(await request.post('/api/chat', { data: { message: '   ' } }), 422, 'validation_error');
  await expectError(await request.post('/api/chat', { data: {} }), 422, 'validation_error');
});
