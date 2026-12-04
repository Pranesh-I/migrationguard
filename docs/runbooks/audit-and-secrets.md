# Audit and secret controls

## Audit evidence

`audit_events` records the action, actor, organization when applicable, target, and UTC timestamp. The `request_id` column matches the API's `X-Request-ID` header. Older rows and events written outside HTTP requests can have a null request ID.

Registration records the new organization and account. Sign-in and sign-out are account-level events because an account can belong to several organizations. Invalid credentials record an anonymous failure with a request ID. Membership, invitation, inventory, and deployment changes commit with their audit events. Baseline selection and service-token issue, rotation, and revocation use the shared audit helpers when those endpoints are added.

Audit details allow approved metadata such as changed field names, roles, and snapshot IDs. They exclude passwords, credential hashes, session and invitation tokens, DSNs, raw SQL, and runtime parameter values. The API's unexpected-error log records the request ID and exception type. Keep Uvicorn access logging off and retain the proxy's reduced log format so paths, query strings, headers, and bodies stay out of access logs.

## Secret injection

- For local Compose, run `python scripts/dev_env.py`. Keep the generated `.env` local. Commit only placeholder names and synthetic examples.
- Set `DATABASE_URL` for the API and `MIGRATION_DATABASE_URL` for migration and retention tasks. Supply each from the deployment secret store to its own process and keep the roles distinct. Supply `CELERY_BROKER_URL` to broker clients separately. Use a protected authenticated broker in shared environments.
- Keep runner credentials and GitHub credentials in separate secret-store entries and scope them to the components that use them. For the planned GitHub App deployment, mount the private key as a restricted read-only file and set `GITHUB_PRIVATE_KEY_FILE` to its path. Inject `GITHUB_WEBHOOK_SECRET` separately.
- Restart affected processes after rotating a credential. Verify readiness and the affected workflow, then revoke the previous credential. Keep credentials out of image layers, logs, CI command output, and runbook examples.

## Audit retention

Audit rows are immutable. The API role can insert and read them. Only the migration table owner can remove them. `AUDIT_RETENTION_DAYS` defaults to 180 and `AUDIT_RETENTION_BATCH_SIZE` defaults to 1,000. The cutoff is evaluated in UTC and a run processes at most one batch, oldest first.

From the repository root, preview the next batch and apply it when retention deletion is intended:

```sh
docker compose run --rm migrate python -m app.audit_retention
docker compose run --rm migrate python -m app.audit_retention --apply
```

Use the same Compose overrides as the deployment. Run with the migration role through the scheduler or operator session. Preview returns a bounded count. Apply reports how many rows were removed. If the batch fills, repeat in a separate run. Preserve any evidence required for an investigation through an approved restricted export before deletion. Retention applies to the live database. Backup expiry follows the deployment's backup policy.
