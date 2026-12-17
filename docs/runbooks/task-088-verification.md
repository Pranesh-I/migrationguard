# Task 088 clean-clone and operator handoff verification

Verified on 17 December 2026 from a new remote clone of `phase/release-and-handoff` at commit `9f394ea057a8c2b3e2c2faf852f30693ce82114a`. The initial checkout was clean without a generated `.env` or frontend dependencies. The verification used the unique Compose project `mg-task088-clean` and loopback port 18088. A normal trusted development CA was supplied through the documented Compose build-secret override.

The initial backend lint run identified three import-order errors in previous integration test files. The task corrected those imports in the repository and in the fresh verification checkout, rebuilt the locked test image, and repeated lint and the selected tests. Application runtime source matched the cloned commit throughout; the three test files matched the final handoff changes. All other task changes are documentation and sanitized evidence.

## Verified machine and workflow

| Item | Observed result |
| --- | --- |
| Host and engine | Windows 11, Docker Desktop Linux engine 29.6.2, Compose 5.3.1, 8 Docker CPUs and approximately 12.4 GB Docker memory |
| Tools | Git 2.50.1, Python 3.12.10, Node 24.22.3, npm 11.19.1 |
| Platform services | PostgreSQL 16.14 and Redis 7.4.10; unique generated credentials and Compose config validated |
| Migration | `0017_retention_markers (head)` reached from a fresh database |
| App boot | API, proxy, worker and dispatcher built and started; liveness OK, PostgreSQL/Redis readiness true, worker ping passed |
| Network boundary | Only proxy port 8080 published, bound to `127.0.0.1:18088` |
| API-first demo | BLOCK/OBSERVED, exactly User and Order affected |
| Authentication | Browser registration, sign-out and subsequent sign-in passed |
| Real collector | Metadata-only collector exported `orders`, `payments`, and `users`; approved baseline `ac0cf4848eb8688c3de08b9f6a2c5a7ab0c67c2ae3f485d285e4a69874ad558b` |
| Adapter workloads | User, Order and Payment each returned one row and current OBSERVED telemetry |
| Dependency explorer | `public.users.email` filter showed exactly User and Order while Payment's coverage was current |
| Browser upload and report | Uploaded actual collected-baseline drop migration; HIGH/BLOCK/OBSERVED, rehearsal SKIPPED in normal local mode, exactly User and Order affected |
| Authenticated report deep link | Refresh passed; signed-out access required sign-in |
| Current staging GitHub links | Golden PR #4 and control PRs #5–8 remained open, exact current heads and completed expected App checks independently confirmed |
| Cleanup | Named verification project had no remaining containers or volumes, and its generated credential files were removed |

## Clean-clone test checks

| Check | Result |
| --- | --- |
| Locked backend test image `pip check` | Passed |
| Backend Ruff lint | Passed after the three import-order corrections |
| Backend unit selection | 174 passed |
| Backend contract selection | 52 passed |
| Targeted handoff integration selection | 26 passed (schema collector, staged rename, GitHub reconciliation and retention operations) |
| Frontend lockfile install | Passed |
| Frontend lint | Passed |
| Frontend unit tests | 29 passed across seven files |
| Frontend production build | Passed |

The guide reproduces the local workflow and documents the full release-candidate test selections. Task 087 separately recorded 397 passing backend/operational regressions and the measured staged rename. Task 088 does not claim a new hosted release, production deployment or fresh run of the complete release-gate CI suite. The remaining operational clearance and production promotion requirements are explicitly recorded in the [operator handoff](operator-handoff.md#current-candidate-evidence-and-open-operational-items).

## Captures and evidence

The report-only and dependency-explorer captures contain synthetic service metadata and no credential values. The local report was inspected before the disposable Compose stack was removed; the retained screenshots provide reproducible visual evidence.

![Fresh-clone dependency explorer](../demo-evidence/task-088-clean-dependencies.png)

![Fresh-clone local analysis report](../demo-evidence/task-088-clean-report.png)

The [sanitized verification record](../demo-evidence/task-088.json) contains machine versions, individual step outcomes, test counts, verified current GitHub PR/check identities and the cleanup record. The [clean-clone guide](clean-clone.md) describes the exact workflow, [operator handoff](operator-handoff.md) records trust boundaries and release procedures, and the [ADR index](../adr/README.md) documents the principal architectural choices. The [staging demo record](../demo.md) contains the separate real-rehearsal and GitHub App evidence.
