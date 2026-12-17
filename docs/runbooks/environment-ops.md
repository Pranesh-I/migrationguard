# Environment secrets and operations

Task 080 extends the [local VMware hosts](local-vmware-hosts.md). GitHub has
separate `staging` and `production` deployment environments. Each has a different
`DEPLOY_SSH_KEY` secret, a console-pinned `DEPLOY_KNOWN_HOSTS` variable and its own
`DEPLOY_HOST`, `DEPLOY_USER`, `APP_ORIGIN` and `DEPLOY_NETWORK` variables.
Production requires review by the repository owner. Both environments accept
only the `main` branch and `v*` tags. The owner can approve their own production
run because this is a single-operator repository; administrator bypass is off.
Candidate ancestry and successful CI must still be verified by release/delivery
workflows in tasks 081 and 082.

## Credential placement

| Credential or configuration | Private location | Consumer |
| --- | --- | --- |
| Three independent PostgreSQL role passwords | `/etc/migrationguard/secrets/platform.env` | DB bootstrap, API/runtime, locked migration process |
| Separate environment Redis password and authenticated broker URL | Same private environment file | API, worker and dispatcher |
| Redis server password/config | `/etc/migrationguard/secrets/redis.conf` | Redis only, read-only bind |
| Environment GitHub App ID and webhook secret | Private environment file | API |
| GitHub App private key | `/etc/migrationguard/secrets/github-app.pem` | API, read-only bind |
| Operator account password | `/etc/migrationguard/operator.private.json` | Local operator only |
| Scoped runner token | Runner `~/.config/migrationguard/runner.env` | Matching runner controller only |
| Deploy SSH private key | Corresponding GitHub environment secret and restricted operator storage | Trusted deployment transport |
| Deploy SSH public key | `mg-deploy` authorized keys | Matching platform SSH server |

Secret directories are root-owned 0700. Environment files and private keys are
0600. The App key is owned by the API image's actual unprivileged numeric UID;
Redis config is owned by its explicit UID 999. Only those specific files enter
their containers. Runner tokens and deployment private keys never enter platform
containers. Session cookies use random database-backed session tokens; the app
does not require an invented shared session-signing secret.

The staging App is the existing private demo App. Production requires an independent
private App, key and webhook secret. Its webhook must stay inactive and it remains
uninstalled until a reviewed production integration is needed. Registration uses
GitHub's account-owner approval flow. Only Contents/read, Pull requests/read,
Checks/write and implicit Metadata/read are required.

Prepare a mode-0600 GitHub input file outside the checkout with `environment`,
`app_id`, `private_key` and `webhook_secret`. Do not paste it into shell arguments
or logs. On the matching platform, use its administrator account:

```sh
cd /opt/migrationguard
ENV=staging # use production only on its separate platform
API_UID=$(sudo docker compose -p mg-$ENV -f compose.yaml -f infra/deploy/compose.host.yaml exec -T api id -u)
sudo .venv/bin/python infra/deploy/prepare-secrets.py \
  --environment "$ENV" --existing-env .env \
  --github-input /etc/migrationguard/github-input.private.json \
  --output /etc/migrationguard/secrets --application-uid "$API_UID"
sudo bash infra/deploy/compose-host.sh "$ENV" config --quiet
sudo bash infra/deploy/compose-host.sh "$ENV" up -d --wait --force-recreate
```

Preparation preserves existing database credentials and reuses a previously
generated Redis password. It rejects mismatched environment identities, broad
input permissions, duplicate environment keys and output inside the checkout.
It prints only configuration counts, the environment name and public App ID.
Use the full wrapper for subsequent migration, restart and inspection commands
so the authenticated broker and mounted credentials are always included. Avoid
printing resolved Compose configuration or container environments.

## Deployment access and network route

`configure-deploy-user.py` installs `mg-deploy` with a different Ed25519 key on
each platform. SSH allows that key only from management address
`192.168.112.1` and isolated delivery executor `192.168.112.14`; PTY, agent and TCP forwarding are disabled. The account can
write `/var/lib/migrationguard/incoming`, but cannot read runtime secrets,
modify the deployed checkout or access Docker. Its only sudo permission is the
no-argument `/usr/local/sbin/migrationguard-deliver` gateway from task 082.
The root-owned gateway independently verifies GitHub provenance before applying
anything. The whole checkout and Python environment are root-owned and deny
group/other writes. Do not add the deploy account to the Docker group or grant
unrestricted sudo. See [delivery operation](staging-production-delivery.md).

GitHub-hosted runners cannot reach private VMnet8 addresses. Delivery therefore
uses a disposable executor on the management network. The operator broker
registers it for one trusted job with a unique label, then powers it off and
restores its clean snapshot. SSH remains private. Keep
deployment secrets away from PR jobs and untrusted code. Use strict host-key
verification with the environment's pinned host key; never scan and trust a key
during the same deployment connection.

The staging cutover destination is
`https://staging.migrationguard.test/api/v1/webhooks/github`. The exact ingress
route accepts POST only, limits bodies to 1 MiB and passes original bytes to
the API's signature verifier. A correctly signed ping returns 204 and an
invalid signature returns 401. The private CA and local DNS name are for local
clients. GitHub delivery needs a public HTTPS ingress with a publicly trusted
certificate and a tightly scoped connection to this route. Task 082 installs
the staging-only tunnel to a separate loopback HTTPS listener on port 8443,
and retires the old development relay after actual signed delivery succeeds.
The manager waits for public DNS, verified TLS and a signed readiness probe
before updating the App URL. GitHub SSL verification stays enabled.

## Logs, monitoring and credential rotation

Docker logs rotate at 10 MiB with three files per service. Host journals are
bounded to 100 MiB persistent / 50 MiB runtime and seven days. Proxy access logs
contain status, method, timing and request ID. They omit paths, queries,
headers and payloads. Keep Uvicorn access logging disabled. Do not enable shell
tracing around secrets or publish raw Docker/journal output as CI artifacts.

Every host has `migrationguard-monitor.timer`, running once per minute. Platform
checks cover certificate-valid HTTPS dependency readiness, all six platform
services, firewall activity, certificate validity of at least seven days and
disk space of at least 15% / 1 GiB. Runner checks cover the rootless engine,
controller and cleanup timer, plus disk space. Results contain booleans and a
`healthy` or `attention` status; raw exceptions are suppressed. A failed check
exits nonzero and is visible in systemd/journald. No external alert recipient
is configured.

```sh
# Platform operator
sudo systemctl list-timers migrationguard-monitor.timer
sudo journalctl -u migrationguard-monitor.service --since '15 minutes ago'
# Unprivileged runner account
systemctl --user list-timers migrationguard-monitor.timer
journalctl --user -u migrationguard-monitor.service --since '15 minutes ago'
```

For rotation, write replacement material into the private store, update the
matching GitHub environment secret when applicable, recreate affected services
to refresh bind-mounted file identities,
and verify readiness and the affected authenticated workflow. Revoke the old
GitHub key or runner credential only after the new identity works. Coordinate
Redis server and all three broker clients in one maintenance operation. Editing
PostgreSQL container variables does not rotate existing database role passwords;
use a separately reviewed database rotation procedure. Recheck App key numeric
ownership when changing the runtime image user. Use the [encrypted backup and
clean restore runbook](backup.md) for task 083. Platform timer activation remains
pending environment clearance; broader external alerting remains later handoff work.

See [task 080 verification](task-080-verification.md) for measured results.
