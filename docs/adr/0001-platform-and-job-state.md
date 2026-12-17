# ADR 0001 — Platform and durable job state

**Accepted — PostgreSQL v1**

## Context

Analysis must connect organization-scoped project inventory, versioned baselines, observations, analysis inputs and reports. Queue and worker failures must preserve accepted work and avoid conflicting report results.

## Decision

Use FastAPI and Python 3.12 with SQLAlchemy, psycopg and Alembic for HTTP, persistence, PostgreSQL connectivity and versioned schema upgrades. PostgreSQL 16 is the durable platform data store; Redis carries UUID-only Celery broker messages. The React/Vite and TypeScript frontend uses the versioned JSON API. Pytest, Vitest and Playwright cover backend correctness, frontend behavior and representative browser flows.

An analysis submission freezes its pinned migration, baseline and evidence in PostgreSQL, creates its job and durable outbox row within the same transaction, and returns a job identity. The dispatcher publishes and reconciles the outbox. Workers use renewable attempt leases and fencing; the report transaction enforces one report per job. Redis remains replaceable through reconciliation. Scoped repositories, role checks and foreign-key guards maintain organization boundaries. Database-backed sessions and CSRF verification protect browser mutations. Migration-role credentials are distinct from runtime credentials.

## Consequences

The SQL analyzer and verdict semantics are deterministic and reviewable separately from job delivery. PostgreSQL backup and recovery preserves durable state including jobs, evidence and the outbox; Redis snapshots are unnecessary for job recovery. Duplicate delivery and interrupted workers are expected. Retry/lease timing, backlog diagnosis and recovery behavior must remain tested. A separately cleared migration role is required for Alembic, privileged fixture approval and retention. See [queue](../runbooks/queue.md), [backup](../runbooks/backup.md) and [audit controls](../runbooks/audit-and-secrets.md).
