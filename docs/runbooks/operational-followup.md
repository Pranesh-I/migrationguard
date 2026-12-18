# MigrationGuard operational follow-up

## Independent recovery storage

The operator approved a private Google Drive folder for encrypted archives and signed receipts. Six retained recovery points, three per environment, were copied there. The provider returned the expected SHA-256 and byte length for all 12 files and confirmed owner-only permissions on the folder and files. The sanitized [verification record](../demo-evidence/operational-followup.json) contains the copy checks. Use the operator's private records to find the Drive objects and the pinned signing keys.

The Windows `MigrationGuard Verified Backup Pull` task runs at 09:00 and 21:00 local time, after the platform backup windows, under the signed-in operator's account. It catches up after a missed start and ignores overlapping invocations. Its first scheduled execution returned 0 and reverified all six signed backup pairs. The task syncs to the private workstation recovery store. Uploading later pairs to the private Drive folder is a separate step. The cloud copy covers loss of the workstation's archive disk. Recovery after total workstation loss still requires the separately protected offline copy of the age identities and trusted signing public keys, pending the operator's destination.

On a new operator machine, provision the private destination, pin both SSH host identities and both signing public keys, and create a private config from [the example](../../infra/deploy/sync-backups.example.json). Use trusted Python with the locked cryptography requirement and schedule the helper after the host backup windows.

```sh
python infra/deploy/sync-backups.py --config /private/sync-backups.json
```

For each independent cloud copy, compare the provider's SHA-256 and size with the helper output. Keep archives and receipts paired by backup ID. During recovery, retrieve both files and use the independently pinned signing public key and offline age identity with [the restore procedure](backup.md#restore-into-a-clean-environment).

## Persistent staging reconciler

The staging delivery profile manages the reconciler as a Compose service pinned to the approved backend digest. Docker starts it after a host boot with `unless-stopped`. The service uses the runtime database identity, the staged App key mount and bounded logging, and publishes no host port. Production delivery omits the GitHub profile. Staging deployment and rollback verify the reconciler image along with the platform services.

```sh
sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging ps github-reconciler
sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging up -d --no-build --no-deps github-reconciler
```

Use the `up` command after an intentional operator stop, or when activating this service for the first time on a released staging host. Before a first activation, stop the previous one-off reconciler to avoid running two instances. A staging VM reboot with zero queued or running jobs proved automatic startup on v0.1.0 and verified TLS PostgreSQL/Redis readiness. The existing public ingress uses a quick-tunnel hostname that may change after reboot. The operations inbox remains the alert destination until an external destination is authorized.
