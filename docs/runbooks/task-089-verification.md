# Task 089 production release verification

Verified 17 December 2026. MigrationGuard v0.1.0 is the official release deployed to both platform environments. The production owner, Pranesh-I, approved the exact successful staging manifest through GitHub's protected production environment. Production delivery and independent post-deployment verification succeeded.

## Release and deployment evidence

| Field | Verified value |
| --- | --- |
| Release | [v0.1.0](https://github.com/Pranesh-I/migrationguard/releases/tag/v0.1.0) |
| Source commit | `35007888b37fb10ce3526671b54ab02cf7913a26` |
| Protected main merge and five passing checks | [PR 11](https://github.com/Pranesh-I/migrationguard/pull/11), [main CI](https://github.com/Pranesh-I/migrationguard/actions/runs/50094472320) |
| Release build and publication | [Release run 50095360251, attempt 2](https://github.com/Pranesh-I/migrationguard/actions/runs/50095360251) |
| Manifest SHA-256 | `2a8101fd24adeb38657876424fa93e9328216f381de4ac741ff4d27051a16eb0` |
| Backend image digest | `sha256:7b4a71c09cc52daef0b17061a2d3130dfab6ad8233536557d7b1012cf28be6e8` |
| Web image digest | `sha256:4df82dff9a592e87c5df1c31e25d449cba50bb0e1194b332b54ad1df2cef717f` |
| Locked Alembic revision | `0017_retention_markers` |
| Signed staging receipt | [Successful staging run 50096840838](https://github.com/Pranesh-I/migrationguard/actions/runs/50096840838), 2026-12-17 16:15:16 UTC |
| Protected production review | Pranesh-I, approved against the same manifest, deployment 8638715021 |
| Signed production receipt | [Successful production run 50103130566](https://github.com/Pranesh-I/migrationguard/actions/runs/50103130566), 2026-12-17 16:49:59 UTC |

The release asset hash and both receipt archive hashes were verified against GitHub metadata. The staging receipt was independently verified with the production-pinned public signing key. Both host receipt signatures and their current-release pointers were verified after delivery. The API, worker and dispatcher use the exact backend digest and the web service uses the exact web digest on both hosts. Registry image identities, OCI revision and version labels, and the database revision match the manifest.

Independent private HTTPS checks confirmed frontend HTTP 200, PostgreSQL and Redis readiness, unauthenticated project-request HTTP 401, an authenticated operator project read, and authenticated Celery worker ping on both endpoints. The staging and production origins are `https://staging.migrationguard.test` and `https://production.migrationguard.test` on the private network.

## Security and recovery

The initial PR check exposed two integration regressions and six previously unreviewed HIGH package/advisory matches. The historical-schema fixture now uses explicit prior-schema inserts and the immutability assertion verifies the current owner-only trigger rejection. The fresh backend build confirmed the affected SQLite shell, Kerberos KDC and `dpkg-source` executables are absent. Debian bookworm has no listed fixes for the matching versions. Six exact package/version/advisory reviews were added after verifying reachability and package availability. The final main security gate reported zero blocking vulnerabilities and zero secret findings, with 75 HIGH and two CRITICAL reviewed backend matches still recorded. The reviews expire 2027-01-15. See [security checks](security-checks.md) and [the exact reviewed findings](../security-reviewed-findings.json).

With the owner's explicit authorization, both platform disk copies were preserved privately and source/copy SHA-256 values verified before maintenance. Staging's cloudflared account moved from the shared container numeric identity to reserved UID/GID 18061. `ProtectProc=invisible` is effective and both host and service-namespace reads of a private API canary were denied. The staging App's signed local and public webhook probes returned 204, with the public application route returning 404. After flushing and rotation, all 12 staging and nine production current journal files passed structural verification. The original historical evidence is preserved.

The previously documented writable privileged code and shared UID exposure windows cannot be reconstructed from retained records. Pranesh-I expressly accepted that historical risk for this release after the current controls passed. Both checkouts and virtual environments are root-owned without group/other write permissions. Post-release tests denied arbitrary sudo, Docker access, secret reads, privileged source writes and malformed gateway input for each deploy principal. Both platform configuration secrets are root-owned mode 0600 and both API containers are unprivileged.

Both actual hosts now have active monitor, encrypted backup, operations and retention timers. Retention previews found zero eligible records, the first bounded retention runs succeeded, and the operations inboxes were healthy with no alerts. Signed encrypted pre-migration backups of `0016_github_check_outbox` and post-migration backups of `0017_retention_markers` were copied to ACL-restricted operator storage separate from the platform VM disks. All four ciphertext hashes, signatures and authenticated decryption checks passed. At task 089, these copies covered VM disk failure and independent recovery storage was still pending. Subsequent [operational follow-up](operational-followup.md) verified private Drive storage and automated encrypted uploads with SHA-256 checks. The separately protected offline recovery identities and trusted signing public keys still await the operator destination. Keys, platform disks, raw journals and backups remain outside Git. The production rehearsal runner was temporarily stopped with no queued/running work to free workstation memory and was restarted and verified active. The disposable delivery executor was stopped, returned to its clean snapshot, and its registration removed.

## Staging demo on the official image

The normal GitHub reconciler ran directly from the official backend digest. The three read-only ShopSphere workloads refreshed current telemetry before re-verifying five authenticated stored reports and generating fresh analysis/check identities on existing PR heads. The temporary missing-heartbeat deployment was retired and normal OBSERVED coverage restored. All PRs remained open.

| Demo PR | Fresh verdict | Coverage | Rehearsal | GitHub check |
| --- | --- | --- | --- | --- |
| [Golden 4](https://github.com/Pranesh-I/migrationguard-demo/pull/4) | BLOCK | OBSERVED | PASSED | 154472400425 |
| [Additive 5](https://github.com/Pranesh-I/migrationguard-demo/pull/5) | PASS | OBSERVED | PASSED | 154472697140 |
| [Rename 6](https://github.com/Pranesh-I/migrationguard-demo/pull/6) | BLOCK | OBSERVED | PASSED | 154472851841 |
| [Invalid 7](https://github.com/Pranesh-I/migrationguard-demo/pull/7) | BLOCK | OBSERVED | FAILED | 154472535196 |
| [Missing coverage 8](https://github.com/Pranesh-I/migrationguard-demo/pull/8) | REVIEW | UNKNOWN | PASSED | 154477835454 |

The active staging reconciliation container is a temporary operator invocation of the approved backend digest and requires an operator restart after host reboot. The previous staged rename and its reviewer conditions remain documented in [task 087 evidence](../demo-evidence/task-087.json).

## Release transport recovery

The first official Release attempt published its backend package but received registry denial when pushing the web image. The web package already had Admin Actions access for the source repository. Retrying all jobs on the unchanged tag succeeded. The first production preparation then failed closed when the artifact ZIP endpoint returned HTTP 415 for the release asset media type. [PR 12](https://github.com/Pranesh-I/migrationguard/pull/12) corrected only Actions artifact media negotiation and its credential-stripping regression test. The receipt hash, signed payload, GitHub approval requirement and immutable application images remained the same. The focused delivery suite passed 25 tests, and all five PR and [corrected main CI](https://github.com/Pranesh-I/migrationguard/actions/runs/50102251444) checks passed. The subsequent production dispatch from corrected protected main `de6348d9f77f63091ed967d758120d2c14af7542` received the actual owner review and succeeded.

The [sanitized machine-readable evidence](../demo-evidence/task-089.json) records manifest, exact digests, signed receipts, review, independent checks, fresh demo identities, backup checks and operational state for task 090 acceptance.
