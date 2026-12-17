# ShopSphere golden PR demonstration

## Task 086 live staging result — 17 December 2026

The [golden DROP email PR #4](https://github.com/Pranesh-I/migrationguard-demo/pull/4) is open on the private synthetic demo repository. The current head is `7fd26c8e540ca8bfdbefd3cbe6f796fdf990d8b2`. The approved ShopSphere staging baseline was collected from PostgreSQL 16 using a metadata-only role. Its SHA-256 is `ac0cf4848eb8688c3de08b9f6a2c5a7ab0c67c2ae3f485d285e4a69874ad558b`.

| Acceptance check | Observed result |
| --- | --- |
| Signed GitHub PR event | `7c54f044-f9ee-11f1-8bc1-1f7942c54349` accepted and processed on staging |
| Dependency coverage | OBSERVED — User, Order and Payment each executed their real read-only query |
| Analysis result | HIGH / BLOCK |
| Affected service versions | `user-v1` and `order-v1` |
| Payment version | `payment-v1` absent from the affected list |
| Actual isolated rehearsal | PASSED in 5.805 seconds; guest removed |
| Current GitHub check | Completed / failure — Compatibility verdict: BLOCK |
| Staging UI | Browser confirmed the report and affected versions over trusted HTTPS |
| Regression suite | 386 passed, 2 platform-administrator-only skips |

- [Staging report](https://staging.migrationguard.test/reports/bcfb5c39-f065-41b1-a027-3481c4f879be) (requires a staging session).
- [GitHub check](https://github.com/Pranesh-I/migrationguard-demo/runs/154138650361) (private demo repository access required).
- [Sanitized evidence record](demo-evidence/task-086.json) and [staging report capture](demo-evidence/task-086-staging-report.png).

![Golden staging report](demo-evidence/task-086-staging-report.png)

The isolated guest successfully applied the destructive SQL to the synthetic fixture. The observed readers still make the compatibility result BLOCK. The original ShopSphere target retains its email column; the demonstration PR remains unmerged. The private demo repository reports an unstable merge state for its failed check. The separately verified public demo ruleset remains the merge-enforcement control described in [GitHub operation](runbooks/github-demo.md).

### Verification scope

The audited local staging installation used its existing verification-only immutable image from source `1a718c1d35b61dc4f5eeb78efd13f35ab9bdfeec` and schema revision `0016_github_check_outbox`. The operator executed a temporary, scoped reconciler with read-only previews of the two task 086 GitHub modules against that image. Base module hashes were checked before mounting. The signed golden delivery was selected by exact repository, head, base and PR number; other demo PRs and the production deployment were outside the demonstration scope. The actual staging API, dispatcher, worker and dedicated rootless rehearsal controller processed the job. The one-off reconciler was removed after publication. The current source was separately tested against its migrated schema using disposable test services.

## Reproduce on a cleared staging release

1. Start the approved synthetic PostgreSQL target using the ShopSphere baseline and metadata-only collector role from [the fixture guide](../demo/shopsphere/README.md). Collect the public schema, then import the manifest and select it as the baseline of the ShopSphere staging environment using the documented bootstrap script. Confirm the imported snapshot hash matches the collector manifest.
2. Register active `user-v1`, `order-v1` and `payment-v1` deployments and their environment-scoped telemetry tokens. Execute the three real read-only workload queries through the adapter, using the trusted staging CA for HTTPS. Check current observed coverage for all three versions and verify the User and Order dependencies reference `public.users.email`.
3. The platform owner approves the `shopsphere-v1` recipe for this exact organization, project and environment using the existing `approved_fixture_recipes` migration-role operation. The selected recipe must be a supported synthetic bootstrap, with the approved guest image and fixture/profile validation still enforced. Configure the dedicated staging runner for that environment using a private environment-scoped credential.
4. Bind the private demo repository's `main` branch and `migrations` directory to the selected baseline through the administrator-only binding API. The App installation must map to the same staging organization. Follow [GitHub demo configuration](runbooks/github-demo.md) for App credentials and signed webhook delivery.
5. Create a new demo branch from the current demo base and open a PR containing the synthetic `ALTER TABLE public.users DROP COLUMN email;` migration. Process the signed delivery or let the normal reconciler recover it. The dispatcher and worker should create a terminal job and a real runner result.
6. Open the latest PR check and its authenticated Details link. Record the current head, report and check identities, observed coverage, affected versions, verdict, rehearsal status and guest cleanup. Confirm the check failed and leave the destructive PR open.

An approved recipe is selected only from the binding's exact tenant scope. A sole supported owner-approved recipe is frozen into the GitHub analysis inputs. A changed recipe identity changes the PR generation key so the publication path fences stale results. Environments without a supported approval retain their existing static analysis behavior.

## Task 087 — live control PRs and staged rename

Verified on 17 December 2026 against the same ShopSphere staging environment, baseline and dedicated rootless runner as task 086. The three existing service versions were refreshed using their real read-only workloads before the full-coverage controls.

| Control PR and current head | Report | Coverage / rehearsal | Current GitHub check |
| --- | --- | --- | --- |
| [#5 Add nullable nickname](https://github.com/Pranesh-I/migrationguard-demo/pull/5) `ff02997` | [LOW / PASS](https://staging.migrationguard.test/reports/90ef9915-c373-415d-abed-7b238b62e6c5) | OBSERVED / PASSED | [Success](https://github.com/Pranesh-I/migrationguard-demo/runs/154144384819) |
| [#6 Direct email rename](https://github.com/Pranesh-I/migrationguard-demo/pull/6) `ffd7a77` | [HIGH / BLOCK](https://staging.migrationguard.test/reports/b7074ecf-633b-4ba2-9f59-fac538a6032f) | OBSERVED / PASSED | [Failure](https://github.com/Pranesh-I/migrationguard-demo/runs/154144941144) |
| [#7 Restricted user ID drop](https://github.com/Pranesh-I/migrationguard-demo/pull/7) `52755c8` | [HIGH / BLOCK](https://staging.migrationguard.test/reports/08b52423-a74e-436f-8ed2-df3da1d34039) | OBSERVED / FAILED | [Failure](https://github.com/Pranesh-I/migrationguard-demo/runs/154145212605) |
| [#8 Add nullable nickname with missing coverage](https://github.com/Pranesh-I/migrationguard-demo/pull/8) `3c94d72` | [LOW / REVIEW](https://staging.migrationguard.test/reports/291e94d1-5a8a-47d2-a54b-651edfc5f8e9) | UNKNOWN / PASSED | [Action required](https://github.com/Pranesh-I/migrationguard-demo/runs/154145755295) |

Every PR received an actual signed opened event, a terminal staging worker report and an independently verified GitHub App check on its latest head. All four PRs remain open. Each report was inspected in the authenticated staging browser over trusted HTTPS. Report captures are available for [additive](demo-evidence/task-087-additive-report.png), [direct rename](demo-evidence/task-087-rename-report.png), [invalid rehearsal](demo-evidence/task-087-invalid-report.png) and [missing coverage](demo-evidence/task-087-missing-report.png).

- The additive migration had no affected versions and passed its real isolated rehearsal in 6.017 seconds.
- Direct rename affected User and Order. Payment remained absent. The successful 6.656-second rehearsal did not override the destructive rule.
- The restricted ID drop ran in the approved guest and failed with SQLSTATE `2BP01` (`sql_error`) in 6.541 seconds because dependent objects prevent the operation. The report includes `rehearsal_failed` and all three observed readers.
- A temporary active `payment-coverage-control-v1` deployment without a heartbeat produced `missing_heartbeat`. The same additive operation passed rehearsal in 6.212 seconds but required REVIEW. The temporary deployment was retired after the report froze its inputs. Coverage returned to OBSERVED for the original User, Order and Payment versions.

The scoped temporary reconciler used the same read-only task 086 GitHub preview on the existing staging image, with the actual API, dispatcher, worker and runner. No control migration was applied to the ShopSphere staging target. After the PR demonstrations its `public.users` columns remained `id`, `email`, `display_name` and `created_at`.

### Staged expand and contract rehearsal

The real PostgreSQL staged-rename fixture runs in a disposable database on the dedicated staging runner. It executes every migration, takes the catalog before each stage and evaluates its recorded active and retired version evidence through the analyzer. The orchestration exercises the expand, backfill, dual-write, writer/backfill overlap, reader switch and final contract. The actual staging target used for the golden PRs stays intact.

| Stage | Verified result | Analyzer decision with successful execution |
| --- | --- | --- |
| Expand | Existing 3 seeded rows unchanged. 1,203 existing and bulk users initially needed backfill. | PASS |
| Dual write and backfill | Both writer versions synchronized. A separate writer held a row lock while the first bounded backfill still processed 500 rows. Batches updated 500, 500, 202 rows; catch-up updated 0. Divergent write rejected. | REVIEW |
| Reader switch | 1,205 user rows matched between v1 and v2, all 3 applicable Order users matched, and 3 Payment identifier checks passed. A rollback-window v1 writer still synchronized. | REVIEW |
| Contract | Premature analysis affected User and Order. After modeled retirement, both were historical only and the affected list was empty. v2 and Payment continued to work after disposable execution, while v1 reads and writes and duplicate replacement values were rejected. | BLOCK |

The measured reconciliation counts were identical after backfill and after reader switch:

| Total users | Missing | Unsynchronized | Duplicate replacement addresses |
| ---: | ---: | ---: | ---: |
| 1,205 | 0 | 0 | 0 |

The v1 deployment retirement and proposed v2 inventory were modeled in the controlled fixture when evaluating contract safety. A real deployment owner must complete the actual rollout and rollback interval before approving removal. The trigger and constraint operations remain REVIEW because they exceed the first rehearsal profile's modeled execution grammar. Full staged SQL was exercised directly against the disposable target.

### Contract reviewer requirements

Before allowing removal of the original `email` column, the reviewer must confirm:

- Deployment inventory has no active v1 reader or writer and records User and Order v1 only as historical evidence.
- Fresh version-specific telemetry shows current heartbeats and OBSERVED coverage of `email_address` reads by v2. Payment still reads identifiers.
- Every backfill batch completed with zero missing, unsynchronized and duplicate values, including after concurrent writers and catch-up.
- The agreed rollback window after final v1 retirement elapsed and no v1 redeploy is planned.
- Rare batch, reporting, administrative and declared-dependency paths were reviewed for old-column use. Record any otherwise unobserved consumers.
- An organization owner records the removal exception through the actual change-control process. The HIGH destructive finding remains BLOCK for automated merge even after all coverage review conditions are met.

The task 087 regression suite completed **397 passed, 2 administrator-only skipped**. The [sanitized evidence record](demo-evidence/task-087.json) includes all current head/check/report identities, coverage restoration, actual browser verification and the measured staged-rename invariants. Every isolated guest and test service was cleaned up. Staging readiness remained healthy.

## Task 088 fresh-clone captures

The [clean-clone verification](runbooks/task-088-verification.md) reproduced the authenticated local dashboard with a metadata-only collected baseline and real service query telemetry. The local [dependency explorer](demo-evidence/task-088-clean-dependencies.png) shows all three versions covered and only User/Order email readers. The [local analysis report](demo-evidence/task-088-clean-report.png) shows HIGH/BLOCK/OBSERVED with SKIPPED rehearsal under the default local configuration. The separate staging reports above show actual runner outcomes. The local verification stack was removed after capture.
