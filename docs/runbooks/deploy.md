# Deployment and application rollback

Use immutable release manifests and the restricted delivery workflow described
in [staging/production delivery](staging-production-delivery.md). This runbook
covers the operator response when a candidate passes migration but fails smoke.
The previous release pointer is retained on failure; the running containers may
already be using the candidate. Read the actual image references before acting.

## Decide whether images alone can be restored

Pause delivery and new user/automation writes while investigating. Preserve the
candidate manifest, delivery failure, database revision, previous signed receipt
and relevant application logs. Review both schema and data compatibility,
including queued job payloads and writes already made by the candidate.

| Decision | When permitted | Database behavior |
| --- | --- | --- |
| `same_revision` | Live revision equals the previous successful manifest's head; application/data compatibility confirmed | No migration |
| `additive_compatible` | Live revision equals the failed candidate's newer head; old code has been tested against every forward change and data/job format | Keep the forward revision and additive objects |
| `maintenance_restore_required` | Removed/renamed objects, incompatible constraints/types/data/job formats, uncertain review, or unavailable safe images | Refuse image rollback; use maintenance/recovery |

A nullable added column is only an example of a potentially compatible change.
An additive DDL label alone does not prove old application compatibility. Test
authenticated routes, writes, workers and representative retained data. The tool
enforces the recorded decision and revision; it cannot determine semantic
compatibility from SQL. Never run an automatic Alembic downgrade.

## Prepare the private rollback plan

After host security clearance, install the reviewed task 084 checkout and its
locked Python dependencies at `/opt/migrationguard`, root-owned and not writable
by platform or tunnel identities. The operator uses the platform administrator;
the restricted CI delivery account has no rollback command or new sudo grant.
No new service, timer or externally accessible endpoint is required.

Select the failed and previous successful manifest SHA256 directories under
`/var/lib/migrationguard/releases/`. Confirm the target's `receipt.json` belongs
to this environment and the target images are still cached. Do not prune the
last known good image pair or its signed receipt during the release window.

Create `/etc/migrationguard/rollback-plan.json` as root, mode 0600, with exactly
these fields (replace the example identities and revision after review):

```json
{
  "schema_version": 1,
  "environment": "staging",
  "failed_manifest_sha256": "<64 lowercase hex characters>",
  "target_manifest_sha256": "<64 lowercase hex characters>",
  "expected_database_revision": "0016_github_check_outbox",
  "decision": "same_revision",
  "reviewed_by": "<operator identity>",
  "reviewed_at": "2026-12-17T00:00:00+00:00",
  "rationale": "<schema, retained data and queue compatibility review>",
  "backward_compatibility_verified": true
}
```

The plan is bound to both manifests and this environment. Parent directories must
also be protected. Use `production` only for an independently reviewed production
incident; a staging success receipt cannot authorize a production rollback.

## Execute and validate

```sh
sudo /opt/migrationguard/.venv/bin/python \
  /opt/migrationguard/infra/deploy/rollback.py \
  --failed-manifest FAILED_MANIFEST_SHA256 \
  --target-manifest PREVIOUS_SUCCESSFUL_MANIFEST_SHA256 \
  --plan /etc/migrationguard/rollback-plan.json
```

The command takes the delivery file lock and PostgreSQL advisory lock `7282082`.
It verifies the target receipt using this host's Ed25519 key, checks manifest
structure, immutable cached image identity/source labels and the live revision,
then replaces only API, worker, dispatcher and web. Existing stopped containers
can be restarted if their image belongs to the reviewed pair; unknown or missing
containers require investigation. It neither builds nor pulls rollback images,
and does not start a migration, replace PostgreSQL/Redis or recreate data volumes.

Success requires exact target image references, trusted HTTPS `/readyz` including
PostgreSQL/Redis, the frontend, a responding Celery worker, and unchanged database
revision. Only then does the current image pointer advance. An additive rollback
records the live forward revision separately from the target manifest's declared
head; the pointer's `MIGRATION_HEAD` describes that manifest, not a database downgrade.

Inspect root-private `/var/lib/migrationguard/releases/rollback-events/`:

- `plan-SHA256.json` preserves the canonical reviewed decision.
- Each attempt has signed `started`, `compatible`, and `restored` events, or a
  signed `maintenance_required`/`failed` outcome. Events bind both manifests,
  the plan hash and environment. `restored` records revision before/after and time.
- Verify receipt signatures with the captured environment public key before
  exporting evidence. Never export signing keys or platform secrets.

After the tool succeeds, validate sign-in/session, tenant/project pages, a saved
snapshot/report and a representative queued operation before reopening traffic.
Inspect dispatcher reconciliation and duplicate protection. A failed rollback
does not claim recovery: retain evidence, keep maintenance in effect, and inspect
running references. The pointer can still describe the old release while a failed
replacement is partially applied. Re-review before retrying.

## Incompatible schema or data

Keep ingress and write producers paused. Preserve the failed database and logs;
do not overwrite the only copy. Follow [encrypted backup and clean restore](backup.md)
to restore a verified, compatible recovery point into a separate clean destination.
Select the matching image manifest and recover environment secrets separately.
Account for writes after the recovery point and reconcile durable jobs from the
restored PostgreSQL state rather than trusting Redis messages. Validate tenant
isolation, snapshots/reports, worker behavior and trusted HTTPS before switching
traffic. Record the approved data-loss window and recovery outcome. This is a
maintenance operation, not an image rollback or an automatic database downgrade.

## Reproduce the isolated drill

With the task 081 cached application images and the pinned fixture dependencies
available on a dedicated rootless Linux rehearsal runner:

```sh
export DOCKER_HOST=unix:///run/user/1001/docker.sock
python infra/deploy/verify-rollback.py --workspace "$HOME/private-rollback-drill"
```

Use a new private workspace for each run. The harness starts a random, isolated
Compose project with real PostgreSQL, Redis, API, Celery worker, dispatcher and
web. It seeds an HTTPS account/session, deploys a candidate returning HTTP 503,
restores the previous digest, retains an additive forward revision, and refuses
an incompatible review. It validates signed events and cleans up its own resources.
Only its temporary credential-free registry uses loopback HTTP; application smoke
verifies TLS with a fixture certificate without changing host/Windows trust.
Fixture manifests are explicitly verification-only; the installed root CLI cannot
accept them. See [task 084 evidence](task-084-verification.md) for scope and results.
