# Application updates (experimental)

The dependency-aware v0.4 bundle requires a fresh installation: uninstall an
older release using its supported procedure, retaining configuration by default,
then install the authenticated new bundle. There is no legacy migration. Later
compatible releases update the application and its `runtime-deps.zip` together;
no Python package download is needed on the installed system.

Updates never
update XMRig, rewrite configuration/credentials/manual pause, or change boot
startup preferences. A running controller returns to active; a stopped controller
remains stopped. Mining re-evaluates current blockers rather than resuming blindly.

```sh
sparehash --version
sparehash update --check
sudo sparehash update
sudo sparehash update --from ./release.tar.gz
sudo sparehash update --recover
```

Check/from/recover are mutually exclusive. Check is rootless and read-only; an
available update still exits zero. Mutation requires root (exit 2 otherwise).
Network, authentication and update failures exit 1, including when the previous
application was automatically restored successfully. No downgrade, force,
unsigned-input or post-success rollback option exists.

Copy both `release.tar.gz` and `release.tar.gz.asc` for fully offline updates.
Renaming requires renaming both. Originals are never deleted. Online discovery
includes numeric GitHub pre-releases and requires the `bundle-v2.tar.gz`/signature pair;
availability does not authenticate an archive. Both update paths use the same
staged detached-GPG verification before extraction or candidate execution.

Application updates use the public certificate and primary fingerprint pinned in
the installed application. v0.4.0 adopts the project-owned Ed25519 certificate.
Installations pinned to the previous certificate reject the new signer and
require a fresh installation. See [application signing trust](release-0.4.0.md#application-signing-trust)
for the pinned fingerprint and independent verification.

## Failure and interruption

Ordinary incomplete-publication/activation failures restore the protected previous
app, launcher, both units and app receipts automatically. An interrupted process
retains `/var/lib/sparehash/update.json` and its matching lifecycle hold. Any
journal, including a corrupt one or one without a hold, inhibits mining across
restart while status IPC remains available. Do not delete journals or holds.

Run `sudo sparehash update --recover`. With a broken/missing installed CLI, use
the known-good protected source copy printed before publication:

```sh
sudo /usr/bin/python3 -I -S -B /opt/sparehash/.update-backup/src/sparehash/__main__.py update --recover
```

Recovery restores an incomplete installation, or finishes finalisation of an
already committed outcome. Without a pending journal it does not restore an old
version. A retained backup is recovery material, not a version selector. If empty
proof, integrity or restoration cannot be established, inhibition/evidence remain
and the concrete failure is reported; there is no force-clear option. Preserve
foreign contents and ask the maintainer rather than removing safety records.
