import { defineConfig, devices } from '@playwright/test';

/**
 * FinAlly E2E config.
 *
 * The app runs in its container at BASE_URL (default http://localhost:8000),
 * started with LLM_MOCK=true, MARKET_DATA_PROVIDER=simulator,
 * SIMULATOR_LIVE_SEEDS=false and a fresh database (see run-e2e.sh).
 *
 * The app is single-user with one shared database, so tests run serially
 * (workers: 1) and each test restores a known state in beforeEach.
 */
const baseURL = process.env.BASE_URL ?? 'http://localhost:8000';

export default defineConfig({
  testDir: './tests',
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: Number(process.env.RETRIES ?? 0),
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
    viewport: { width: 1600, height: 1000 },
  },
  projects: [
    {
      name: 'api',
      testDir: './tests/api',
    },
    {
      name: 'ui',
      testDir: './tests/ui',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1600, height: 1000 } },
    },
  ],
});
