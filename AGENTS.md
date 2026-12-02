# Kosha: notes for coding agents and reviewers

A self-hosted library of everything you save: a Chrome extension captures X and LinkedIn posts, the backend parses, stores and searches them, and a web app and an MCP endpoint read the library.

## Layout

- `backend/`: Python 3.12, FastAPI, SQLAlchemy, Alembic, Postgres 17 with `vector`, `pg_trgm` and `ltree`. One process serves the API, `/mcp` and the built web app. Code is in `backend/kosha/`: `api/`, `parsers/`, `pipeline/`, `search/`, `sync/`, `importers/`, `cli.py`, `mcp_server.py`.
- `web/`: React, TypeScript, Vite, Tailwind, shadcn/ui on Base UI. `web/DESIGN.md` specifies its look; read it before any UI change.
- `extension/`: Chrome extension, Manifest V3, TypeScript.
- `docs/`: `DESIGN.md` (product plan), `SEARCH_DESIGN.md`, `CAPTURE_CONTRACT.md` (what the extension sends and the backend accepts), `MCP.md`, `DEMO.md`.
- `deploy/`, `docker-compose.yml`: running it on a server.

## Commands

```bash
cd backend && uv sync && uv run kosha migrate
cd backend && uv run pytest        # uses the kosha_test database only
cd backend && uv run kosha serve   # http://127.0.0.1:8000
cd web && pnpm install && pnpm lint && pnpm test && pnpm build
cd extension && pnpm install && pnpm test && pnpm build
```

Use `uv` for Python and `pnpm` for Node.

## Rules to hold in review

- Tests run against `kosha_test` and never touch the `kosha` database.
- A schema change comes with an Alembic migration in `backend/alembic/`.
- The extension and the backend parsers change together: a change to the capture payload updates `docs/CAPTURE_CONTRACT.md` and both sides.
- API keys saved in the app are encrypted with `KOSHA_SECRET_KEY` and never returned by the API or logged. `.env` is never committed; a new variable is added to `.env.example` with a comment.
- Paid calls (embeddings, the classifier, LLMs, the X API) are optional: every feature that uses one still works, in a reduced form, without its key.
- Search, MCP and Ask return only the signed-in account's items.
