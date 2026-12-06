import { test, expect, type Page } from '@playwright/test';
import { apiTradeOk, getPortfolio, openApp, restoreBaseline } from '../helpers';

test.beforeEach(async ({ request }) => {
  await restoreBaseline(request);
});

function expectedPnl(pnl: number | null): string | null {
  if (pnl === null) return null;
  if (pnl > 0) return 'pos';
  if (pnl < 0) return 'neg';
  return 'flat';
}

function rgb(color: string): [number, number, number] {
  const m = color.match(/\d+(\.\d+)?/g) ?? ['0', '0', '0'];
  return [Number(m[0]), Number(m[1]), Number(m[2])];
}

async function cellColor(page: Page, ticker: string) {
  return page.getByTestId(`heatmap-cell-${ticker}`).evaluate((el) => {
    // Use the cell's own background, or the first descendant that has one.
    const all = [el, ...Array.from(el.querySelectorAll('*'))];
    for (const node of all) {
      const bg = getComputedStyle(node as Element).backgroundColor;
      if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') return bg;
    }
    return getComputedStyle(el).backgroundColor;
  });
}

test('heatmap: one cell per position, colored by P&L sign', async ({ page, request }) => {
  for (const [t, q] of [['AAPL', 5], ['MSFT', 3], ['TSLA', 4], ['NVDA', 2]] as const) {
    await apiTradeOk(request, t, q, 'buy');
  }
  await openApp(page);

  const cells = page.locator('[data-testid^="heatmap-cell-"]');
  await expect(cells).toHaveCount(4);

  for (const t of ['AAPL', 'MSFT', 'TSLA', 'NVDA']) {
    const cell = page.getByTestId(`heatmap-cell-${t}`);
    await expect(cell).toBeVisible();
    await expect(cell).toHaveAttribute('data-pnl', /^(pos|neg|flat)$/);
  }

  // data-pnl agrees with the backend's P&L sign. Prices move every 500ms, so
  // poll until both views agree at the same moment for a ticker that is clearly
  // in profit or loss.
  await expect
    .poll(
      async () => {
        const p = await getPortfolio(request);
        for (const pos of p.positions) {
          const want = expectedPnl(pos.unrealized_pnl);
          if (want === null || Math.abs(pos.unrealized_pnl) < 0.05) continue;
          const got = await page.getByTestId(`heatmap-cell-${pos.ticker}`).getAttribute('data-pnl');
          if (got === want) return true;
        }
        return false;
      },
      { message: 'a heatmap cell should match the backend P&L sign', timeout: 30_000, intervals: [500] },
    )
    .toBe(true);

  // Colours: wait for a pos and/or neg cell and check green vs red dominance.
  await expect
    .poll(
      async () => {
        const states = await Promise.all(
          ['AAPL', 'MSFT', 'TSLA', 'NVDA'].map(async (t) => [t, await page.getByTestId(`heatmap-cell-${t}`).getAttribute('data-pnl')] as const),
        );
        let checked = false;
        for (const [t, s] of states) {
          if (s !== 'pos' && s !== 'neg') continue;
          const color = await cellColor(page, t);
          // Re-read state after reading colour to avoid tearing between ticks.
          if ((await page.getByTestId(`heatmap-cell-${t}`).getAttribute('data-pnl')) !== s) continue;
          const [r, g] = rgb(color);
          if (s === 'pos' && !(g > r)) return `pos cell ${t} is not green: ${color}`;
          if (s === 'neg' && !(r > g)) return `neg cell ${t} is not red: ${color}`;
          checked = true;
        }
        return checked ? 'ok' : 'no pos/neg cells yet';
      },
      { timeout: 30_000, intervals: [1000] },
    )
    .toBe('ok');
});

test('heatmap is empty with no positions', async ({ page }) => {
  await openApp(page);
  await expect(page.locator('[data-testid^="heatmap-cell-"]')).toHaveCount(0);
});

test('P&L chart renders and has data points', async ({ page, request }) => {
  await apiTradeOk(request, 'AAPL', 5, 'buy');
  const history = await (await request.get('/api/portfolio/history')).json();
  expect(history.length).toBeGreaterThanOrEqual(1);

  const historyResponse = page.waitForResponse((r) => r.url().includes('/api/portfolio/history') && r.status() === 200);
  await openApp(page);
  const body = await (await historyResponse).json();
  expect(body.length).toBeGreaterThanOrEqual(1);

  const chart = page.getByTestId('pnl-chart');
  await expect(chart).toBeVisible();
  // data-points is the number of plotted history points.
  await expect.poll(async () => Number(await chart.getAttribute('data-points'))).toBeGreaterThanOrEqual(1);
  // Lightweight Charts renders into canvas elements with a real size.
  const canvas = chart.locator('canvas').first();
  await expect(canvas).toBeVisible();
  const box = await canvas.boundingBox();
  expect(box!.width).toBeGreaterThan(50);
  expect(box!.height).toBeGreaterThan(30);
});
