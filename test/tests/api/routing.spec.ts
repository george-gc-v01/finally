import { test, expect } from '@playwright/test';
import { expectError } from '../helpers';

/** §8 API routing: health, unknown paths -> 404 JSON, wrong methods -> 405 with Allow. */

test('GET /api/health returns ok', async ({ request }) => {
  const res = await request.get('/api/health');
  expect(res.status()).toBe(200);
  expect(await res.json()).toEqual({ status: 'ok' });
});

test('unknown /api paths return the 404 not_found JSON envelope', async ({ request }) => {
  for (const path of ['/api/does-not-exist', '/api/portfolio/nope', '/api/watchlist/AAPL/extra', '/api/']) {
    await test.step(`GET ${path}`, async () => {
      await expectError(await request.get(path), 404, 'not_found');
    });
  }
  await expectError(await request.post('/api/nope', { data: {} }), 404, 'not_found');
});

/** Known routes with one wrong method each, and the method(s) the Allow header must list. */
const wrongMethods: Array<{ method: 'get' | 'post' | 'put' | 'patch' | 'delete'; path: string; allow: string[] }> = [
  { method: 'post', path: '/api/health', allow: ['GET'] },
  { method: 'post', path: '/api/stream/prices', allow: ['GET'] },
  { method: 'delete', path: '/api/portfolio', allow: ['GET'] },
  { method: 'get', path: '/api/portfolio/trade', allow: ['POST'] },
  { method: 'post', path: '/api/portfolio/history', allow: ['GET'] },
  { method: 'get', path: '/api/portfolio/reset', allow: ['POST'] },
  { method: 'put', path: '/api/watchlist', allow: ['GET', 'POST'] },
  { method: 'get', path: '/api/watchlist/AAPL', allow: ['DELETE'] },
  { method: 'post', path: '/api/watchlist/AAPL', allow: ['DELETE'] },
  { method: 'get', path: '/api/chat', allow: ['POST'] },
];

for (const { method, path, allow } of wrongMethods) {
  test(`${method.toUpperCase()} ${path} -> 405 method_not_allowed (Allow: ${allow.join(', ')})`, async ({ request }) => {
    const res = await request.fetch(path, { method: method.toUpperCase(), data: method === 'get' ? undefined : {} });
    await expectError(res, 405, 'method_not_allowed');
    const allowHeader = (res.headers()['allow'] ?? '').toUpperCase();
    for (const m of allow) expect(allowHeader, `Allow header for ${path}`).toContain(m);
  });
}

test('the static frontend is served at /', async ({ request }) => {
  const res = await request.get('/');
  expect(res.status()).toBe(200);
  expect(res.headers()['content-type'] ?? '').toContain('text/html');
});
