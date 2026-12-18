# MigrationGuard v0.1.0 release acceptance

Acceptance reviewed on 18 December 2026. The official production release is deployed and verified on the intended private VMware environments. The previous 89 build tasks have retained verification proof, and this acceptance closes task 090. The [machine-readable acceptance record](../demo-evidence/task-090.json) contains the individual predecessor proof rows, reachable phase commits and fresh verification results.

## Release checklist

| Check | Verified evidence |
| --- | --- |
| All predecessor tasks | 89 of 89 marked Done/Verified with nonempty proof and reachable phase commits. 12 phase and delivery-fix PRs verified merged. The final main history preserves task 079–089 commits. |
| Immutable source and images | [v0.1.0 release](https://github.com/Pranesh-I/migrationguard/releases/tag/v0.1.0), source `35007888b37fb10ce3526671b54ab02cf7913a26`, manifest SHA-256 `2a8101fd24adeb38657876424fa93e9328216f381de4ac741ff4d27051a16eb0`. The GitHub asset and both signed receipt archives were rechecked. |
| CI and security | All five required checks passed on [release main CI](https://github.com/Pranesh-I/migrationguard/actions/runs/50094472320) and [corrected workflow main CI](https://github.com/Pranesh-I/migrationguard/actions/runs/50102251444). Ten historical and final CI/deployment links returned their recorded conclusions, including the intentional failure and cancellation probes. Zero blocking vulnerability or secret findings in the release scan. |
| Staging and reviewed production | [Staging delivery](https://github.com/Pranesh-I/migrationguard/actions/runs/50096840838) and [production delivery](https://github.com/Pranesh-I/migrationguard/actions/runs/50103130566) completed. The protected production approval by Pranesh-I and the identical manifest were independently verified. |
| Runtime and health | Both live platforms retain backend digest `sha256:7b4a71c09cc52daef0b17061a2d3130dfab6ad8233536557d7b1012cf28be6e8`, web digest `sha256:4df82dff9a592e87c5df1c31e25d449cba50bb0e1194b332b54ad1df2cef717f`, and Alembic `0017_retention_markers`. Signed host receipts, TLS frontend and DB/Redis readiness, anonymous HTTP 401, authenticated operator read and Celery ping passed again. |
| Tenant and environment boundaries | Exact integration jobs [release](https://github.com/Pranesh-I/migrationguard/actions/runs/50094472320/job/154449215007) and [corrected main](https://github.com/Pranesh-I/migrationguard/actions/runs/50102251444/job/154476668706) include the tenant and dashboard security suites. All five existing authenticated staging report IDs returned HTTP 200 with the recorded verdict; production rejected all five IDs with 404. Both deploy identities were denied arbitrary sudo, root Docker, private platform config, write access to privileged source and malformed delivery requests. |
| Rehearsal runners | Both dedicated paired controllers are active with rootless engines and private scoped configuration. Platform database, Redis, Docker, API and web-internal ports and opposite-environment HTTPS were blocked. Runner account access to platform secret config and root Docker socket was denied. The task 079 audited guest isolation, quotas and cleanup proof remains available. |
| Recovery and operational health | Both task 083 isolated restoration drills passed, including tenant/snapshot/report recovery, cross-tenant rejection, tamper rejection and pending-job recovery after Redis loss. All four task 089 encrypted copies and two newly scheduled backups were verified off-host and authenticated with separate recovery identities. Both monitor, backup, retention and operations timers are active, current backup age is under 24 hours, and both operations inboxes reported healthy with no alerts. |
| Reproduction and operator handoff | All 13 selected guides and 135 relative document links resolved. See [clean clone](clean-clone.md), [operator handoff](operator-handoff.md), [environment operations](environment-ops.md), [deployment](deploy.md), [restore](backup.md), [runner controls](runner.md), [incident response](incidents.md) and the [task 089 evidence](task-089-verification.md). |

## Demo report acceptance

Each PR remains open with a completed check from the approved App attached to the exact current head. Its authenticated report link was tested on staging.

| PR | Verified conclusion | Report |
| --- | --- | --- |
| [Golden drop #4](https://github.com/Pranesh-I/migrationguard-demo/pull/4) | BLOCK, rehearsal PASSED | [Report](https://staging.migrationguard.test/reports/f80a23fa-8ee1-42a0-929b-a992f1edb60a) |
| [Additive #5](https://github.com/Pranesh-I/migrationguard-demo/pull/5) | PASS, rehearsal PASSED | [Report](https://staging.migrationguard.test/reports/317e67db-7b15-4001-a18d-857e72de8ab1) |
| [Rename #6](https://github.com/Pranesh-I/migrationguard-demo/pull/6) | BLOCK, rehearsal PASSED | [Report](https://staging.migrationguard.test/reports/f0cebbd3-dfa4-4dfe-a903-ffe3209266d7) |
| [Invalid #7](https://github.com/Pranesh-I/migrationguard-demo/pull/7) | BLOCK, rehearsal FAILED | [Report](https://staging.migrationguard.test/reports/f48d0092-114a-4551-938b-0c3fca372926) |
| [Missing telemetry #8](https://github.com/Pranesh-I/migrationguard-demo/pull/8) | REVIEW, coverage UNKNOWN | [Report](https://staging.migrationguard.test/reports/5dad83c7-4164-4deb-a2ef-50d164a12263) |

The destructive rule remains BLOCK even when synthetic rehearsal passes. The measured expand/backfill/switch evidence and the human contract-review requirements are in [the staged migration demo](../demo.md).

## Environmental limitations and operating ownership

Pranesh-I owns these remaining operational follow-ups. They are documented as environmental limitations to this release acceptance.

- The private VMware environments run on one Windows workstation. Verified encrypted backups are copied outside the platform VM disks to private operator storage. Arrange a physically independent/offline copy of encrypted archives and recovery identities, and schedule regular verified off-host pulls. No external recovery destination has been authorized or provisioned.
- The staging public ingress is a quick tunnel with a changing verified hostname. The operator-started staging reconciler uses the approved current backend digest and requires restart after a host reboot. Confirm the named container is absent before invoking `sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging run -d --rm --no-deps --name mg089-staging-reconciler --entrypoint python api -m app.integrations.github.reconciler`. Monitor the local operations inbox for publication lag.
- Restores and rollback were exercised on disposable synthetic environments. Actual platform backups were authenticated and copied, and no live database overwrite or rollback was performed. The recovery measurements represent the documented fixture and workload.
- Historical writable privileged-source and shared-UID exposure was accepted by the owner after remediation and preservation. Current controls passed; reviewed backend OS package findings remain tracked with expiry 2027-01-15. Review the [security exceptions](../security-reviewed-findings.json) before expiry.
- Operational alerts currently have a local owner inbox and no configured external alert destination. Performance and recovery figures reflect the verified local hardware and test workloads.

The release is accepted for this documented deployment scope. The official tag, deployment manifest and image digests remain immutable. The same original Excel tracker records completion of all 90 build steps; the release notes link this checklist and the verification packet.
