# Local VMware staging and production hosts

Task 079 uses the operator-approved local VMware Workstation deployment with
locally trusted HTTPS. Production is a separate local environment on this
workstation, with its own platform, runner, database, CA and credentials. It is
available while the workstation and its VMs are running.

After task 080, use [the environment operations wrapper](environment-ops.md)
for every Compose operation. The commands below describe initial task 079
bootstrap; running only the original overlays would omit authenticated Redis
and the protected runtime secret configuration.

| Environment | Platform and HTTPS name | Dedicated runner |
| --- | --- | --- |
| Staging | `192.168.112.10`, `staging.migrationguard.test` | `192.168.112.12` |
| Production | `192.168.112.11`, `production.migrationguard.test` | `192.168.112.13` |

The VMnet8 subnet is `192.168.112.0/24`, gateway/DNS `192.168.112.2`, management
host `192.168.112.1`. Fixed addresses 10–13 are outside its DHCP pool 128–254.
The existing task 060 runner serves staging. The other three VMs have 2 vCPUs
and 2 GiB RAM each. Shared folders, clipboard, drag/drop and VNC are disabled.
Pin SSH host keys from the VMware serial console before using the network.

## Provision and configure

1. Obtain the Ubuntu 24.04 cloud OVA from its official source and independently
   verify the published checksum. Install VMware Workstation/OVF Tool and
   `pycdlib` on the Windows operator host. Run `infra/deploy/provision-local.py
   --image <verified-ova> --sha256 <published-sha256> --output <private-directory>`
   to review the inventory, then add `--apply`. Keep its keys, seeds and disks
   outside Git. `--resume` skips already imported VMs without rewriting their
   running configuration. The cloud-init bootstrap installs Docker, SSH key
   access, VM tools and role-specific services. To retry a failed bootstrap,
   run `bootstrap-host.sh <platform|runner> <staging|production>` as the VM admin.
2. On each guest, review `python3 infra/deploy/host-network.py --address
   <fixed-IP>/24 --gateway 192.168.112.2 --dns 192.168.112.2`; add `--apply` only
   after checking for address conflicts. Reconnect at the fixed address using
   the console-pinned host key. Keep each VM's administrative SSH key separate
   from its unprivileged runner key.
3. On the operator host, run `infra/deploy/local-pki.py --environment
   <staging|production> --address <platform-IP> --output <private-pki-directory>`.
   Each environment has a separate constrained 365-day CA and 90-day server
   certificate. Copy only its leaf certificate/key to the platform's
   `/etc/migrationguard/tls/` (directory 0700, private key 0600). Keep CA private
   keys on the operator host. Install the corresponding public CA on the
   platform and its runner. On Windows, inspect/import each public CA into the
   current user's Trusted Root store and add the two platform names to the
   administrator-managed hosts file. Map each runner's own broker name in its
   guest `/etc/hosts`. Never use insecure TLS options.
4. On each platform, deploy the reviewed checkout to `/opt/migrationguard` and
   generate separate secrets using `scripts/dev_env.py`. Protect `.env` with
   mode 0600. Add `PLATFORM_ADDRESS`, `PLATFORM_HOST`, `RUNNER_ADDRESS`,
   `TLS_CERT_FILE=/etc/migrationguard/tls/server.crt` and
   `TLS_KEY_FILE=/etc/migrationguard/tls/server.key`. Use the matching environment
   from the inventory above. Leave `RUNNER_IMAGE_DIGEST` unset until its runner
   passes the isolation audit.

   ```sh
   # Set ENV to staging or production on that environment's platform VM.
   docker compose -p mg-$ENV -f compose.yaml -f infra/deploy/compose.host.yaml up --build -d --wait
   docker compose -p mg-$ENV -f compose.yaml -f infra/deploy/compose.host.yaml run -T --rm migrate </dev/null
   docker compose -p mg-$ENV -f compose.yaml -f infra/deploy/compose.host.yaml up -d --build dispatcher
   python3 -m venv .venv
   .venv/bin/python -m pip install --require-hashes -r backend/requirements.lock
   .venv/bin/python infra/deploy/bootstrap-environment.py --environment "$ENV" --output /etc/migrationguard/operator.private.json
   ```

   Bootstrap creates one operator organization, project, environment and scoped
   runner credential in that environment's database. Its private identity file
   is root-only and outside the checkout. It refuses to overwrite an identity.
   An interrupted attempt preserves a mode-0600 pending identity. Inspect the
   failure and use `--resume` to continue with that same account and password.
   Keep account passwords and bearer credentials out of logs and Git.
5. On each runner, use the unprivileged `mg-runner` account and its rootless
   Docker daemon. Place the checkout at `~/migrationguard`; install
   `backend/requirements-dev.lock` into `.venv`. Build and push the guest image
   through a TLS-verified registry, then pull by immutable repository digest.
   The local verification used separate temporary loopback-only TLS registries,
   removed after pulling. Retain the pinned images on their corresponding VMs.

   ```sh
   export DOCKER_HOST=unix:///run/user/$(id -u)/docker.sock
   export PYTHONPATH=backend:.
   .venv/bin/python -m tools.runner_controller.audit --image "$GUEST_REFERENCE"
   TEST_REHEARSAL_IMAGE="$GUEST_REFERENCE" .venv/bin/python -m pytest -q tools/runner_controller/tests
   ```

   After the audit passes, set **that environment's** `RUNNER_IMAGE_DIGEST` to
   the audited `sha256:...` in its platform `.env` and recreate API and worker
   with the host Compose overlay. A newly built digest needs another audit.
6. Create `~/.config/migrationguard/runner.env` (directory 0700, file 0600) on
   each runner with `RUNNER_BROKER_ORIGIN=https://<its-platform-name>`,
   `RUNNER_TOKEN`, `RUNNER_ENVIRONMENT_ID`, `RUNNER_GUEST_IMAGE=<repo>@sha256:...`
   and `RUNNER_CA_FILE=/home/mg-runner/.config/migrationguard/broker-ca.pem`.
   Copy only its environment's public CA to that path. Install `runner.service`
   as `~/.config/systemd/user/migrationguard-runner.service` and the existing
   cleanup service/timer from `infra/deploy/systemd/`. Enable lingering and
   `systemctl --user enable --now migrationguard-runner.service
   migrationguard-runner-cleanup.timer`. Rootful Docker is masked on runners;
   the runner account has no sudo or root Docker group membership.
7. Copy and run `host-firewall.sh <platform|runner> 192.168.112.1 <peer-IP>` as
   each VM's administrator. Allow management SSH before enabling UFW. Platforms
   accept HTTPS from management and their dedicated runner, with HTTP redirect
   from management. The platform DOCKER-USER policy also filters published
   container traffic, and `migrationguard-edge.service` restores it after
   Docker restarts. Runners block outbound SSH, database and Docker TCP ports,
   and private HTTPS destinations other than their own broker. Public HTTPS
   remains available for verified registry and package downloads.

## Verify and operate

From Windows, `curl.exe --fail https://staging.migrationguard.test/readyz` and
the production equivalent must validate the certificate and report PostgreSQL
and Redis ready. HTTP redirects to the corresponding fixed HTTPS name. A
management request to `/api/v1/internal/runner/leases` returns 403. From the
paired runner, its valid credential receives 204 when the queue is empty; an
identity from the other environment must be rejected. Broker clients verify
certificates and hostnames with the explicit environment CA and ignore proxy
environment variables and redirects.

Run the platform audit as root with `PYTHONPATH=backend:. .venv/bin/python -m
tools.runner_controller.audit --platform-project mg-$ENV`. This checks all six
services, their privileges, volumes and absence of Docker socket access. Only
the web container may mount the reviewed read-only proxy template and TLS
files. Database and Redis ports have no host publication. From management and
runners, test that ports 5432, 6379, 2375, 2376, 8000 and 8080 are closed on
platform addresses. The opposite environment's HTTPS must be unreachable from
each runner. Confirm the controller, rootless engine and cleanup timer are
active and the UFW/edge policies survive a Docker restart.

Leaf certificates expire after 90 days. Regenerate with the existing matching
CA, deploy the leaf/key with the same permissions and recreate web to refresh
file mounts. Review expiry before renewal; CA rotation requires reinstalling
the public CA on its clients. Re-run TLS and platform checks after renewal.
Keep workstation sleep/shutdown in mind when scheduling local jobs. Backups,
release automation and broader handoff remain separate build-plan tasks.

See [task 079 verification](task-079-verification.md) for the measured result.
