# Task 082 verification

Verified on 17 December 2026 on branch `phase/staging-production-delivery`.
This task adds automatic staging delivery after Release and reviewed manual
production promotion. Main remains unchanged during task verification.

| Check | Result |
| --- | --- |
| Complete release, security-script and deployment suite on Linux | 77 passed |
| Python lint and official checksum-verified actionlint 1.7.12 | Passed |
| Release asset integrity, tag/commit, ancestry, CI and publisher provenance | Positive and rejection cases passed |
| Actual staging/production environment approval requirement | Admission regression passed; existing production reviewer retained |
| Signed staging receipt, tampering, changed image and failed smoke | Correct result accepted; altered results rejected |
| Failed migration starts replacement services | Never; regression passed |
| Same local fixture deployed on both platform VMs | Passed |
| PostgreSQL advisory-locked Alembic revision | `0016_github_check_outbox` on both |
| Exact backend/web digests and OCI source identity | Verified on both |
| Verified HTTPS frontend, PostgreSQL/Redis readiness, authenticated Celery ping | Passed on both |
| General sudo, runtime-secret read and source write by deploy account | Denied on both |
| Malformed unprivileged gateway request | Denied on both |
| Whole deployed checkout and Python environment | Root-owned; group/other writes removed |
| Both platform operational monitors | Healthy, all checks true |
| Isolated Actions SDK | Online registration verified, unique label only |
| Test runner registration and executor VM after verification | Registration removed; VM stopped and clean snapshot restored |
| Reviewed Windows broker copy outside Git checkout | Operator-only directory; bounded rotating logs |
| Public webhook TLS and origin TLS | Verification enabled and passed |
| Public app routes / unsigned webhook | 404 / 401 |
| Actual GitHub signed PR event and redelivery | HTTP 202 |
| Legacy Windows relay processes and port 18061 listener | Absent |
| Temporary loopback registry, SSH forwards and scoped registry CA trust | Removed |

## Local digest deployment evidence

The existing task 081 images were reused without rebuilding, through a temporary
TLS-verified loopback registry. The same explicit **verification-only** manifest
was applied first on staging `.10`, then production `.11`. Production verified
the staging host's Ed25519 receipt before applying the same image references.

| Field | Value |
| --- | --- |
| Manifest SHA256 | `3195edb081d52cec0d15cc9ea0cb27dd5289ec739134a9654618294bec6b59c4` |
| Image source commit | `1a718c1d35b61dc4f5eeb78efd13f35ab9bdfeec` |
| Fixture version | `v0.0.0-rc.81` |
| Backend digest | `sha256:469116b5c4953c53f27fd074bb51d7463569383ef804e9cac32042d579fe0284` |
| Web digest | `sha256:270dd2c43e7e1722b40efded2c106241aa81f006aa9a9f9e11a8e133dea80c78` |
| Migration revision | `0016_github_check_outbox` |
| Staging smoke / production smoke | Passed / passed |

The host administrator invoked the lower-level apply function for this local
fixture; its receipt run ID `82` identifies the fixture, not a GitHub Actions
run. The installed unprivileged CLI has no bypass. It requires a real published
GHCR manifest and active trusted job, so it rejects these loopback registry
references. Local verification receipts are never uploaded as staging workflow
artifacts. Both hosts currently run the cached fixture digests with the delivery
overlay; restarting them does not require the temporary registry. First live
delivery replaces these references with eligible GHCR digests.

The temporary registry and forwards were stopped, and its Docker CA trust was
removed from platforms and the staging rehearsal runner. Existing unrelated
registries and runner services were retained.

## Webhook and executor evidence

The staging App webhook now targets the staging VM tunnel. Its public URL is
stored in root-private host state because quick tunnel hostnames change.
GitHub delivery `3859991539704922112`, GUID
`406189a8-f985-11f1-8a5a-08a88cf62b73`, was a signed `pull_request` event accepted
with HTTP 202. The existing private demo PR was closed and reopened for this
check and left open. No comments or messages were sent. Other public routes
returned 404 and an unsigned POST returned 401. GitHub SSL checks stayed on;
cloudflared verified the local staging CA and origin hostname.

An initial quick tunnel hostname returned NXDOMAIN. Verification caught it,
and DNS eventually became available on the replacement endpoint. The manager
now waits for public verified TLS and a signed public ping before updating
GitHub's URL. Regression tests cover DNS retry and refusal to cut over an
unready endpoint. The former Windows relay was already stopped; no matching
owned processes or port 18061 listener remained after signed delivery passed.

SDK 2.339.1 was downloaded from the official release and SHA256-verified:
`54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f`.
The SDK registered online with only an unpredictable job label, without the
default self-hosted/Linux/x64 labels. Verification then removed its registration
and restored the powered-off `delivery-clean` snapshot. The workflow requests
only that unique label. This prevents generic self-hosted PR jobs from claiming
the delivery executor.

Real SSH checks caught Windows archive write bits on deployed source. These
were removed across both root-owned checkouts and virtual environments, and
installation now enforces ownership/permissions before enabling the gateway.
Repeated SSH checks confirmed the deploy account cannot write source, read
runtime secrets or run arbitrary sudo commands.

## First live Actions delivery

The feature branch cannot publish a valid release or start a main-only Deploy
workflow. No main merge, remote version tag or GitHub release was created.
After a normal merge preserving task commits, wait for all five main CI jobs,
then create an eligible unused version tag. Observe Release, automatic staging
delivery and its signed artifact. Production requires manual dispatch of the
same tag and recorded environment review. These future hosted runs are not
claimed by the local verification above.

Keep the Windows broker running and restart it after workstation reboot.
Its frozen operator copy and private VM configuration stay outside Git.
See [delivery operation](staging-production-delivery.md) for recovery limits,
credential boundaries and tunnel operation.
