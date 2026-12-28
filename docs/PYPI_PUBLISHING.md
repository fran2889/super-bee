# PyPI Publishing

super-bee is published to PyPI from the artifacts attached to a GitHub release.
Publishing is a **manual deployment**: a maintainer runs the `Publish to PyPI`
workflow for a chosen release tag, and it reuses the wheel and sdist already
attached to that GitHub release (no rebuild). A release must therefore exist and
be published, not a draft, with its artifacts attached, before it can be
published.

release-please is the only release path. It runs on pushes to `main` and opens a
release pull request from Conventional Commits. The `Release Please` workflow
publishes the draft release when that pull request is merged. Do not hand-edit
versions, tags, or `.release-please-manifest.json`.

The published artifacts are:

- Wheel: `super_bee-<version>-py3-none-any.whl`
- Source distribution: `super_bee-<version>.tar.gz`

The wheel includes the vendored `skills/` directory under `super_bee/skills`, so
an installed package can mount the skills without a checkout.

## Overview

The `Publish to PyPI` workflow is triggered manually via `workflow_dispatch` and
requires a tag input. It downloads the wheel and sdist from the specified GitHub
Release and publishes them to PyPI. No code is built during this workflow. A
`verify-release` job checks the tag format before any upload, and all publish
runs are serialized so two dispatches cannot publish at once.

## Publishing Environment

The publish job runs in the `pypi` GitHub environment. Deployments to that
environment are allowed only from `main` and `v*` tags, and it has no required
reviewers. A workflow dispatched from any other branch or tag fails at the
environment gate before it can publish.

Publishing uses OIDC trusted publishing, so there is no stored token. Keep the
trusted publisher scoped to this workflow and the `pypi` environment.

## Enabling PyPI Publishing

1. On PyPI, add a trusted publisher for `super-bee`: owner `fran2889`,
   repository `super-bee`, workflow `publish-to-pypi.yml`, environment `pypi`.
   Until the project exists on PyPI, register a pending publisher from your
   account's Publishing settings instead; the first successful publish converts
   it into a normal publisher. A pending publisher does not reserve the name, so
   set it up only when you are ready to publish.
2. In the GitHub repository, create an environment named `pypi` and restrict
   deployments to `main` and `v*` tags. This repository already has that
   environment.

## Publishing New Versions

1. Merge the release-please pull request, for example
   `chore(main): release 0.2.0`. release-please creates the `v0.2.0` tag and a
   draft GitHub release, then the `Release Please` workflow builds the wheel and
   sdist, checks them with `twine`, smoke-tests the wheel in a fresh
   environment, attaches them to the draft, and publishes the release.
2. Wait for the `Release Please` workflow to finish successfully.
3. Navigate to **Actions** > **Publish to PyPI** in the GitHub repository.
4. Click **Run workflow**.
5. Select the release tag to publish.
6. Click **Run workflow**.

The `Release Please` workflow verifies that the tag names the commit it checked
out before it builds anything; a tag for an earlier commit fails the run.

The `Publish to PyPI` workflow checks the tag format before deploying to the
`pypi` environment, downloads the artifacts attached to the published release,
and publishes them. A draft release is invisible to the job's `contents: read`
token, so a draft or missing release fails at the download; publish the release
first. The artifacts are not rebuilt, so what reaches PyPI is what was tested on
GitHub.

The run deploys to the `pypi` environment. There are no required reviewers, so
it starts as soon as it is dispatched.

### Recovering a failed release build

A failed `Release Please` run is not retried. The build steps only run when
release-please creates a release in that run, so a re-run after the draft
already exists does not rebuild its assets or repair the draft. If the first run
failed before release-please created the draft, a re-run can still create it and
build the assets.

If the run fails before the release is published, the draft can be left with
missing or partial assets. Roll forward instead:

1. Delete only the draft GitHub release: `gh release delete vX.Y.Z --yes`. Do
   not pass `--cleanup-tag`.
2. Fix the problem on `main` with a commit that increments the release-please
   version. A commit that does not bump it does not open the next release pull
   request. See
   [release-please: releasable units](https://github.com/googleapis/release-please#release-please-bot-does-not-create-a-release-pr-why).
3. Merge the next release pull request when it appears. It bumps to the next
   version.

The release-please config sets `force-tag-creation`, so the tag exists while the
release is a draft. The `Protect release tags` ruleset makes every `v*` tag
immutable: it cannot be deleted or moved. release-please uses the tag to find
the previous release
([how release-please determines the previous release](https://github.com/googleapis/release-please/blob/main/docs/troubleshooting.md#how-does-release-please-determine-the-previous-release)),
so the next release covers only newer commits. Do not change the tag ruleset.

If the build and asset upload succeeded and only the final publish failed, the
assets are already attached. Publish the draft from the Releases page, or run
`gh release edit vX.Y.Z --draft=false`, instead of rolling forward.

If the run failed the tag check, the draft has no assets and the tag names the
earlier commit. Delete only the draft and roll forward. Do not upload assets
built from a different commit to that tag.

## Failure Handling

- A run that fails with an environment protection error before its first step
  was not dispatched from `main` or a `v*` tag. Dispatch it from `main`.
- A publish is not retried. PyPI rejects a second upload of the same version, so
  a failed publish is recovered by rolling forward to a new version, not by
  re-dispatching the same tag. A failed release build is handled as described in
  [Recovering a failed release build](#recovering-a-failed-release-build).
