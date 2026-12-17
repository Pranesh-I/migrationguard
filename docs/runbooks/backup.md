# Encrypted platform backups and clean recovery

Task 083 provides signed, age-encrypted PostgreSQL backups, a systemd timer,
verified off-host copies and a clean-target restore. PostgreSQL is the durable
source of truth. Redis messages are rebuilt by the existing outbox/reconciler;
Redis data is not backed up. Reports, findings, tenants, snapshots, job state,
outbox rows, audit records and application sessions are inside the database dump.

The implementation and both environment recovery drills are verified. The actual
staging/production VMs stayed off after the security audit; their timers were
**not installed or enabled** by task 083. Their shared-UID/journal audit findings
remain unresolved. Do not interpret the isolated drill as an operational backup
of either platform's current database. Activate on cleared hosts and record the
first successful backup and off-host copy before relying on the schedule.

## Keys and protected storage

Use a different native age recipient for each environment. Generate its private
identity on the trusted recovery/operator machine, outside the platform VM:

```sh
umask 077
age-keygen -o staging-age-identity.txt
age-keygen -y staging-age-identity.txt
```

Keep the identity in the offline secret store and an independent recovery copy.
Install only the public `age1...` recipient on its platform. Loss of all private
identity copies makes those backups unrecoverable. A compromised backup host
cannot decrypt historical copies using the public recipient alone.

The installer generates a separate root-private Ed25519 signing key at
`/etc/migrationguard/secrets/backup-signing.pem`. Independently copy and pin
`/etc/migrationguard/backup-signing.pub` on the recovery/operator machine.
Verify its fingerprint through the existing trusted management connection.
Keep old trusted public keys when rotating signing keys. Never accept a signing
key supplied by an untrusted backup package: age encryption alone does not
authenticate who created a dump for a public recipient.

Backups live under root-owned `0700` `/var/backups/migrationguard`; completed
backup directories are `0700` and both files are `0600`. Each directory holds
only `database.dump.age` and `receipt.json`. The signed receipt binds environment,
backup ID, snapshot timestamp, PostgreSQL major, Alembic revision, recipient,
ciphertext hash and size. Source keys, DSNs and plaintext dumps never enter it.
The deploy SSH account receives no new sudo or backup-read access.

## Install and schedule after host clearance

Requires Linux, Docker, age, a protected `/opt/migrationguard` checkout and its
locked Python environment. Install age from the signed Ubuntu package repository.
Transfer reviewed source without group/other write permissions; the installer
rejects an unsafe checkout instead of exposing it behind a root service.

```sh
cd /opt/migrationguard
sudo .venv/bin/python infra/deploy/install-backup.py \
  --recipient PUBLIC_AGE_RECIPIENT --retention-days 14
# Review /etc/migrationguard/backup.json and the service/timer before activation.
sudo .venv/bin/python infra/deploy/install-backup.py \
  --recipient PUBLIC_AGE_RECIPIENT --retention-days 14 --enable
sudo systemctl start migrationguard-backup.service
sudo systemctl list-timers migrationguard-backup.timer
sudo journalctl -u migrationguard-backup.service --since '1 day ago'
sudo .venv/bin/python -I infra/deploy/backup.py catalog \
  --config /etc/migrationguard/backup.json
```

Each host uses its own environment marker, container and keys. The timer runs
at **02:00 and 14:00 UTC** (task 085), with up to 15 minutes random delay and catch-up after a
missed run. Failures exit nonzero and are visible in systemd; no external alert
destination is configured. Check successful receipt timestamps and off-host
transfer timestamps daily. A stopped VM cannot make backups.

Backups use the existing PostgreSQL container's administrator over its local
socket; the utility does not put passwords in arguments. It shares advisory lock
`7282082` with deployment migrations, exports a repeatable-read snapshot and
passes it to pg_dump. The encrypted header records metadata from that same
snapshot. Concurrent later writes are excluded consistently. The custom dump
streams through age; only ciphertext is stored on the backup filesystem.

Temporary directories are private. Diagnostic scratch data is restricted to tmpfs.
Both dump and encryption must succeed without diagnostics before a signed
artifact is published. Files and directories are fsynced before publication.
Failed runs remove their own partial pair and do not prune previous backups.
The 15-minute process timeout is below the service's 20-minute limit.

## Retention and off-host copies

Default local retention is **14 days**, while retaining at least the newest two
verified backups even if both are older. Pruning runs only after successful
publication. It skips invalid signatures/hashes, foreign environments, symlinks
and unexpected directory contents. It deletes only the two known artifact files
and their empty directory. Key rotation or damaged artifacts may require manual
retention review; do not bulk-delete unknown data. Keep off-host retention at
least as long and protect it from the platform's credentials.

A backup left on the platform disk does not protect against disk loss. Copy each
successful encrypted backup to an independent host/storage system. The included
pull tool uses strict pinned SSH, the existing administrator's scoped management
connection, an independently pinned signing key, bounded transfer sizes and
ciphertext SHA256 verification. It atomically publishes a complete verified copy
and refuses replacement of an existing backup directory.

```sh
python infra/deploy/pull-backup.py \
  --host PLATFORM_IP --user mg-admin --identity /private/platform-admin-key \
  --known-hosts /private/console-pinned-hosts \
  --repository /var/backups/migrationguard --backup-id SIGNED_BACKUP_ID \
  --trusted-key /private/pinned-backup-signing.pub --output /private/off-host-backups
```

The Linux output directory must be owner-private. On Windows, provision the
output directory ACL for the operator, SYSTEM and/or local Administrators only;
the tool refuses broader access. Use a trusted Python environment with the locked
cryptography dependency. Never use SSH host-key scanning as deployment trust.
Schedule this operator-side pull in the site's existing scheduler after each
backup, or perform it manually and record success. This task does not register a
Windows startup task or change access to an external storage service.

## Restore into a clean environment

Preserve the failed environment and evidence first. Use a separate trusted restore
machine/container, the same PostgreSQL major and an empty database. Restore only
archives from a trusted signing key: PostgreSQL dump restoration can execute SQL
and functions from its source. Inspect/rebuild from trusted material if the source
host is suspected compromised. Start no worker, dispatcher or public integration
until recovery validation is complete.

1. Provision the exact migration/runtime role names with **new** role passwords
   using `infra/postgres/10-platform-roles.sh`. Create a fresh database owned by
   `migrationguard_migrator`. Runtime role must have CONNECT and schema usage.
   Do not run Alembic before restoring; the dump already contains its schema/head.
2. Label only the clean PostgreSQL container with
   `com.docker.compose.service=platform-db` and
   `com.migrationguard.restore-target=true`. Never add the restore label to a live
   platform container. Only its private/local PostgreSQL port should be reachable.
3. Copy `infra/deploy/restore.example.json` outside Git and set its actual target
   identity and source environment, owner mode `0600`. Create its tmpfs runtime
   directory mode `0700`. Ensure enough RAM/tmpfs for the full decrypted archive;
   disable swap or use encrypted swap on the trusted recovery machine.
4. Bring the encrypted backup, separately pinned signing public key and offline
   age identity to the recovery machine. Keep the private identity outside the
   archive and original platform. Preserve original role names even when choosing
   a new database name or rotating role passwords.

```sh
sudo install -d -m 0700 /run/migrationguard-restore
sudo .venv/bin/python -I infra/deploy/backup.py restore \
  --config /private/restore.json --backup /private/SIGNED_BACKUP_ID \
  --identity /private/offline-age-identity.txt \
  --trusted-key /private/pinned-backup-signing.pub
```

The utility verifies signature, environment, ciphertext hash/size and PostgreSQL
major; refuses nonempty/unlabelled targets; fully authenticates decryption into
an unlinked tmpfs file; and checks the encrypted header before starting pg_restore.
Restore is one transaction, retains database ACLs and creates objects under the
migration role. It checks the final Alembic revision and reports restore duration
and recovery-point age. No automatic DROP, database overwrite or downgrade exists.

Role passwords, GitHub App private keys, Redis credentials, TLS private keys and
the offline age identity are **not** backed up by pg_dump. Recover or rotate those
from their independent secret stores and update the new environment's private
configuration before starting services. Retained application sessions and service
token hashes remain sensitive; rotate/revoke them when incident response requires it.
Preserve the deployed signed release manifest and matching image references with
the recovery records. The dump's Alembic head does not identify an application
release or replace its image manifest.

## Validate data and recover Redis work

Use the matching application image/revision, private runtime credentials and a
fresh Redis instance. Verify tenant ownership, baseline snapshot/hash, completed
report content and pending job state through the API, including a cross-tenant
404 check. Keep integrations paused while testing. The recovery drill exercises
these real API paths.

Start the normal dispatcher with `python -m app.jobs.dispatch_service` after
validation, then workers. It calls `reconcile_once` every 30 seconds and publishes
pending outbox work. Queued jobs whose last publication is more than three minutes
old are republished; expired worker leases are requeued or exhausted under the
existing attempt policy. Do not reset every job, mark all outbox rows unsent or
restore Redis's old messages. Durable leases/idempotency prevent duplicate reports.
The dedicated GitHub reconciler/outbox also needs its normal configuration and
reviewed activation when GitHub integration is enabled.

The twice-daily schedule is not point-in-time recovery: its normal recovery-point
gap can approach 12 hours plus random delay, run time and off-host copy lag.
Task 085 alerts when the newest signed on-host recovery point is older than
24 hours. A stopped host, failed copy or outage can exceed that target.
Recovery-point **age** is measured from the exported snapshot; it is not a promise
that every newer business action is recoverable. Measure recovery times on real
database sizes and include provisioning, secret recovery and validation in RTO.

## Reproduce the isolated drill

Use a Linux operator environment with Docker, age, the locked backend development
dependencies and a working systemd user session. It creates only unique labelled
PostgreSQL/Redis containers on random loopback ports. Images are digest-pinned,
test passwords are generated privately and only owned fixtures are removed.

```sh
DOCKER_HOST=unix:///run/user/$(id -u)/docker.sock \
  .venv/bin/python infra/deploy/verify-backup.py \
  --workspace "$HOME/.migrationguard-backup-drill"
```

Both source environment modes are tested with separate age/signing keys, clean
databases, a real user timer, consistent snapshot boundaries, report/API recovery,
Redis loss, tampered authenticated content, nonempty target refusal and failed
dump cleanup. Test private age/signing keys are disposable; retained artifacts
contain ciphertext, signed receipts and public verification keys only.
See [task 083 verification](task-083-verification.md) for measured results and rollout status.
