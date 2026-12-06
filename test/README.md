# FinAlly E2E tests (Playwright)

Standalone Playwright (TypeScript) project, run from the host against the app
container (PLAN.md §12). Tests use only the §10 `data-testid`s, plus the
agreed watchlist ids `watchlist-input`, `watchlist-add`,
`watchlist-remove-{TICKER}`, `position-qty-{TICKER}`, `chat-loading`.

## Run everything (fresh container, then teardown)

```bash
cd test
npm install
npx playwright install --with-deps chromium   # once
./run-e2e.sh                                  # build image, start, test, remove
./run-e2e.sh --project=api                    # pass-through Playwright args
```

`run-e2e.sh` builds the image, starts container `finally-e2e` with
`LLM_MOCK=true`, `MARKET_DATA_PROVIDER=simulator`, `SIMULATOR_LIVE_SEEDS=false`
and no named volume, waits for `/api/health`, runs Playwright and removes the
container. Overrides: `E2E_PORT` (default 8000), `E2E_IMAGE`, `SKIP_BUILD=1`,
`DOCKER`, `NPX`.

## Against an already running app

```bash
BASE_URL=http://localhost:8000 npx playwright test
```

The app must have been started with the mock/simulator settings above. Tests
call `POST /api/portfolio/reset` and restore the default watchlist before each
test, and run serially (one shared single-user database).

## Layout

- `tests/api/` — API contract checks with Playwright `request` (§8 error
  envelope, 404/405 routing, trade/watchlist/chat shapes and rules)
- `tests/ui/` — browser scenarios from §12 (fresh start, watchlist, buy, sell,
  below-$1, reset, heatmap and P&L chart, mock chat, SSE resilience)

## WSL notes

Under WSL without root, Chromium may be missing `libnss3`/`libnspr4`/`libasound2`.
Either install them (`npx playwright install-deps chromium`) or extract them
locally with `apt-get download` + `dpkg-deb -x` and set `LD_LIBRARY_PATH`.
`run-e2e.sh` falls back to `docker.exe` when `docker` is not on the WSL PATH.
