# Operator handoff

The platform operator owns the staged and production deployments, monitors, credential lifecycle, release admission and recovery. For the current single-operator installation the recorded owner is Pranesh-I. Project administrators own environment baselines, service inventory and authorized migration decisions. A reviewer should use the authenticated report and the check attached to the exact current PR head. Record exceptions through the organization's reviewed change process.

For a developer reproducing the application, start with [clean-clone development](clean-clone.md). For release evidence, start with the [demo record](../demo.md), the [release verification procedure](../../README.md#release-candidate-verification) and the [architecture decisions](../adr/README.md).

## Deployment ownership and trust boundaries

| Role | Responsibility and access |
| --- | --- |
| Application user / developer | Authenticated tenant-scoped inventory, uploads, job status and reports according to membership role |
| Organization administrator | Approve baseline and GitHub binding, manage project/service inventory, issue or revoke scoped tokens |
| Platform administrator | Protected host code and secrets, migrations, configuration, monitoring, incident diagnosis, backup and recovery |
| Dedicated rehearsal controller | Unprivileged rootless Docker, a single environment credential and immutable approved guest image. No access to platform Docker or database credentials |
| Deployment executor | Private-network transport of a verified manifest into the restricted host gateway using pinned SSH and a job-specific runner label |
| Release reviewer | Review the exact commit and evidence, approve eligible production workflow, record the signed staging receipt |

The default local development configuration is a loopback HTTP Compose stack. It has its own platform database and Redis, and its separate ShopSphere fixture database. The supported operator deployment has distinct HTTPS staging and production platform VMs and separate rootless runners. See [local VMware host provisioning](local-vmware-hosts.md) and [environment operations](environment-ops.md). The external GitHub webhook ingress exposes only the required signed POST path. Docker access stays outside application services, and release transport uses the restricted gateway.

### Required operator prerequisites

- Review the appropriate local VM provisioning guide, obtain the approved base image and verify its checksum. Keep system images and management keys in private operator storage.
- Install Linux, Docker and the approved Compose plugin on platform hosts, and the locked Python 3.12 runtime. The dedicated rehearsal VM requires rootless Docker with the verified guest isolation profile, systemd user services and approved pinned guest image. Verify its audit before assigning a runner credential.
- Install OpenSSH and age on authorized management/recovery machines. Pin SSH host keys from a trusted console. Use the environment's approved CA for private HTTPS and a publicly trusted certificate on GitHub webhook ingress.
- Use GitHub CLI or the authenticated repository UI to review the App installation and workflow environment settings. Keep deployment secrets in the matching GitHub environment and protected runtime secrets on their respective hosts.

## Set up identity, collector, and GitHub App

1. Provision the environment using the operator-approved host setup. Initialize independent database role and broker credentials for each environment, then apply the locked migration head before starting application services. For a new host, `sudo /opt/migrationguard/.venv/bin/python /opt/migrationguard/infra/deploy/bootstrap-environment.py --environment staging --output /etc/migrationguard/operator.private.json` creates its protected operator identity and scoped runner credential. It refuses to overwrite an existing identity. Use the corresponding production environment only during approved production installation.
2. Use the operator's authenticated environment to create a project, environment and declared deployments. Run the metadata-only [schema collector](../../tools/collector/README.md) using the target's read-only catalog role and the approved schema allowlist. Import the canonical manifest, compare its SHA-256 and select it as the baseline. Keep the collector DSN on the target-side operator machine. Configure runtime adapters with their own version, environment token and selected baseline. Use fresh telemetry and coverage evidence before analyzing or re-running a migration. See the [clean-clone guide](clean-clone.md) and [ShopSphere fixture](../../demo/shopsphere/README.md).
3. Register a private GitHub App with the permissions and event subscriptions in [GitHub App setup](github-demo.md). Install it on the specifically reviewed repository. Use independent environment identities and webhook secrets. Keep the production App uninstalled/inactive until reviewed integration. Configure the approved installation-to-organization mapping in protected runtime settings. Verify TLS and a signed delivery before binding the repository, base branch, SQL directory and selected baseline through the administrator-only binding endpoint.
4. Deploy/activate the dedicated [GitHub reconciler](github-demo.md#schedule-and-recover-pr-analysis) on a cleared environment together with dispatcher and worker. Set `APP_ORIGIN` to the origin users can open for authenticated report details. Verify a check attached to the latest PR head and the expected App. The public synthetic demo is the ruleset merge-enforcement example on GitHub Free; private demo checks demonstrate compatibility results within private-repository plan limits.
5. Enable rehearsal only after a successful [runner deployment audit](runner.md). Pre-pull the independently approved guest digest and configure the same digest on the eligible platform services and runner. Approve the supported synthetic fixture for the exact organization, project and environment using the migration role. The runner receives an environment-scoped lease credential, never the target database credential. The [runner ADR](../adr/runner.md) records the execution restrictions and recovery behavior.

## Credential custody and routine rotation

Follow [environment operations](environment-ops.md#credential-placement) and [audit and secret controls](audit-and-secrets.md) for the authoritative provisioning, file ownership and rotation instructions. The key inventory below is location/class information only.

| Credential class | Custody |
| --- | --- |
| Platform database admin/runtime/migrator and broker credentials | Matching environment's root-private `/etc/migrationguard/secrets/platform.env` and protected Redis config |
| Operator password | Matching environment's root-private `operator.private.json` |
| GitHub webhook secret and private App key | Matching environment secret store; key is a restricted read-only mount to the authorized consumer |
| Runner token | Its matching runner's protected `~/.config/migrationguard/runner.env` |
| Deployment SSH key | Matching GitHub environment secret and approved operator store |
| Backup age private identity | Independent recovery/operator machine's offline secret store and recovery copy |
| Backup signing key and public verification key | Host signing key in its private store; independently pinned public key on recovery host |

Keep credentials distinct. Rotate the affected identity using the appropriate runbook, restart/recreate the intended consumers, verify the normal authenticated workflow and revoke the superseded credential. Record the class, time and outcome without recording values. Use a separately reviewed PostgreSQL role-password procedure; editing initialization variables does not rotate existing database roles. Verify tenant token scope, session expiry and signed webhook rejection paths in the routine security evidence.

## Release and promotion procedure

1. On the candidate branch run the README's local validation and open the phase PR to protected main when authorized. Keep the individual task commits using a normal merge commit. Required check names are `backend`, `integration`, `frontend`, `images`, and `security`. Confirm checked-out, tested and reviewed SHA alignment before merging. See [main branch rules](main-branch.md).
2. Wait for the latest successful main-push CI run on the exact reviewed commit. Then create an unused version or RC tag on that commit and push the tag. The [immutable release workflow](immutable-release.md) builds once and attaches the digest manifest containing the exact backend/web images, source commit, CI run and one Alembic revision. Verify its asset integrity, provenance and image labels. A branch-only candidate or local QA image reference is excluded from release admission.
3. The successful release workflow triggers [staging delivery](staging-production-delivery.md). Confirm the reviewed private-network delivery executor, pinned host identities and protected gateway. Wait for the locked migration, image replacement, HTTPS and authenticated worker smoke, and signed staging receipt. Run the golden/controls demonstration on the resulting staging release, check latest PR identities and preserve sanitized evidence.
4. Promote the same manifest and unexpired signed successful staging receipt by manual deployment dispatch on main, followed by the required production environment approval. Verify production's separate receipt, migration head, exact digests, application and dependency health. If any gate fails, diagnose it before proceeding. The approved [rollback procedure](deploy.md) needs a reviewed signed predecessor and compatible database schema. For incompatible storage or recovery-point loss, use [backup/restore](backup.md) with maintenance and the approved recovery decision.
5. Record the version, commit, CI and delivery run URLs, digests, schema revision, environment receipts, verification outcomes and operator/approval timestamps in the release handoff. Preserve immutable evidence and use a new approved release when code changes.

## Day-one operations

Use the protected Compose wrapper on a platform host so all operations include the matching environment credentials and current digest overlay. For example, run the following in the cleared staging environment as its operator.

```sh
sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging ps
sudo systemctl list-timers migrationguard-monitor.timer migrationguard-operations.timer migrationguard-retention.timer migrationguard-backup.timer
sudo journalctl -u migrationguard-monitor.service --since '15 minutes ago'
```

Use the matching `production` environment only on its own host. Avoid printing fully rendered Compose config or environment values. Check environment marker, TLS verification and readiness before any state-changing action. Consult the scope of approval for maintenance involving data or production.

| Situation | Operator reference |
| --- | --- |
| Queue age or Redis unavailable, retries, expired work | [Queue diagnosis](queue.md) and [incident response](incidents.md). Use the auditable intake-pause control when backlog exceeds capacity. |
| Runner unavailable, wall-time limit, guest cleanup | [Runner](runner.md) and [incident response](incidents.md). Stop new leasing when necessary and reap only positively owned expired guests. |
| Stale GitHub check, signature rejection, publication lag | [GitHub failure matrix](github.md), [App guide](github-demo.md) and [incident response](incidents.md). Preserve durable outboxes and fence publication to the current head. |
| TLS, runtime secrets, host disk or service health | [Environment operations](environment-ops.md), [audit controls](audit-and-secrets.md) and [security checks](security-checks.md). |
| Backup age, restore or incompatible deployment | [Backup/restore](backup.md), [rollback](deploy.md) and [delivery](staging-production-delivery.md). Verify signed receipts and independent recovery copies. |
| Retention schedule, expired input/detail, export | [Incident and retention policy](incidents.md#retention). Preview and bound privileged retention work. Preserve summary and hash evidence as documented. |
| Submission and queue latency, throughput and recovery time | [Performance baseline](performance.md), [backup verification](task-083-verification.md) and [incident targets](incidents.md). Measure on the actual hardware/workload. |

The initial targets are staging submission p95 under 500 ms, oldest queued work under 120 seconds, restore within one hour and a valid backup no more than 24 hours old. Review the local operations inbox and runner journal regularly. The operations inbox has local owner alerts; external notification destinations require a later configured integration. Backups run twice daily after activation; retention runs daily. Verify the first successful timer execution and an independent off-host copy before relying on actual scheduled recovery. Default retention durations and exact-replay behavior are listed in [incident response](incidents.md#retention).

## Task 088 candidate evidence and operational items

This section retains the candidate-stage review. The final release acceptance and current operational follow-ups below supersede its release-gate and timer status.

At task 088 the clean clone verifies the candidate's local development workflow. The golden and four control PRs were verified against the existing local staging installation using a scoped temporary reconciler preview, and the real staged-rename SQL was exercised in a disposable PostgreSQL target. The stage report links and screenshots are in [demo evidence](../demo.md). Release, deployment, recovery, rollback and retention drills are recorded in [task 081](task-081-verification.md), [task 082](task-082-verification.md), [task 083](task-083-verification.md), [task 084](task-084-verification.md) and [task 085](task-085-verification.md). These are verification records for the documented scope. A hosted release tag, final main-push CI, signed live production promotion and production acceptance remain release-gate work; the current candidate is on the shared release-and-handoff branch.

- The prior offline platform audit recorded a staging tunnel/API numeric-UID isolation collision and corrupted staging system journal, as summarized in [rollback verification](task-084-verification.md#platform-boundary) and [backup verification](task-083-verification.md#rollout-boundary-and-audit-follow-up). Preserve original evidence, remediate and verify process/credential isolation and journal integrity through an approved host review. The earlier privileged writable-code defect was corrected, but the historical exposure window cannot be reconstructed from retained evidence. Record the resulting security disposition before production sign-off.
- Actual platform backup/operations/retention timer enablement, first completed platform backup, independent off-host copy, and first reviewed platform rollback execution require host-specific verification. The isolated recovery drills are recorded separately from ongoing operational readiness. See [backup rollout status](backup.md) and [task 085 verification](task-085-verification.md).
- Review current dependency/image scan output and expiry of exact package/version reachability exceptions before release. The gate and limitations are documented in [security checks](security-checks.md).
- Review the [supported operations and coverage restrictions](../../README.md#analysis-milestone-supported-operations-and-coverage-gaps), [rehearsal profile bounds](../adr/runner.md#execution-limits), [report contract](../report-contract.md), and measured workload capacity. Unknown coverage leads to REVIEW. The destructive rule remains BLOCK regardless of a passed synthetic rehearsal. An owner exception is handled through actual organization change control.

## Handoff evidence packet

Retain the exact candidate/release SHA and CI URLs, verified dependency/image scan summary and reviewed exceptions, migration head and digest manifest, staging/production smoke and signed receipts, backup age and recovery drill, golden and control PR head/check/report links, and contract reviewer requirements from the staged migration. Include [the sanitized clean-clone verification record](task-088-verification.md) and the [demo captures](../demo.md). Keep actual environment secrets, raw log or journal copies, SQL from tenants, credentials, tokens and private keys outside Git and shared evidence. An operator or reviewer with the recorded repository/environment access can locate the original private records using the documented identifiers.

## Task 089 release status

The official v0.1.0 release was deployed to staging and promoted to production after the recorded owner approval. See [the production deployment verification](task-089-verification.md) for the exact manifest, both signed receipts, fresh staging controls, security disposition, operational timers and verified recovery copies. Task 090 closes the release acceptance record. The [operational follow-up](operational-followup.md) records independent encrypted Drive storage, verified scheduled uploads, automatic staging reconciler startup and all remaining operator actions, including the separate offline key destination.

## Final release acceptance

Task 090 closes the v0.1.0 build checklist for the verified private deployment. Read the [release acceptance checklist](release-acceptance.md) for the final evidence, current backup and operations status, and explicit owner follow-ups.
