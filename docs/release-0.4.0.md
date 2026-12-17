# SpareHash v0.4.0 release preparation

**Experimental/Beta.** This release adds dependency-aware native deployments and
switches application release trust to a project-owned Ed25519 OpenPGP certificate.

## Release highlights

- Prometheus-compatible external blockers can gate mining through multiple
  independently configured policies. Every policy must authorize; unknown,
  blocked, malformed, stale or failed observations inhibit mining. Each policy's
  authorization expires independently.
- The locked production Python dependency set is bundled in native release
  archives and signed application updates. Python imports are isolated from host
  site packages.
- Application updates authenticate the signed bundle before applying the
  application and its runtime dependency ZIP together.
- Runtime dependencies are limited to compatible pure Python wheels that can be
  imported directly from a ZIP. Native extensions and unsupported wheel layouts
  are rejected. Development dependencies such as Hypothesis are not shipped.
- A one-time fresh installation is required. There is no backward-compatible
  migration or in-place installer upgrade from earlier releases. Remove an
  earlier installation using its supported uninstall command, then install
  v0.4.0 fresh. Configuration is retained by default during removal.

## Validation and release boundary

The release workflow runs the repository's nonprivileged tests, type checking,
lint, README validation, package builds and artifact checks before signing.
It verifies the signed bundle, dependency payload, exact build commit and
package versions before pushing a signed tag.

The new native deployment has **not** undergone fresh VM lifecycle validation.
No VM provisioning, privileged installation, uninstall, update or mining tests
are part of this release preparation. The v0.3 lifecycle evidence does not
validate the new native v0.4 dependency deployment.

## Application signing trust

The project-owned Ed25519 OpenPGP certificate has the primary fingerprint
**`D578F297E236EB69E05B1302B8CE163AFAFAF1D3`**. The installed application pins this certificate.
Obtain the public certificate and confirm the fingerprint through an independently
authenticated maintainer channel, then follow the
[README verification steps](../README.md#select-and-authenticate-the-source)
before executing installation code.

Installations pinned to the previous developer certificate reject signatures from
the project certificate. Remove the earlier installation with its supported
uninstall command and install the verified bundle fresh. By default, uninstall
retains configuration. XMRig uses its own signing trust.

## Configure and run GitHub Actions

1. Configure an upstream GitHub Actions environment named `release`. Restrict
   deployments to `main` and require maintainer approval.
2. In that environment, set `RELEASE_GPG_PRIVATE_KEY` to the ASCII-armored private
   key for the enrolled certificate. Unattended signing requires the project key
   without a passphrase. Allow the workflow token to push the signed release tag
   and manage releases under the repository rulesets.
3. Confirm whether any native v0.4.0 bundle was previously distributed, including
   outside GitHub. If one was, prepare v0.4.1 instead. Otherwise, manually resolve
   the obsolete `v0.4.0` tag pointing to
   `8cdfdcdf544f2811c5a498335e29c80c6b03e1c3` before dispatch.
4. After the release preparation PR is merged, open **Actions → Release**,
   select **main**, and click **Run workflow**. Approve the protected environment
   deployment after reviewing the workflow commit and passing checks.

Storing the signing key in CI enables unattended releases. Code that runs in an
approved signing job can use or expose the key, so protect workflow changes and
review the exact deployment commit before approval. A compromise of this key can
authorize any archive an installation trusts the certificate to sign.

The workflow publishes an experimental prerelease with these native assets.

- `sparehash-0.4.0-bundle-v2.tar.gz`
- `sparehash-0.4.0-bundle-v2.tar.gz.asc`

## Recover a failed run

- Before a tag or draft exists, fix the failure and dispatch again from the
  reviewed commit on `main`.
- If a tag exists, confirm the exact peeled commit and verify the tag locally
  against the pinned application certificate. Inspect the Releases page for a
  draft and check whether any assets have been distributed. If both are
  confirmed unpublished, the maintainer can retire the draft and tag manually
  before dispatching again. The workflow stops on either conflict.
- If publication may have succeeded, inspect the existing release and verify
  the two listed assets and their signatures before taking any action. Fix a
  published release with a new patch version. Preserve published tags and assets.
