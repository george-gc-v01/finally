# E2E Issues

Bugs found by the Playwright suite (`test/`). Owned by `integration-tester`;
each entry names the failing spec, the owner, and status (open / fixed).

| # | Status | Owner | Spec | Summary |
|---|---|---|---|---|
| 1 | fixed | backend-api | `tests/api/routing.spec.ts` PUT /api/watchlist -> 405 | `Allow` header lists only `GET`; must list `GET, POST` |

## Details

### 1. Incomplete `Allow` header on /api/watchlist (fixed)
- Spec: `test/tests/api/routing.spec.ts` "PUT /api/watchlist -> 405 method_not_allowed (Allow: GET, POST)"
- Repro: `curl -i -X PUT http://localhost:8000/api/watchlist -H 'content-type: application/json' -d '{}'`
- Observed: 405 `method_not_allowed` envelope, but header `Allow: GET`.
- Expected (§8): `Allow` lists every method of the path, `GET, POST`. Likely the 405 handler takes the methods of the first matching route only, while GET and POST are separate routes on the same path.
- Fixed by backend-api; verified 2026-12-06 in a full container run (82/82 passed).
