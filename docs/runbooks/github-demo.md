# GitHub App development setup

Use the private [MigrationGuard demo repository](https://github.com/Pranesh-I/migrationguard-demo) and its [test pull request](https://github.com/Pranesh-I/migrationguard-demo/pull/1). The base branch contains a synthetic PostgreSQL schema, and the PR adds a nullable column under `migrations/`.

Register a private GitHub App on the personal account and subscribe to pull request events. Grant repository **Contents** read, **Pull requests** read, and **Checks** write. GitHub also grants Metadata read. Choose **Only select repositories** during installation and select `migrationguard-demo`.

## Start the webhook relay

Start the loopback listener and a temporary development tunnel in separate terminals. The commands assume `cloudflared` is installed and available on your PATH. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

```sh
python scripts/github-dev-relay.py
cloudflared tunnel --no-autoupdate --protocol quic --edge-ip-version 4 --url http://127.0.0.1:18061
```

Use the tunnel’s HTTPS URL with `/api/v1/webhooks/github` appended as the App’s webhook URL. Keep GitHub’s SSL verification enabled. A restarted Quick Tunnel gets a new address, so update the webhook URL in the App settings after a restart. The listener binds to loopback and serves only the webhook path. Until task 063 implements signed intake, an exact POST returns `503` and unrelated paths return `404`.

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
