# GitHub App development setup

Use the private [MigrationGuard demo repository](https://github.com/Pranesh-I/migrationguard-demo) and its [test pull request](https://github.com/Pranesh-I/migrationguard-demo/pull/1). The base branch contains a synthetic PostgreSQL schema, and the PR adds a nullable column under `migrations/`.

Register a private GitHub App on the personal account and subscribe to pull request events. Grant repository **Contents** read, **Pull requests** read, and **Checks** write. GitHub also grants Metadata read. Choose **Only select repositories** during installation and select `migrationguard-demo`.

## Start the webhook relay

Configure the API with the App's `GITHUB_WEBHOOK_SECRET` and `GITHUB_APP_ID`. Start the loopback listener and a temporary development tunnel in separate terminals. This example connects to the local Compose web proxy on port 8080. Adjust the upstream port for your deployment. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

```sh
python scripts/github-dev-relay.py --upstream-port 8080
cloudflared tunnel --no-autoupdate --protocol quic --edge-ip-version 4 --url http://127.0.0.1:18061
```

Use the tunnel’s HTTPS URL with `/api/v1/webhooks/github` appended as the App’s webhook URL. Keep GitHub’s SSL verification enabled. A restarted Quick Tunnel gets a new address, so update the webhook URL in the App settings after a restart. The listener binds to loopback and forwards only POST requests to the exact webhook path. Unrelated paths return `404`.

## Verify a signed delivery

Redeliver a demo pull request event in the App’s **Recent Deliveries** settings. An eligible event returns `202` with its delivery UUID. A redelivery returns `202` with `duplicate`. A signed ping or an unsupported event returns `204`. The API verifies the HMAC over the original bytes before decoding JSON and caps the request at 1 MiB. It logs the delivery UUID and disposition.

The `github_deliveries` table stores the normalized GitHub references and body fingerprint. The matching `github_delivery_outbox` row is written in the same transaction and holds the event for later processing.

Task 063 verification used the personal demo App and a disposable PostgreSQL database. GitHub delivery `e83ef25c-f54b-11f1-8711-74888f641e0f` returned `202` for the reopened demo PR. GitHub's redelivery returned `duplicate`, and PostgreSQL held one delivery row and one outbox row.

## Record identifiers and store credentials

Record the App ID, installation ID, and repository ID in the development setup record. Store the webhook secret and App private key in restricted local storage or the deployment secret store. Supply them to the relevant process via `GITHUB_WEBHOOK_SECRET` and `GITHUB_PRIVATE_KEY_FILE`. See the [credentials runbook](audit-and-secrets.md).

## Bind the demo repository to an environment

Configure the API process with `GITHUB_APP_ID` and `GITHUB_PRIVATE_KEY_FILE`. Set
`GITHUB_INSTALLATION_ORGANIZATIONS` to a JSON object mapping each approved GitHub
installation ID to its MigrationGuard organization UUID. This operator setting
prevents an administrator in a different organization from claiming the installation.

Sign in as an organization admin and select the approved snapshot as the
environment baseline. Send a browser-authorized `PUT` to
`/api/v1/environments/{environment_id}/github-binding` with the installation ID,
repository ID, base branch, relative SQL directory, and baseline snapshot UUID.
The corresponding `GET` returns the saved mapping. The API verifies the
repository and branch using a short-lived token scoped to that repository and
attempts to revoke the token once verification finishes. GitHub credentials
stay in server secret storage.

## Resolve pull request SQL

The resolver checks the repository, target branch, selected snapshot, and expected head and base SHAs against the binding and GitHub. It paginates changed paths and checks the in-scope result against Git trees for the immutable head and merge base. It reads each eligible file by its head blob SHA, verifies its bytes, and returns the original UTF-8 text, its SHA-256, and the bundle SHA-256. The resolver uses GitHub API reads and treats SQL as data.

Files under the configured SQL directory use a numeric filename prefix followed by a hyphen or underscore, such as `002-add-column.sql`. The resolver orders them numerically and sends duplicate version prefixes for review. Files outside the exact directory and non-SQL files count as skipped. A complete diff with no in-scope SQL returns `no_sql`.

Forks, stale revisions, missing inputs, in-scope SQL removals or renames, unsupported Git objects, incomplete diffs, and oversized inputs return `review` with a reason and an empty bundle. A transient GitHub API failure remains retryable.

## Schedule and recover PR analysis

Apply the platform migrations, configure the App ID and installation-to-organization
mapping, and set `GITHUB_PRIVATE_KEY_SOURCE` to a restricted PEM file readable by
the service. Enable the App's **Check run** webhook subscription for rerequests.
Start the analysis dispatcher and worker along with the GitHub reconciler.

```sh
docker compose -f compose.yaml -f compose.github.yaml --profile jobs --profile github up -d worker dispatcher github-reconciler
```

The reconciler consumes signed inbox work and periodically paginates open PRs on
mapped branches to recover missed deliveries. It reuses the existing analysis
pipeline with the binding's approved baseline and records which admin authorized
the binding. Reapprove a binding if its approving administrator loses access.

A changed head, base, baseline, or analyzer revision gets a new generation.
Older generations remain in history with a superseded timestamp. A rerequest
requires the current App check and GitHub write access to the demo repository.

## Publish and recover GitHub checks

Apply the platform migrations and set `APP_ORIGIN` to the platform URL users
can reach. The GitHub App needs **Checks: Read and write** on the mapped
repository. The reconciler publishes **MigrationGuard / compatibility** on
the verified PR head SHA when the analysis finishes.

| MigrationGuard result | GitHub conclusion |
| --- | --- |
| PASS or verified no SQL changes | Success |
| REVIEW or unverified SQL inputs | Action required |
| BLOCK or analysis failure | Failure |

The check uses a fixed summary. When a report exists, **Details** opens the
tenant-scoped report endpoint, which requires a MigrationGuard session.
Review reasons, SQL, and worker errors stay in MigrationGuard.

Each PR generation records publication work in `github_check_outbox`. After a
GitHub API error, the reconciler retries the outbox entry. Before creating the
check, it looks up the App's existing check for the head SHA and generation ID,
including when GitHub accepted an earlier create request but the response was
lost. If the PR revision or approved mapping changed, the reconciler retires the
old entry and leaves the new generation to publish its own result.

## Require the compatibility check on demo main

Use the separate [public synthetic demo](https://github.com/Pranesh-I/migrationguard-public-demo)
for merge-gate verification on GitHub Free. The original demo stays private and
continues to serve the private App setup examples above. GitHub returned HTTP 403
when creating an active ruleset on the original private demo.
[GitHub branch protection availability](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)

In the App installation, add the public demo under **Only select repositories**.
Keep the demo binding scoped to the public repository ID, its synthetic baseline,
and its `migrations` directory. After the App publishes its first successful
check, open **Settings → Rules → Rulesets** in the public demo. Create an active
branch ruleset targeting `main` with an empty bypass list. Require up-to-date
status checks and select **MigrationGuard / compatibility** from the installed
App as the expected source.

In each control PR's **Checks** tab, confirm the App check is attached to the
latest commit. GitHub should report **Blocked** for the failed high-risk PR
and **Clean** for the successful docs-only PR. The public demo README contains
the reviewer instructions. [High-risk control](https://github.com/Pranesh-I/migrationguard-public-demo/pull/1) · [Safe control](https://github.com/Pranesh-I/migrationguard-public-demo/pull/2)

The public demo ruleset `29348716` is active on `main` and requires the check
from the demo App. At `8b5a82c`, the high-risk PR failed and GitHub blocked its
merge. At `ee17738`, the docs-only PR passed and GitHub reported a clean merge
state. Both PRs remain open. The public checks used fixed summaries, and report
access was verified in a disposable local platform. [High-risk check](https://github.com/Pranesh-I/migrationguard-public-demo/runs/150524553928) · [Safe check](https://github.com/Pranesh-I/migrationguard-public-demo/runs/150524601744)

Reproduce the webhook, retry, and stale-result cases with the [GitHub failure matrix](github.md).
