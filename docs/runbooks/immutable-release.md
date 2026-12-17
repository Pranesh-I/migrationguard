# Immutable image releases

Task 081 adds `.github/workflows/release.yml`. A pushed `vMAJOR.MINOR.PATCH` or
`vMAJOR.MINOR.PATCH-rc.N` tag starts validation, build and publication. RC numbers
start at 1. Tags such as `latest`, incomplete versions and versions with leading
zeroes are rejected. A candidate release does not deploy either environment.

## Admission and permissions

The checkout, tag event SHA and current remote tag must resolve to the same
commit. Both lightweight and annotated tags are supported. That commit must be
an ancestor of the fetched current `main`, with a successful **latest** main-push
run of `.github/workflows/ci.yml` for the exact SHA. All five named jobs must
complete successfully: backend, integration, frontend, images and security.
PR-only evidence, fork runs, skipped jobs and an older success followed by a
failure are rejected. If CI is still running, wait for it and rerun all release
jobs. Moving a tag or changing main during the admission snapshot fails closed.

Workflow permissions default to none. Validation and building have only
contents/read and actions/read. Only the publish job has packages/write and
contents/write. Checkouts do not persist Git credentials. Only the publisher
logs in to GHCR, with its job token through standard input. Registry auth lives
in the temporary runner directory and is logged out on completion or failure.
No runtime environment, deploy SSH, App or runner secrets are needed to build.

## Build once and publish

The build job creates exactly two `linux/amd64` deployment images:

| Role | Dockerfile/target | Registry repository | Runtime use |
| --- | --- | --- | --- |
| backend | `backend/Dockerfile`, `runtime` | `ghcr.io/pranesh-i/migrationguard/backend` | API, worker, dispatcher, migrations; optional GitHub reconciler |
| web | `frontend/Dockerfile`, `web` | `ghcr.io/pranesh-i/migrationguard/web` | HTTPS/static frontend proxy |

Each image has source repository, source commit and version OCI labels. The job
saves the built images as Docker archives, with their Docker image IDs and archive
SHA256 checksums in `build.json`. Pinned artifact actions transfer them by their
exact artifact IDs, with download digest verification. Intermediate artifacts
expire after three days.

The publisher checks repository, tag, commit, run ID, attempt, architecture,
migration head and archive checksums before loading any image. It verifies the
loaded images' labels and image IDs, pushes them with unique
`run-RUN_ID-ATTEMPT` tags, resolves registry manifest digests and pulls those
digests back to confirm the original image IDs. It never rebuilds or executes
the deployment images. No floating `latest` image is published.

The release gate runs again before publication and before release creation.
Existing releases are rejected; the workflow does not overwrite assets. A
failed partial publication may leave an unreferenced run-specific image tag,
but it does not create an approved deployment manifest. Rerun **all jobs** after
a failure, so artifacts and publisher use the same run attempt. Do not move or
delete version tags. Protect `v*` tags against updates/deletion under the
repository's tag policy before allowing additional release maintainers.

## Deployment manifest and handoff

The versioned GitHub release receives `deployment-manifest.json`, containing:

- Schema version, source repository, version tag and exact commit.
- Successful CI run, attempt, URL and the five required checks.
- Release build run/attempt, `linux/amd64` platform and one locked Alembic head.
- Backend and web **repository@sha256:...** references.

RC tags create prereleases. Releases are not automatically designated as
GitHub's latest release. The manifest contract is
`infra/deploy/deployment-manifest.schema.json`. Delivery must also validate the
expected repository, role-specific image namespaces, release provenance and
current tag/commit relationship; schema shape alone is insufficient.

The [delivery workflow](staging-production-delivery.md) uses the same verified
manifest in staging and reviewed production. It does not rebuild images or
select mutable image tags. Alembic, API and workers use the manifest's one backend image.
Runtime credentials and TLS files remain in the task 080 private host store.
The separate rehearsal guest image remains governed by its dedicated runner
audit and digest; it is not one of these two platform deployment images.

## First release and verification

Merge the release workflow and its supporting commits to main using a normal
merge commit. Wait for the five CI checks on that exact main commit to succeed.
Only then create a previously unused candidate tag on that commit, for example
`v0.1.0-rc.1`, and push that tag. Observe all three jobs and inspect the manifest
attached to the prerelease. Never use a tag on the unmerged implementation
branch as a production candidate.

Task verification exercises gate rejection cases and the real Docker
build/save/load/push/pull path against a local TLS registry. It does not merge
the branch, create a remote version tag or claim a live GHCR release before the
workflow is on main. See [task 081 verification](task-081-verification.md).

References: [GitHub package publication](https://docs.github.com/en/packages/managing-github-packages-using-github-actions-workflows/publishing-and-installing-a-package-with-github-actions)
and [artifact digest verification](https://github.com/actions/download-artifact).
