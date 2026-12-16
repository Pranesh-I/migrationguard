# Task 081 verification

Implemented and verified on 16 December 2026 on branch
`phase/immutable-release-ci`. The real image builds used exact committed source
`1a718c1d35b61dc4f5eeb78efd13f35ab9bdfeec`; the final publisher's Docker image-ID
metadata and archive restoration were checked with the updated helper afterwards.

| Check | Result |
| --- | --- |
| Release admission/artifact/manifest regressions | 35 passed |
| Complete script test suite on Linux | 37 passed |
| Python lint | Passed |
| Official checksum-verified actionlint 1.7.12 | Passed |
| Linux Bash syntax for all seven workflow run blocks | Passed |
| All action references pinned to full commit SHAs | Passed |
| Contents/packages write permissions confined to publisher | Passed |
| Draft 2020-12 manifest contract and five invalid-manifest cases | Passed |
| Real main-push CI record, five successful required jobs | Accepted |
| Unmerged implementation branch ancestry | Rejected as required |
| Real backend and web images built | One build each |
| Image archives saved, loaded, pushed and pulled by digest | Passed |
| Original images removed before archive-only publisher check | Confirmed absent |
| Archive-only publisher restores the same two registry digests | Passed |
| Publisher rebuilds / executes deployment images | Zero / zero |
| Temporary loopback registry and its scoped Docker CA trust | Removed |
| Existing rootless runner, controller, cleanup and disk monitoring | Healthy |

Main CI evidence was read from the repository API and checked with the new
validator for exact main SHA `c5b79edd63f2d9dcc4bd31f45e03426524195ac1`:
[CI run 49628137284](https://github.com/Pranesh-I/migrationguard/actions/runs/49628137284),
attempt 1. All backend, integration, frontend, images and security jobs succeeded.
This is admission-logic verification against existing main CI; it does not claim
that the unmerged task branch has a successful main-push run.

The image verification used a temporary TLS-verified registry bound only to
`127.0.0.1:5444` on the local Linux VM. The offline test harness supplied explicit
admission fixtures because the feature branch is deliberately ineligible for a
real release. The production gate has no bypass for that branch. Local image
digests were:

| Role | Locally published registry digest |
| --- | --- |
| backend | `sha256:469116b5c4953c53f27fd074bb51d7463569383ef804e9cac32042d579fe0284` |
| web | `sha256:270dd2c43e7e1722b40efded2c106241aa81f006aa9a9f9e11a8e133dea80c78` |

The first path observed exactly two builds, two archive loads, two pushes and
two digest pulls. A separate publisher pass removed both original image tags
and confirmed the image IDs were absent, then loaded the unchanged archives
and obtained identical registry digests. It made zero build or image-execution
calls. The locked Alembic head was `0016_github_check_outbox`.

Live GHCR publication and attachment of a manifest to a GitHub release start
after a normal merge to main, successful CI on that exact commit and a new
eligible version tag. No remote candidate tag, GitHub release or deployment was
created during verification. Local test references and admission fixtures are
ineligible for live workflow promotion. Task 082 reuses them only for explicit
operator-controlled local deployment verification. The five PR checks still run when a PR is
opened.

See [immutable release operation](immutable-release.md) for first-release,
rerun and delivery instructions. Task 082 consumes the same published digest
manifest for staging and reviewed production without rebuilding.
