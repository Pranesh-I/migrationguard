# MigrationGuard

MigrationGuard evaluates proposed PostgreSQL migrations against a schema baseline and the database dependencies observed from active service versions. Its planned workflow combines SQL analysis, rehearsals on synthetic data, and pull request checks.

The repository currently contains the directory skeleton and development conventions.

## Repository layout

| Directory | Purpose |
| --- | --- |
| `.github/` | Pull request template and space for CI, release, and deployment workflows |
| `backend/` | Python application packages, Alembic migrations, and unit, integration, and contract tests |
| `frontend/` | React and TypeScript API clients, features, routes, and tests |
| `tools/` | Schema collector, SQLAlchemy adapter, and runner controller |
| `demo/shopsphere/` | Synthetic baselines, fixtures, migrations, and demo services |
| `infra/` | Proxy and deployment configuration |
| `docs/` | Architecture decision records and operational runbooks |
| `scripts/` | Local development and operational scripts |

## Naming conventions

- Use `main` as the default branch. Name work branches with a short type prefix and a kebab-case description, such as `feat/snapshot-import` or `fix/query-parser`.
- Use `snake_case` for Python packages, modules, functions, and PostgreSQL identifiers. Name React components and their files in `PascalCase`, such as `MigrationReport.tsx`.
- Use kebab-case for filenames and directories outside language-specific naming conventions, such as `snapshot-import.md`. Name architecture decision records `NNNN-short-title.md` and keep them in `docs/adr/`.
- Save text as UTF-8 with a final newline. Use LF line endings for text and scripts.

## Local configuration

`.env.example` documents the planned environment variable names. The values are blank placeholders. Use a gitignored `.env` for local values once the application configuration is available. Keep credentials in local configuration or the deployment secret store. Use synthetic data in committed examples and fixtures.
