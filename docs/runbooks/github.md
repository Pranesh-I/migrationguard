# GitHub failure matrix

Run from the MigrationGuard repository root with the local Compose development
environment configured. The tests use a disposable PostgreSQL database, Redis,
synthetic PR revisions, and controlled GitHub responses.

```sh
docker compose run --rm --build tests python -m pytest -p no:cacheprovider -v \
  tests/contract/test_github_webhooks.py \
  tests/integration/test_github_reconciliation.py \
  tests/unit/test_github_no_sql_check.py
```

Use the test name as a `-k` filter to repeat an individual case. In the table,
`b × 40` means a SHA consisting of 40 copies of `b`. Check IDs belong to each
test fixture. Tests advance stored retry eligibility to verify recovery
without waiting for the normal retry interval.

| Scenario | Reproduce with | Recorded head and check | Recovery or expected outcome |
| --- | --- | --- | --- |
| Missing or mismatched signature | `test_signature_checked_before_parsing_and_duplicate_headers_rejected` | No head accepted or check published | HTTP 401. Authentication runs before payload parsing. |
| Concurrent delivery and replay | `test_concurrent_and_replayed_deliveries_queue_once` | `b × 40`, no check in the intake test | One 202 acceptance and one duplicate. A replay with a different delivery ID still leaves one inbox row and one outbox row. |
| Concurrent commits | `test_concurrent_commits_retry_and_only_publish_current_head` | `f × 40`, check `2001`, success | The interrupted `e × 40` resolution and the competing delivery both defer. The worker drains them on retry and publishes only the current head. |
| GitHub read failure | `test_github_read_failure_retries_delivery_without_duplicate_run` | `f × 40`, check `2001`, success | HTTP 503 defers the delivery. The retry schedules one generation. Another delivery for that revision reuses it. |
| GitHub check publishing failure | `test_check_outbox_recovers_5xx_and_fences_stale_base` | `a × 40`, check `500`, action required | The initial HTTP 503 defers publishing. A changed base SHA retires the old retry. When GitHub accepts the new check but responds with HTTP 503, the next attempt recovers ID `500` by external ID. |
| Selected baseline change | `test_baseline_change_fences_old_check_until_binding_is_reapproved` | `f × 40`, check `2001`, success | The old pending check is retired. Reapproving the binding for the new snapshot schedules a new generation on the same head. |
| Same-head rerun | `test_no_sql_check_and_authorized_current_rerequest` | `f × 40`, check `2001` then `2002`, success | An authorized request creates one new generation. A request targeting the superseded check creates no additional generation. |
| Closed PR | `test_closed_pr_retires_unpublished_check` | `f × 40`, no check published | Both the close webhook and the reconciliation scan retire the pending publication. A later synchronize delivery cannot reactivate the closed PR. |

## Confirm the public demo controls

The live controls below use the active public demo ruleset `29348716`, which
requires **MigrationGuard / compatibility** from the installed App.

| Control | Verified head | GitHub check ID | Check and merge state |
| --- | --- | --- | --- |
| [High-risk PR #1](https://github.com/Pranesh-I/migrationguard-public-demo/pull/1) | `8b5a82c701a2e7801e5ddcc2a8867cbbf7910e7d` | [150524553928](https://github.com/Pranesh-I/migrationguard-public-demo/runs/150524553928) | Failure · Blocked |
| [Docs-only PR #2](https://github.com/Pranesh-I/migrationguard-public-demo/pull/2) | `ee17738590d56b3c26d8f7d4be12386eb5ec86b6` | [150524601744](https://github.com/Pranesh-I/migrationguard-public-demo/runs/150524601744) | Success · Clean |

To verify a later revision, read the current PR head and list that commit's
checks. The commands below are read-only.

```powershell
$repo = 'Pranesh-I/migrationguard-public-demo'
$pr = 1
$sha = gh pr view $pr -R $repo --json headRefOid --jq .headRefOid
gh pr view $pr -R $repo --json state,headRefOid,mergeStateStatus
gh api "repos/$repo/commits/$sha/check-runs" --jq '.check_runs[] | select(.name == "MigrationGuard / compatibility") | {id, head_sha, conclusion, app: .app.slug}'
gh api "repos/$repo/rules/branches/main" --jq '.[] | select(.type == "required_status_checks") | {ruleset_id, checks: .parameters.required_status_checks}'
```
