# ADR 0003 — GitHub checks, release identity and operational recovery

**Accepted — PostgreSQL v1**

## Context

A PR verdict and deployment result must be tied to immutable inputs, the current revision and the right environment. Release recovery should remain possible after service or broker failures while isolating deployment credentials.

## Decision

Use a least-privilege GitHub App with signed webhook intake, normalized durable delivery/outbox records and administrator-approved repository-to-environment binding. Resolve SQL by immutable GitHub revision and blob hashes. Publish a fixed compatibility check on the current exact PR head; revision, binding, approved fixture and generation checks fence superseded results. The report Details link requires an authenticated tenant session. Public demo ruleset verification establishes merge behavior on an eligible repository.

Gate platform releases on the exact reviewed main commit and successful required CI. Build backend/web images once, publish immutable digests and a release manifest with commit, CI provenance and migration head. Staging verifies the manifest and creates a signed receipt; reviewed production promotion consumes the same manifest and matching receipt. A separately audited dedicated host owns synthetic runner execution and its guest digest. Shared platform credentials remain isolated in per-environment protected stores. PostgreSQL backups are signed and age-encrypted with an independent recovery copy. Rollback uses signed predecessor selection and reviewed schema compatibility. Retention uses privileged bounded expiry while preserving durable identity and summary evidence.

## Consequences

Current-head verification and signed receipts avoid treating stale checks or wrong-image deployments as valid. Immutable release admission rejects unfinished branches and unrelated artifacts. Recovery needs an approved database-compatible plan or tested restore, recorded operator decisions and real environment measurements. Local fixture evidence does not attest to production rollout or operational backup age. See [GitHub operation](../runbooks/github-demo.md), [immutable release](../runbooks/immutable-release.md), [promotion](../runbooks/staging-production-delivery.md), [rollback](../runbooks/deploy.md), [backup](../runbooks/backup.md), and [incidents](../runbooks/incidents.md).
