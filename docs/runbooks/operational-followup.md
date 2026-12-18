# MigrationGuard operational follow-up

## Independent recovery storage

The operator approved a private Google Drive folder for encrypted archives and signed receipts. Six retained recovery points, three per environment, were copied there. The provider returned the expected SHA-256 and byte length for all 12 files and confirmed owner-only permissions on the folder and files. The sanitized [verification record](../demo-evidence/operational-followup.json) contains the copy checks. Use the operator's private records to find the Drive objects and the pinned signing keys.

The Windows `MigrationGuard Verified Backup Pull` task runs at 09:00 and 21:00 local time, after the platform backup windows, under the signed-in operator's account. It catches up after a missed start, ignores overlapping invocations and retries failed runs up to three times at two-minute intervals. Its first scheduled execution returned 0 and reverified all six signed backup pairs. The task verifies the private workstation recovery store and uploads missing encrypted archives and signed receipts to the same private Drive folder. A scheduled test uploaded a fresh pair and verified SHA-256 and byte length for all 20 files across 10 recovery points. The cloud copy covers loss of the workstation's archive disk. Recovery after total workstation loss still requires the separately protected offline copy of the age identities and trusted signing public keys, pending the operator's destination.

On a new operator machine, provision the private destination, pin both SSH host identities and both signing public keys, and create a private config from [the example](../../infra/deploy/sync-backups.example.json). Use trusted Python with the locked cryptography requirement and schedule the helper after the host backup windows.

```sh
python infra/deploy/sync-backups.py --config /private/sync-backups.json
```

For each independent cloud copy, compare the provider's SHA-256 and size with the helper output. Keep archives and receipts paired by backup ID. During recovery, retrieve both files and use the independently pinned signing public key and offline age identity with [the restore procedure](backup.md#restore-into-a-clean-environment).

### Scheduled Drive transfer

Use an operator-approved rclone connection pinned by `root_folder_id` to the existing private recovery folder. Keep rclone's OAuth config and the scheduler config in an owner-restricted local directory. The scheduler config's optional `drive` object accepts `remote` (the config section name), `folder_id`, `rclone_executable` and `rclone_config` (absolute local paths). The transfer checks the remote type, folder ID and approved scope before use. The default scope is `drive.file`. When the operator explicitly approves the broader `drive` grant, set `approved_scope` to `drive` in the private scheduler configuration. This OAuth grant permits account-wide access. Every helper operation explicitly pins the existing backup folder and strips rclone environment overrides. The per-file scope may be insufficient for files created by another OAuth application. Confirm that the existing recovery objects are visible with `--verify-drive-only` before enabling uploads to prevent duplicates. See [rclone's Drive scope documentation](https://rclone.org/drive/#scopes).

Use `run-backup-sync.ps1` as the scheduled action with the private sync configuration. It writes a bounded last-run status and preserves the last successful run separately. An SSH, signature, ciphertext, Drive, or checksum error returns a failing exit code. A retry checks for matching existing objects before uploading. The helper verifies the archive's age header and only transfers the verified ciphertext and signed receipt, using immutable copies and checking Drive size and SHA-256 after each new file. Recovery identities stay in separate protected storage. Read-only listings retry shared-project rate-limit errors up to five attempts, waiting 60 seconds between attempts. Transfers fail closed on other errors. After a platform boot, run its existing `migrationguard-backup.service` if the backup catalog is unavailable before the first timed backup, then retry the Windows task.

## Persistent staging reconciler

The staging delivery profile manages the reconciler as a Compose service pinned to the approved backend digest. Docker starts it after a host boot with `unless-stopped`. The service uses the runtime database identity, the staged App key mount and bounded logging, and publishes no host port. Production delivery omits the GitHub profile. Staging deployment and rollback verify the reconciler image along with the platform services.

```sh
sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging ps github-reconciler
sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging up -d --no-build --no-deps github-reconciler
```

Use the `up` command after an intentional operator stop, or when activating this service for the first time on a released staging host. Before a first activation, stop the previous one-off reconciler to avoid running two instances. A staging VM reboot with zero queued or running jobs proved automatic startup on v0.1.0 and verified TLS PostgreSQL/Redis readiness. The existing public ingress uses a quick-tunnel hostname that may change after reboot. The operations inbox remains the alert destination until an external destination is authorized.

## Remaining operational items

The original 90 build tasks are Done and Verified. The same Excel tracker records three completed operational follow-ups and these five remaining items. Status checked on 18 December 2026.

| Tracker ID | Pending item | Required completion |
| --- | --- | --- |
| OF-04 | Separate offline recovery key custody | The operator provides a protected offline destination. Copy and verify recovery identities and trusted signing public keys there. |
| OF-05 | Stable staging webhook hostname | Provision stable ingress, update the webhook configuration and verify signed webhook delivery and report access. |
| OF-06 | External operational alerts | Select and authorize a destination, configure delivery and verify a test alert and recovery notification. |
| OF-07 | Review and merge operational follow-up changes | [PR #14](https://github.com/Pranesh-I/migrationguard/pull/14) remains open against main. Review the latest commit and required CI checks, then use a normal merge commit preserving the individual task commits. |
| OF-08 | Reassess expiring security exceptions | Rerun scans and reassess the [reviewed findings](../security-reviewed-findings.json) before their 15 January 2027 expiry. Remediate or renew reviewed exceptions with evidence. |

Shared Google project quota errors remain an operating limitation handled by bounded read and scheduler retries. The automated upload follow-up is complete. The successful scheduled run verified 20 files and the repeat uploaded zero files.
