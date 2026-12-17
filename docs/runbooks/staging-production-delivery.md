# Staging and production delivery

`.github/workflows/deploy.yml` consumes the immutable release from task 081.
A successful Release workflow triggers staging. Production is a manual
`workflow_dispatch` on **main**, with the already-staged `release_tag` input,
followed by approval of the protected `production` environment by `Pranesh-I`.
Administrator bypass is disabled. Deployment credentials are unavailable to PR jobs.

## Admission and promotion

The prepare job runs on GitHub-hosted Ubuntu. It checks the published manifest's
GitHub asset SHA256, repository, version tag, current tag commit, main ancestry,
successful original CI run/attempt and all five jobs, and successful Release
workflow run/attempt. Both image references must be the expected role-specific
GHCR repository and immutable digest. The request contains metadata only.

The delivery job checks out the trusted main workflow commit with credential
persistence disabled. Its GitHub token has only contents, actions and packages
read permissions. Pinned SSH keys connect to the matching private VM through
the isolated executor. The token travels on SSH stdin, never in arguments or
artifacts. The host independently repeats provenance checks and verifies that
the matching trusted deployment job is active. Production also checks the
recorded environment approval and the Ed25519 signature of the exact successful
staging receipt. Changing a digest, source commit, revision or manifest hash
invalidates promotion.

Staging receipts are uploaded as
`delivery-staging-MANIFEST_SHA256-RUN_ATTEMPT`, retained for 90 days. Production
requires an unexpired receipt from a successful trusted staging workflow run;
restage the release if that evidence expires. Production creates its own receipt.
Each contains environment, manifest hash, tag, commit, both digests, locked
revision, smoke result, deployment run ID and timestamp. No credential is recorded.

## Host gateway and migration order

Platform SSH allows `mg-deploy` only from Windows management `.1` and the delivery
executor `.14`. PTY, agent and TCP forwarding are disabled. The account cannot
read runtime secrets, write deployed code or use Docker. Its only sudo command
is the root-owned, no-argument `/usr/local/sbin/migrationguard-deliver` wrapper.
The wrapper runs isolated Python and accepts a bounded JSON request on stdin.
There is no CLI option to skip provenance, substitute a registry or bypass approval.

Before enabling the wrapper, the installer makes the entire checkout, including
its virtual environment, root-owned and removes group/other write permissions.
For later operator source updates, first stop delivery scheduling, transfer only
reviewed source and extract with `umask 022` and
`tar --no-same-owner --no-same-permissions`. Run the root installer again before
resuming scheduling. Never deploy writable code behind a privileged wrapper.

The gateway holds a host lock, pulls both pinned images, and verifies architecture
and OCI source/version/commit labels. Registry login uses a temporary Docker
configuration that is removed after the request. It then runs the manifest's
backend image as the migration service with the separate migration role.
PostgreSQL advisory lock `7282082` serializes Alembic, with a bounded lock wait.
The migration must reach the manifest's exact revision before API, worker,
dispatcher or web replacement begins.

The delivery Compose overlay disables builds. After replacement, checks confirm
the exact image references, verified HTTPS frontend and dependency readiness,
and authenticated Celery worker response. Only a successful delivery signs its
receipt and atomically advances `/etc/migrationguard/current-release.env`.
Release manifests, candidate environment files and receipts remain root-private
under `/var/lib/migrationguard/releases/MANIFEST_SHA256/`.

A migration failure leaves existing services running. A later smoke failure
retains the previous release pointer but can leave candidate containers running;
inspect and recover as the operator. Automatic application/database rollback is
not part of task 082. Never automatically downgrade a migrated database.
Task 084 adds the [operator rollback procedure](deploy.md), with a signed previous
release, explicit schema compatibility review, unchanged database revision and
preserved signed rollback events. It is not automatically invoked by delivery.
`compose-host.sh` includes the current digest overlay for subsequent operations.

## Disposable local delivery executor

GitHub-hosted machines cannot reach VMnet8. A separate 1 GiB, two-CPU VMware VM
at `192.168.112.14` runs delivery as `mg-actions`, without sudo or Docker access.
It is separate from both rehearsal runners. Firewall rules allow inbound SSH
only from Windows management and outbound SSH only to the two platform VMs.
Rootless rehearsal engines and their controllers remain separate.

Provision with `provision-local.py --help` using profile `delivery`, a
checksum-verified Ubuntu image and a private workspace outside Git. Bootstrap
with `bootstrap-delivery.sh delivery management`. Install the official Linux
x64 Actions runner 2.339.1, SHA256
`54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f`.
The SDK belongs to `/home/mg-actions/runner`; install its dependencies with
`bin/installdependencies.sh` as administrator. Install `run-delivery-once.py` at
`/usr/local/lib/migrationguard/run-delivery-once.py`, root-owned mode 0755.
Pin SSH from its console public key, set the static address and create
`/var/lib/migrationguard-executor-ready`. Take a powered-off `delivery-clean`
snapshot with no runner registration, workspace, deploy secrets or job token.

The Windows operator runs a reviewed, frozen copy of `scripts/delivery-broker.py`
outside the mutable checkout, in a directory restricted to the operator. Its
private configuration has `vmx`, `workspace`, `vmrun`, `admin_key`, `known_hosts`.
`workspace` must contain only the task-owned executor VM; paths outside it are
rejected before VM operations. Use the authenticated operator GitHub CLI:

```powershell
python C:/Migration/.mg-task082/broker/delivery-broker.py `
  --config C:/Migration/.mg-task082/executor.private.json `
  --log C:/Migration/.mg-task082/broker/status.log
```

The broker accepts queued Deploy jobs only from trusted main workflow runs and
requires recorded approval before production. It mints a short-lived runner
registration token, restores and starts the VM, and registers an ephemeral
runner with **only** the job's unpredictable label. Default labels are disabled;
the workflow requests only that unique label. Operator OAuth credentials never
enter the VM. After one job, the broker stops the VM, restores the clean snapshot
and removes any remaining registration. Logs rotate at 1 MiB with three backups.

Keep the Windows operator and VMware available while delivery is queued.
Restart the broker manually after a workstation reboot; task 082 does not
install a Windows startup task. A stopped broker leaves jobs queued without
relaxing admission rules. Use `--once --dry-run` to check polling safely.
Update the reviewed SDK and clean snapshot together when changing its pinned version.

## Staging webhook ingress

The staging-only `migrationguard-webhook-ingress.service` runs a privilege-separated
Cloudflare quick tunnel to `https://127.0.0.1:8443`. Origin certificate verification
and SNI `staging.migrationguard.test` remain enabled. That Nginx listener accepts
only POST `/api/v1/webhooks/github`, limits bodies to 1 MiB and preserves raw bytes.
Other routes return 404; the API rejects invalid HMAC signatures with 401.
Private application pages on port 443 and SSH are never exposed by this tunnel.

Install official cloudflared 2026.12.0 with SHA256
`55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef`, then
run `install-webhook-ingress.sh` as the staging administrator. The manager
checks local signed readiness, waits for public DNS/TLS and a signed public
ping, then updates only the staging App's webhook URL, retaining SSL verification.
Its root-private state file records previous/current URL and update time. The
tunnel process runs as `mg-tunnel` with reserved host-only UID/GID `18061`,
without secrets or sudo. The App key stays with the root manager, outside that
process. The installer rejects a conflicting identity. During a reviewed upgrade
from the legacy dynamically assigned account, quiesce the staging services that
share its old UID before changing the tunnel identity. The service also applies
`ProtectProc=invisible` and removes `CAP_SYS_PTRACE`. Verify the new account is
distinct from all running platform container identities and that the tunnel
cannot read a same-mode benign container canary through `/proc/PID/root`.
See [systemd execution isolation](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html).

Quick tunnel addresses change after restart and can take several minutes to
resolve. This local staging setup depends on the workstation network and the
temporary tunnel service; use a named, managed ingress for sustained external
hosting. Production App webhooks remain inactive and uninstalled until needed.
Retire the legacy Windows relay only after GitHub's actual signed event succeeds.

See [task 082 verification](task-082-verification.md) for measured results and
the distinction between local fixture deployments and first live Actions delivery.
