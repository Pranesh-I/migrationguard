# PostgreSQL rehearsal execution profile

## Decision

Use an explicit, versioned execution profile for reviewed synthetic fixtures. Static analysis can describe a wider set of SQL operations than the rehearsal profile admits. Task 052 defines eligibility and the protocol. Task 053 provides the guest image and launcher. Task 054 provides the lease endpoints, and task 055 provides the controller.

The `postgres16-v1` profile admits one or more semicolon-terminated statements using these forms for `public.users`:

| DDL | Accepted form |
| --- | --- |
| Add nullable column | `ALTER TABLE public.users ADD COLUMN name type;` where type is `text`, `bigint`, `integer`, or `boolean` |
| Rename column | `ALTER TABLE public.users RENAME COLUMN old_name TO new_name;` |
| Drop column | `ALTER TABLE public.users DROP COLUMN name;` with optional explicit `RESTRICT` |

Names use unquoted ASCII PostgreSQL identifiers of up to 63 characters. Keywords are case-insensitive. The allowlist checks each entire statement and verifies its parsed operation and ordinal against the projected baseline. This excludes comments, psql commands, quoted identifiers, expressions, guards, multiple actions per statement, transaction control, schema changes, and all other statement forms. Approved DDL may still be destructive. The report preserves an existing BLOCK verdict, while rejected rehearsal eligibility adds a REVIEW reason and skips guest execution.

PostgreSQL documents the underlying column operations and the dependency behavior of `DROP COLUMN`. [PostgreSQL 16 ALTER TABLE](https://www.postgresql.org/docs/16/sql-altertable.html)

## Pinned inputs

- The sole v1 fixture recipe is `shopsphere-v1`. Its bootstrap file is `demo/shopsphere/baseline/010-schema-and-seed.sql`, pinned by the SHA-256 in the profile registry. Only the synthetic `public.users` table is eligible for migration operations. Staged dual-write, backfill, and reader-switch scripts retain their separate trusted-fixture test path.
- The job's pinned baseline SHA-256 must match the canonical PostgreSQL 16 manifest. The controller must independently collect and compare the guest's baseline after bootstrap, before any submitted SQL is sent.
- A runner administrator must configure the approved guest registry digest in trusted configuration. A lease supplies `sha256:<64 lowercase hex>` and must match that independent configuration. Use the digest of the published guest, distinct from the pinned base image digest and the local build ID used in smoke tests.
- Keep the ordered filename, byte digest, and sequence for every submitted file. The controller verifies the original bytes and reruns eligibility before streaming them. The fixture bootstrap digest is separate from the database's approved recipe record and its metadata digest.

## Execution limits

| Limit | Value |
| --- | --- |
| Files and UTF-8 bundle size | 10 files and 512 KiB total |
| Statements | 100 per bundle |
| PostgreSQL statement and lock timeouts | 15 seconds and 2 seconds |
| Guest wall-clock budget | 60 seconds |
| Guest resources | 512 MiB memory, 256 MiB aggregate tmpfs, one CPU, at most 128 PIDs, one concurrent guest per runner |

Use a fresh ephemeral filesystem with a bounded tmpfs. Only the dedicated runner VM's host controller may operate its rootless container runtime. The guest runs non-root with no network, published ports, host mounts, host socket, or platform credentials. Use a local Unix socket, fixed command arguments, and stdin for SQL. Bootstrap with a trusted local role, then execute the approved upload as a restricted role owning only the allowed fixture objects. Use a fixed `pg_catalog` search path for the migration session and run the whole bundle as one transaction.

## Guest image verification

Run these commands from the repository root on a host with Docker and Python.

```sh
docker build --iidfile /tmp/rehearsal-guest.iid tools/runner_controller/guest
python3 tools/runner_controller/guest/smoke.py "$(cat /tmp/rehearsal-guest.iid)"
```

The test uses the same launcher as a runner host. It inspects the resource caps, mounts, and network settings, verifies Unix socket access, and checks rollback and the restricted database role. The launcher requires a locally available immutable image reference and applies a read-only root filesystem, capability drops, and a bounded tmpfs. Deployment uses a rootless Docker endpoint with memory, CPU, and PID cgroup limits available. The controller owns the guest deadline and concurrency limit.

The guest accepts four fixed commands. `serve` initializes an empty tmpfs and starts PostgreSQL. `ready` checks the Unix socket. `bootstrap` accepts trusted setup SQL over stdin as the local admin, including creation of the `rehearsal` login and assignment of ownership for the approved fixture tables. `migrate` reads the approved bundle over stdin as that restricted role in one transaction. Peer authentication maps the container's OS user to either database role according to the fixed client command. [PostgreSQL 16 psql](https://www.postgresql.org/docs/16/app-psql.html) · [Docker run](https://docs.docker.com/reference/cli/docker/container/run/)

## Protocol v1

1. The authenticated runner requests a lease from the platform. Bind the lease to its environment, job and sandbox run IDs, attempt fence, expiry, profile name, image digest, recipe key and bootstrap digest, baseline hash, and ordered file checksums. Keep credentials on the controller.
2. The controller checks the lease, expiry, digests, profile version, and compiled limits before running the guest. A mismatch or unsupported statement skips execution and carries a stable reason code for review. The broker and controller both use the eligibility policy, and the controller compares the actual guest baseline after bootstrap.
3. Return a result for the same lease and attempt. Include the rehearsal outcome, bounded duration, and, when relevant, file and statement ordinals, normalized SQLSTATE, invariant outcomes, and final structural hash or sanitized schema diff. A SQL or invariant failure yields FAILED. An infrastructure problem yields ERROR. Omit raw SQL, literals, database error text, credentials, and seed data.
4. Fence receipt by the current lease and attempt. Accept an identical result replay and reject stale or conflicting results. Destroy the guest and ephemeral data on every path, with runner-host sweeping as a fallback. Rehearsal describes synthetic execution and invariant outcomes. Application compatibility continues to come from separate evidence.

## Broker API

After the [deployment audit](../runbooks/runner.md#audit-the-deployment-before-enabling-rehearsal) passes on the intended hosts, set `RUNNER_IMAGE_DIGEST` on the platform API and worker to the same trusted guest manifest digest to enable rehearsal. The broker uses that digest for the execution profile and the lease payload. It derives organization, project, and environment from the authenticated runner credential.

| Method and route under `/api/v1/internal/runner` | Behavior |
| --- | --- |
| `POST /environments/{environment_id}/credentials` | An organization admin issues an environment credential with browser CSRF and Origin checks. The response contains the secret once. The platform stores its SHA-256. |
| `DELETE /environments/{environment_id}/credentials/{credential_id}` | An organization admin revokes a credential in that environment. |
| `POST /leases` | The runner sends its bearer token. The broker leases one eligible queued sandbox for the current running job attempt, or returns 204 when none is available. Responses contain at most 4 MiB of pinned inputs. |
| `POST /leases/{sandbox_run_id}/result` | The owning runner sends its bearer token and JSON with `job_id`, `attempt`, `lease_id`, and `result`. The 4 KiB cap and typed fields constrain the submitted result to status, timing, ordinals, SQLSTATE, invariant outcomes, and a final schema hash. |

The database clock bounds a runner lease to 75 seconds or the parent job's earlier deadline. The broker grants one active lease per runner credential and assigns a sandbox once per job attempt. Stale fences and conflicting results return 409. A repeated result for the same fence returns the stored receipt digest without updating the sandbox or report. Foreign environments and runner credentials cannot post to that sandbox.

The worker queues one image-pinned sandbox per eligible attempt, including eligible migrations with a static BLOCK verdict. The broker records a result and schedules its continuation in the same transaction. The continuation verifies the receipt digest, runner scope, attempt, and receipt deadline before finalizing the report. A PASSED rehearsal can appear alongside a BLOCK compatibility verdict.

## Running the controller

From the repository root on the dedicated runner host, install the locked Python dependencies and configure the environment below. Pre-pull the approved guest reference into the host's rootless Docker runtime.

| Setting | Value |
| --- | --- |
| `RUNNER_BROKER_ORIGIN` | The platform's HTTPS origin |
| `RUNNER_ENVIRONMENT_ID` | The environment UUID that owns the credential |
| `RUNNER_TOKEN` | The scoped credential, supplied by the host's secret configuration |
| `RUNNER_GUEST_IMAGE` | The pre-pulled guest repository reference with its immutable `@sha256:...` digest |

```sh
python3 -m pip install --require-hashes -r backend/requirements.lock
PYTHONPATH=backend:. python3 -m tools.runner_controller.controller
```

The controller polls outward, verifies HTTPS certificates, and rejects redirects. It checks the environment, attempt, deadline, image, manifest, fixture checksum, and ordered SQL files before starting a guest. It starts one labeled guest at a time using the same resource limits as the guest verifier. It streams the checked-in ShopSphere seed into the guest, reads the live catalog through the Unix socket, and compares the canonical baseline hash. On a match it gives the restricted login ownership of the eligible table and streams the whole approved migration through stdin. The credential stays on the controller host.

The controller posts a fenced result after removing the guest. The [runner cleanup runbook](../runbooks/runner.md) covers the expiry timer and recovery after a crash. [HTTPX SSL verification](https://www.python-httpx.org/advanced/ssl/) · [PostgreSQL 16 ALTER TABLE](https://www.postgresql.org/docs/16/sql-altertable.html)

## Rehearsal outcomes

The controller writes each approved statement on its own psql input line, keeping a local map back to the original file sequence and statement index. PostgreSQL applies the bundle in one transaction with a 15-second statement limit, a 2-second lock limit, and the controller's wall-clock deadline. The guest returns SQLSTATE-only diagnostics. The controller sends the code and ordinals without SQL text or raw error output.

After execution, the controller captures the structural hash and a schema diff from the live PostgreSQL catalog. The diff reports the total count and up to ten entries containing operation, object type, and safe identifiers. For a committed bundle it also checks that the observed columns match the projection, ShopSphere references are intact, and each fixture table retains its row count. The report carries boolean invariant outcomes without fixture row data.

A successful run with passing invariants yields `PASSED`. A SQL error, lock timeout, statement timeout, or failed invariant yields `FAILED`. A baseline mismatch yields `ERROR` with the observed baseline hash before any migration executes. The broker persists the structured result under the lease's existing digest and replay rules. [PostgreSQL 16 psql](https://www.postgresql.org/docs/16/app-psql.html)
