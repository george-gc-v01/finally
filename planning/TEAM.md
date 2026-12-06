# FinAlly Agent Team — Charter

`planning/PLAN.md` is the specification. This file covers who owns what and how the team coordinates.

## Team and ownership

Only the owner edits files in an area. If you need a change outside your area, send the owner a message with the exact change you need.

| Name | Role | Owns |
|---|---|---|
| `backend-api` | Backend API Engineer | `backend/app/main.py`, `backend/app/api/`, `backend/app/errors.py`, `backend/app/coordinator.py` (tracking coordinator, reconciliation, portfolio epoch), `backend/app/portfolio/` (trade rules, Decimal valuation, snapshots task), `backend/app/market/` (all §6 "Required Changes": Yahoo provider, factory, live seeds, cache/model, market hours, SSE, Massive adaptation, SymbolLookup), `backend/pyproject.toml` + `uv.lock`, and their tests |
| `database-engineer` | Database Engineer | `backend/app/db/` (connection, schema SQL, idempotent init + seed, incompatible-schema check, repository/query functions for all tables, transaction helpers, snapshot insert/upsert/reset SQL), `backend/tests/db/` |
| `llm-engineer` | LLM Engineer | `backend/app/llm/` (Pydantic structured-output model, LiteLLM client per `.claude/skills/cerebras/SKILL.md`, system prompt, context builder, history serialization, mock command parser, chat service with FIFO queue + epoch checks), `backend/app/api/chat.py` route handler, `backend/tests/llm/` |
| `frontend-engineer` | Frontend Engineer | `frontend/` (Next.js static export, all UI, frontend unit tests) |
| `integration-tester` | Integration Tester | `test/` (Playwright project, E2E specs, test runner script) |
| `devops-engineer` | DevOps Engineer | `Dockerfile`, `.dockerignore`, `scripts/`, `.env.example`, `.gitattributes`, `.gitignore`, `README.md` run instructions |

## Shared contracts

- **`planning/BACKEND_INTERFACES.md`**: `backend-api` writes this **first**. It gives the Python signatures that other backend members code against: the coordinator API, the trade service (`execute_trade(...)` returning a trade result or raising a typed `ApiError(code, message, status)`), the watchlist add/remove services, portfolio valuation, the price-cache read API, `portfolio_epoch`, and app wiring (how routers are registered and where `app.state` objects live).
- **`planning/DB_INTERFACES.md`**: `database-engineer` writes this **first**. It lists the repository function signatures and the transaction pattern (e.g. `with db.transaction() as conn:`).
- The HTTP/SSE contract is PLAN.md §6 and §8. The frontend and E2E tests code against it directly and do not wait for the backend.
- When you change a shared contract, update the file and message the affected teammates.

## Working rules

- Everyone writes unit tests for their own area (PLAN.md §12). Backend tests run with `cd backend && uv run pytest`. Tests never touch the network.
- **Python dependencies**: only `backend-api` edits `pyproject.toml` or runs `uv add`. Others ask by message. Planned dependencies: `yfinance>=0.2.54`, `holidays`, `litellm`, `pydantic`, `python-dotenv`, and (dev) `httpx`.
- **Git**: do **not** commit, push, switch branches, stash, reset or otherwise rewrite the working tree. Everyone shares one working tree on branch `agent-teams`, and the lead commits.
- **Toolchain** (WSL): `node` and `uv` are not on the WSL PATH. `npm`, `npx` and `docker` resolve to Windows shims under `/mnt/c/...`. Install `uv` locally (`curl -LsSf https://astral.sh/uv/install.sh | sh`, then use `~/.local/bin/uv`) and a Linux Node 20+ (e.g. via nvm), or work out what does run. Report blockers to the lead instead of stalling.
- Use Context7 to check library APIs (yfinance, LiteLLM, Next.js, Lightweight Charts, Playwright) before writing code against them.
- **Bugs found by `integration-tester`**: it messages the owning member directly with the failing spec, the steps to reproduce and the observed vs. expected behaviour, and it logs each one in `planning/E2E_ISSUES.md`. The owner fixes the bug and replies, and the tester re-runs.
- When your area is done and tested, message the lead (`team-lead`) with a short summary: what was built, test counts, and known gaps.
