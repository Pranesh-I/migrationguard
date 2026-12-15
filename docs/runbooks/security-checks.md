# Security checks before release

Task 077 adds a `security` CI job alongside backend, integration, frontend and
image checks. It runs on ordinary pull requests to main, including forks, and
pushes to main. It needs only `contents: read`, no repository secrets, no OIDC,
no registry publication and no Security Events write access. It never uses
`pull_request_target`. Checkout does not retain credentials. All Actions use
full commit SHA pins, and both scanners use immutable container digests in
`scripts/security-tools.json`.

## Run and reproduce

From the repository root with Python 3.12 and Docker:

```sh
python scripts/security-scan.py
```

The script copies the hash-pinned Python runtime and development requirements
into separate scanner inputs named `requirements.txt`, alongside the npm lockfile.
This avoids relying on automatic recognition of the repository's `.lock` names.
It checks that Python and npm scan results are present. It builds the backend
runtime, frontend runtime and isolated PostgreSQL guest, then scans exported
image archives. Scanner containers get no Docker socket. Gitleaks scans the full
checked-out Git history with 100% redaction and only the read-only `.git`
directory mounted, so local environment files are outside its filesystem view.

Use `--output /path/to/results` to retain evidence elsewhere. With an approved
public build CA, use `--build-ca /path/to/ca.pem`; certificate verification stays
enabled. `--skip-build` is only for repeating scans of the already-built local
`migrationguard/{backend,web,guest}:security` images. Normal CI always builds.

The vulnerability database refreshes once per run, then all four vulnerability
scans use that same snapshot. The JSON summary records scanner digests, lockfile
SHA256 hashes, built image IDs, database timestamps/hash and sorted findings.
Keep the output cache to replay against the same database snapshot. Advisory
updates and changing base image tags can change findings between runs, so compare
those recorded inputs before comparing results.

CI uploads JSON reports even on gate failure for seven days. Reports include
vulnerabilities and redacted secret matches, but no image archives or vulnerability
database. Treat these artifacts as security evidence. Never print unredacted
matches while investigating.

## Gate and finding review

Any secret finding fails the job. HIGH and CRITICAL dependency/image findings
fail unless they have an exact, unexpired review in
`docs/security-reviewed-findings.json`. Unfixed findings are included. Lower
severity findings remain visible in the summary for review. Tool errors, missing
lockfile ecosystem coverage and malformed reports fail rather than pass silently.

Prefer upgrading the affected lockfile or base image and rerunning the complete
scan. A reviewed exception must identify `target` (`dependencies`, `backend`,
`web` or `guest`), advisory `id`, `package`, installed `version`, a concrete
`reason`, accountable `owner` and ISO `expires` date. A changed target, version
or advisory requires another review. No wildcard, global CVE exclusion or secret
exception is supported. Expired reviews fail. Review the actual reachability and
available fix before recording an exception; do not approve a finding merely to
make CI green. Gate success is not a claim that the application has no security
issues.

Before assuming a package update is unavailable, rebuild the affected image with
`docker build --no-cache` and its usual Dockerfile/context. Local build caches can
retain an earlier package-upgrade layer even while the advisory database changes.

For a real secret, revoke/rotate it first, remove the source and assess history
exposure. Never add the value to an allowlist. Reviewed synthetic fixtures should
use clearly synthetic values that do not resemble live credentials.

## Authentication and tenant coverage

`backend/tests/integration/test_dashboard_security.py` checks anonymous users and
admin/developer/viewer accounts from both the owning and foreign organizations.
It covers dependency exploration, migrations, job/report history and details,
token metadata, upload, submission, rerun and token issue. Foreign resources return
404, anonymous requests return 401, and restricted same-tenant roles return 403.
Denied writes, missing CSRF and foreign origins leave a full database fingerprint
unchanged. Resource-specific tests additionally cover declaration scope, token
rotation/revocation, GitHub binding, inventory parent forgery and report privacy.

Run the targeted matrix with the integration test database/Redis environment:

```sh
cd backend
python -m pytest tests/integration/test_dashboard_security.py tests/integration/test_tenancy.py
```

## Task 077 recorded review

The [measured baseline](security-results/task077.json) records the scanner inputs,
image IDs, database hash and all severities. The scan completed on 16 December
2026 in the operator's Asia/Calcutta timezone. Dependency coverage included 47
runtime Python packages, 53 development Python packages and 177 npm packages,
including development dependencies. Dependency, web-image and guest-image scans
reported zero vulnerabilities; Git history reported zero secrets. The gate passed
with zero unreviewed HIGH/CRITICAL findings.

Fixes applied before the recorded scan:

- Upgraded cryptography from 49.0.0 to 50.0.0 in both hash-locked environments for
  [CVE-2026-69247](https://github.com/advisories/GHSA-g6cj-pr64-35w5). The CFFI
  requirement remains satisfied by the existing locked CFFI version.
- Applied available Debian runtime security upgrades and Alpine web runtime
  upgrades, including the fixed BusyBox packages.
- Pinned the PostgreSQL 16 guest to a scanner-supported Alpine 3.24 base, applied
  its package updates and removed the unused inherited root entrypoint and gosu
  helper. The guest continues to start directly as UID/GID 70 with its own launcher.

The backend still reports 69 HIGH and 2 CRITICAL package/advisory matches across
25 distinct advisories. None has an available fix in the scanned Debian package
feed. These remain visible, with exact package/version reviews expiring
2027-01-15, rather than being removed from the reports:

| Component | Current reachability review |
| --- | --- |
| Kerberos libraries | KDC and kadmind binaries are absent. The current platform deployment uses password-authenticated PostgreSQL and supplies no Kerberos credentials/configuration. Re-review before enabling GSS/Kerberos. |
| SQLite | The API requires PostgreSQL URLs, does not import/use SQLite and never executes uploaded SQL in SQLite. Re-review before introducing SQLite, FTS or session changesets. |
| ncurses | The application exposes no terminal UI or interactive terminal and does not parse user input through ncurses. |
| gzip, ACL, Perl | The API does not decode LZH archives, manipulate ACLs or invoke Perl/Archive::Tar. Uploads are JSON/SQL stored through the application. |
| systemd libraries | The affected systemd-homed executable is absent; the service runs as an unprivileged Uvicorn/Celery process. |
| Debian zlib / MiniZip | [Debian's advisory notes](https://security-tracker.debian.org/tracker/CVE-2023-45853) explain that the affected contrib/minizip code is not built into bookworm zlib binaries. Runtime inspection found no MiniZip installation. |

The review is an agent reachability assessment, recorded as such in the JSON;
it is not a claim that upstream packages are patched. Re-review if application
features, authentication, image contents or deployment mounts change. LOW,
MEDIUM and UNKNOWN findings are retained for maintenance triage and are outside
the HIGH/CRITICAL gate policy.

Verification passed with the patched lock: 228 backend unit/contract tests, 26
targeted authorization/resource integration tests and two scanner-policy tests.
The rebuilt guest passed its isolation/rollback smoke check and 40 controller
checks; one platform-specific test was skipped on Windows. Backend health and
Nginx configuration smoke checks passed. The guest's deployment digest must still
be audited on its dedicated rootless runner host before deployment, following
the [runner runbook](runner.md).
