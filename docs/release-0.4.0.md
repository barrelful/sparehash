# SpareHash v0.4.0 release preparation

**Experimental/Beta; not yet tagged or published.** The dependency-aware
deployment implementation is prepared for release. No architecture changes are
included in this release preparation.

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

The upstream baseline `cf3d85b013880d76d91c397ee142d6b006af4186` has passing
GitHub CI. Release preparation runs the repository's nonprivileged test,
lint, type-check, build and artifact checks, and verifies that the committed
runtime dependency bundle can be built from `pyproject.toml` and `uv.lock` using
real production wheels.

The new native deployment has **not** undergone fresh VM lifecycle validation.
No VM provisioning, privileged installation, uninstall, update or mining tests
are part of this release preparation. The v0.3 lifecycle evidence does not
validate the new native v0.4 dependency deployment.

## Maintainer release steps

Use the reviewed, clean release commit SHA in place of `RELEASE_COMMIT` and the
existing pinned Nitrokey primary fingerprint shown below. Keep the signing key
local; `qa/build_release.py` invokes normal GPG pinentry and verifies the
detached signature using the application's installed public trust.

```sh
git fetch origin main
git switch --detach RELEASE_COMMIT
test -z "$(git status --porcelain --untracked-files=normal)"
test "$(git rev-parse HEAD)" = "RELEASE_COMMIT"
git tag -s -u 23E9CE0E1C95324190571379766F2AE440E1019A \
  -m "SpareHash v0.4.0" v0.4.0
git push origin refs/tags/v0.4.0
python3 qa/build_release.py --tag v0.4.0 \
  --sign 23E9CE0E1C95324190571379766F2AE440E1019A --output dist
gpg --verify dist/sparehash-0.4.0-bundle-v2.tar.gz.asc \
  dist/sparehash-0.4.0-bundle-v2.tar.gz
gh release create v0.4.0 --draft --prerelease --title "SpareHash v0.4.0" \
  --notes "Experimental/Beta release. Requires a one-time fresh installation; no backward-compatible migration. Bundles locked pure Python runtime dependencies and supports signed dependency-aware application updates. Fresh native deployment VM lifecycle validation remains outstanding." \
  dist/sparehash-0.4.0-bundle-v2.tar.gz \
  dist/sparehash-0.4.0-bundle-v2.tar.gz.asc
```

The build command requires a clean checkout at the exact tag and produces the
native archive, detached signature, conventional wheel and sdist. Verify that
the wheel and sdist identify version `0.4.0` and that the native archive and
signature both exist. Publish a GitHub draft release for tag `v0.4.0` with these
required assets (the final command above creates the draft and uploads them):

- `sparehash-0.4.0-bundle-v2.tar.gz`
- `sparehash-0.4.0-bundle-v2.tar.gz.asc`

Do not attach or publish an old-format `-source.tar.gz` update asset for v0.4.
Only publish the draft after maintainer review and explicit release approval.
