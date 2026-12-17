# Task 084 verification

Verified on 17 December 2026 on the shared `phase/release-and-handoff` branch.
Task 084 adds an operator-only application rollback, an explicit schema/data
compatibility gate, signed rollback events and the [deployment runbook](deploy.md).

| Check | Result |
| --- | --- |
| Deployment, release and security-script regression suite | 108 passed; 2 existing platform-administrator checks skipped |
| Actual candidate deployment and trusted HTTPS readiness | Candidate running at its pinned digest; `/readyz` returned 503 as injected |
| Same-revision rollback | Previous exact image pair restored; revision `0016_github_check_outbox` unchanged |
| Stopped dispatcher | Restarted by the rollback; API, worker, dispatcher and web running at target refs |
| Additive-compatible rollback | Previous application restored; forward revision `0017_rollback_probe` and nullable column retained |
| Incompatible review | Refused before service replacement; container IDs and pointer unchanged |
| Frontend, PostgreSQL/Redis readiness and Celery response | Passed after both successful rollbacks |
| HTTPS account/session and retained project | Original account/session and project remained readable |
| Authenticated project creation after both rollbacks | Passed; all three projects listed |
| Retained user count | Unchanged |
| Signed rollback evidence and preserved compatibility plans | Two restored outcomes and one maintenance-required outcome verified |
| Altered signature, signed identity fields and cross-environment target | Rejected in regression tests |
| Unreviewed compatibility, mismatched revision and invalid additive decision | No service replacement or pointer advance |
| Unknown running image, failed recovery smoke and revision change | Failed outcome retained; no success/pointer advance |
| Installed manifest validation | Local verification-only manifests rejected |
| Python lint and Git whitespace checks | Passed |

The 108-test suite includes 24 rollback policy/evidence cases. The two skipped
tests require the actual platform administrator; those audited hosts remained
off. Normal delivery migration-before-replacement and release provenance tests
remain part of the passing regression suite.

## Measured isolated rehearsal

The final live drill completed at `2026-12-17T05:51:42.528788+00:00` on the
dedicated rootless staging rehearsal VM (`192.168.112.12`). The real stack
included PostgreSQL 16, Redis, MigrationGuard API, Celery worker, dispatcher and
Nginx frontend. Application source came from the already cached task 081 images;
two derived web fixtures supplied local verified TLS and the injected 503.

| Decision | Completion UTC | Rollback duration | Revision after rollback |
| --- | --- | --- | --- |
| Same revision | 05:51:15.275878 | 17.214 s | `0016_github_check_outbox` |
| Additive compatible | 05:51:38.250945 | 16.770 s | `0017_rollback_probe` |

Durations cover the rollback decision, cached image inspection, service recovery
and smoke. They exclude provisioning, initial deployment, human review and
incident response. They are small synthetic fixture measurements, not production
recovery guarantees. The previous web fixture digest was
`sha256:10185f41e165025acefd1ce16ebdaa250171a7a3cc93731138508d4a381fe9ae`;
the failed candidate used
`sha256:462f2871e041bf4774c6919af51835fb635b6f17929959aeca8daafaacd35497`.
Both used backend
`sha256:469116b5c4953c53f27fd074bb51d7463569383ef804e9cac32042d579fe0284`.
The installed CLI accepts only normal role-specific GHCR release manifests;
these explicitly labelled QA manifests are not production release artifacts.

The additive probe used controlled fixture SQL to add an unused nullable column
and set a synthetic forward revision. It is not a new application Alembic migration.
The incompatible case exercises the reviewed refusal path without applying
destructive DDL. No rollback invoked Alembic, restored a database, recreated its
volume or replaced Redis. The previous pointer remained unchanged during the
failed candidate smoke; successful rollback wrote the previous image selection.

Each attempt preserved its canonical plan and Ed25519-signed event files outside
Git. The fixture public key and prior successful receipt were retained so event
signatures can be independently checked after the test process exits. No fixture
or environment signing private key was committed. The random isolated Compose
project and its temporary credential-free loopback registry were removed; no
shared Docker prune or host certificate-store modification was used.

## Platform boundary

Actual staging `.10` and production `.11` were not booted or redeployed. Their
preserved VMDK sizes and modification times remained unchanged:

| Platform | Disk bytes | Last write UTC |
| --- | --- | --- |
| Staging | 5,520,621,568 | 2026-12-16 21:55:05 |
| Production | 5,142,413,312 | 2026-12-16 21:55:04 |

The earlier audit's shared-UID isolation concern, staging journal corruption and
historical exposure limits remain open. This task verifies the rollback code and
isolated staging rehearsal; it does not claim a live staging/production rollback
or installation of the new operator utility on those hosts. Record host clearance,
reviewed installation and a first platform-specific execution separately.

The existing Excel tracker records this verification scope. No PR, merge,
squash, rebase, force-push, release tag or actual platform deployment was requested
or performed. Task 084 continues the shared phase branch with an individual commit.
