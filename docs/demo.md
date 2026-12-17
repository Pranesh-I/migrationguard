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
