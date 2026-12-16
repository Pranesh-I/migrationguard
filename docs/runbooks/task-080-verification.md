# Task 080 verification

Status: verified. Checks below were performed on 16 December 2026 on the
approved local VMware staging/production hosts, including recovery after
restarting both platform Docker engines.

Branch: `phase/environment-secrets-ops`, based on completed task 079 commit
`3e2e60d`. Existing main remains separate until a normal merge PR is approved.

| Check | Staging | Production |
| --- | --- | --- |
| GitHub deployment environment, separate SSH secret and pinned host key | Configured | Configured |
| Main branch and v* tag deployment restrictions | Verified | Verified |
| Required owner review and administrator bypass disabled | Not required | Verified |
| Deploy account has no sudo, Docker membership or runtime secret access | Verified | Verified |
| Staging SSH deploy key rejected on production | Verified | Verified |
| Authenticated Redis, private ports and trusted HTTPS readiness | Passed | Passed |
| Rootless runner controller and cleanup services | Healthy | Healthy |
| Per-minute platform and runner monitoring | Healthy | Healthy |
| Deployment/secret/monitor unit and regression tests on Linux | 15 passed | 15 passed |
| Actual GitHub App key readable by API and authenticates with GitHub | Passed | Passed |
| Signed HTTPS webhook ping / invalid signature | 204 / 401 | 204 / 401 |
| Other environment's webhook signature | 401 | 401 |
| Authenticated background worker and sampled logs without credentials | Passed | Passed |
| Docker restart, firewall restore, monitoring and integration recovery | Passed | Passed |
| Task 079 platform isolation, closed private ports and scoped broker regression | Passed | Passed |

The deployment environments contain different `DEPLOY_SSH_KEY` secrets.
Public deployment metadata is held in environment variables. Runtime database,
Redis, App and operator credentials stay in host-local files outside Git.
The existing separate scoped runner tokens remain on their corresponding runner
VMs. Both environments have independent database role passwords, Redis passwords,
App IDs, App keys and webhook secrets. The staging App ID is `6163185`; production
is `6242435`, `MigrationGuard Prod Pranesh-I`. The owner registered that private
App with webhook delivery disabled and was instructed to leave it uninstalled
until reviewed integration. Both actual keys authenticated with GitHub; their
permissions were exactly Contents/read, Pull requests/read, Checks/write and
Metadata/read, owned by `Pranesh-I`.

The API, worker and dispatcher use the authenticated environment broker. Redis
config and App key mounts are read-only and mode 0600. Secret preparation keeps
existing database roles intact, preserves the Redis credential across retries,
checks environment identity and refuses unsafe inputs. Tests exercise these
controls and monitor failure/expiry detection. Both live workers replied over
their authenticated brokers. Repeated secret preparation preserved the existing
database credentials, Redis password and bind-mounted file identities.

The staging webhook route is prepared at the local trusted HTTPS origin. Its
current GitHub development relay has not been cut over. A publicly trusted
webhook ingress and reviewed delivery workflow remain task 082. The deploy
account can stage incoming files but cannot promote services until that task
adds a narrow deployment mechanism. No persistent Actions runner was installed.

Logging retains the existing reduced proxy access fields and rotating Docker
logs. Host journals are bounded; monitoring emits only bounded status and
booleans. Each environment's sampled application/monitor logs were checked against its
actual credential values without printing those values. Python lint and shell
syntax checks passed for the operational tooling.

The source scan compared actual runtime credential values and deployment keys
against tracked/proposed files without printing them; no matches were found.
GitHub deployment variable values were read back and checked. The full Compose
configuration validated on both platforms. The five PR checks still run when
a PR is opened; these results describe local deployment verification.
See [environment operations](environment-ops.md) for the procedure.
