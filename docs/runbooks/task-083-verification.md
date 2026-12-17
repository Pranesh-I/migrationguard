# Task 083 verification

Verified on 17 December 2026 on branch `phase/encrypted-backup-restore`.
The implementation adds automated signed/encrypted PostgreSQL backups, retention,
strict off-host copying and a clean-target restore. Both environment modes were
exercised on an isolated Linux rehearsal VM using disposable labelled containers.

| Check | Result |
| --- | --- |
| Release/security-script/deployment regression suite | 84 passed |
| Existing platform-administrator permission tests | 2 skipped in the unprivileged rehearsal session |
| Real staging/production recovery drills | 2 passed |
| Real PostgreSQL custom dump, age encryption and Ed25519 receipt | Passed in both modes |
| Exported snapshot excludes an audit row written after the recovery point | Passed |
| Independent clean PostgreSQL destination and new role passwords | Passed |
| Tenant, snapshot hash, completed report and API session recovery | Passed |
| Cross-tenant report isolation after restore | 404 as required |
| Pending job after Redis message loss | Reconciled, republished and completed once |
| Repeated reconciliation/worker invocation | No duplicate report processing |
| Corrupted age authentication tag with a valid test-signer receipt | Rejected before creating destination tables |
| Wrong signing key, altered signed metadata and changed ciphertext | Rejected |
| Nonempty and unlabelled restore targets | Rejected |
| Real failed pg_dump | No new backup published; prior backup retained |
| Retention | Two valid copies retained; foreign, invalid, symlink and unknown data retained |
| Private config, directories and file permissions | Checked; unsafe paths rejected |
| Real one-shot user timers invoking the backup CLI | Passed for both environment modes |
| Generated host service/timer syntax and UTC calendar | Passed systemd-analyze checks |
| Encrypted off-host transfers to operator-only Windows storage | Signature, exact size and SHA256 verified for both |
| Python lint in the relevant backend and deployment contexts | Passed |

The 84-test suite includes the new backup admission/retention/permission cases
and existing release/delivery regressions. The two skipped checks require an
actual platform administrator; those audited hosts stayed off and were not used
to obtain a misleading fresh administrator check. No application source was changed.

## Measured recovery evidence

| Environment mode | Snapshot UTC | Backup duration | Restore duration | Recovery-point age at completion |
| --- | --- | --- | --- | --- |
| staging | 2026-12-17 04:41:23.323814 | 1.070 s | 2.299 s | 4.134 s |
| production | 2026-12-17 04:41:37.580669 | 0.852 s | 1.769 s | 3.210 s |

These are small synthetic fixture timings. Restore duration covers the utility's
verification, full authenticated decryption, pg_restore and revision check.
It excludes machine provisioning, human response, secret recovery and application
validation. Recovery-point age is elapsed time since the exported snapshot, not
a production data-loss guarantee. The restored head was
`0016_github_check_outbox` in both modes.

The environment fixtures used separate age identities and signing keys. Original
and restored databases were separate containers with fresh data and different
role passwords. Restoration preserved role names/ACLs, existing report content,
baseline snapshot and tenant boundaries. The source's real queued Redis message
was removed after PostgreSQL marked it published. On the restored database, the
normal reconciler recreated its outbox publication, the dispatcher sent the
UUID-only message, and the actual analysis worker completed it without duplicate
processing. Redis snapshots or wholesale job resets were not used.

The verified off-host encrypted copies were:

| Mode | Backup ID | Ciphertext bytes |
| --- | --- | --- |
| staging | `mg-staging-20261217T044123Z-4d391667156745a3b3311087ee976c2b` | 131023 |
| production | `mg-production-20261217T044137Z-00791f6ae7b74433a04677f11c300078` | 131050 |

Copies used the existing console-pinned management connection, independently
captured test signing public keys and the tracked `pull-backup.py` tool.
Ciphertext and signed receipts are outside Git in operator-only local storage.
No private age identity, signing key, password or plaintext dump was committed.

The reproducible harness pins its fixture images:

- PostgreSQL 16: `postgres@sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585`
- Redis: `redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe`

age 1.1.1 was supplied by the signed Ubuntu package repository. Test databases
used tmpfs storage and random loopback ports. The harness removed only its own
labelled containers/volumes and the test timers were stopped after verification.

## Rollout boundary and audit follow-up

The task verifies the implementation and isolated recovery workflow. It does
**not** claim that either actual platform database has a current operational
backup: staging `.10` and production `.11` stayed off, their preserved disks
were not modified, and no production backup timer or new privileged service
was installed on them. The prior audit's UID collision and staging journal
concern are still open. Timer activation and the first actual platform/off-host
backup must be recorded after environment clearance.

No new PR, main merge, release tag or deployment was created for this task.
The new branch retains earlier task commits for a future normal merge.
See [backup operation](backup.md) for key custody, retention, activation,
clean restore, recovery limits and reproduction commands.
