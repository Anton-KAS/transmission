# Unsigned Ubuntu 24.04 packages (amd64)

Build on a trusted checkout with Docker (Linux amd64 support), Bash, Git and
Python 3. Use a fresh clone with the official tag pinned in `release/kas.json`.

```sh
git submodule update --init --recursive
JOBS=4 ./release/build-noble.sh
cd "build/packages/$(git rev-parse HEAD)"
sha256sum -c SHA256SUMS
```

The optional first argument selects a new output directory. The script refuses
dirty checkouts and missing or mismatched submodules. Docker needs network
access to prepare the toolchain and the Linux npm cache. The build runs as an
unprivileged user with networking disabled. No signing or publishing is done.
The base images are pinned. Ubuntu package repositories can change. Keep the
builder image identified in the manifest for repeated builds. Set
`NOBLE_BUILDER` to that local image ID to skip network preparation entirely. Checksums detect
corruption and do not authenticate the publisher. Compare the package and
archive hashes across builds. The buildinfo file records the build date and
parallelism, so its digest and dependent checksums can vary.

The three packages share a Debian version. The standalone Web archive and
source archive use the release tag. The manifest includes the source commits,
toolchain, artifact hashes and daemon/RPC pair exercised during packaging.
This pair is the compatibility target for the standalone UI. Other versions
need independent testing. Review the buildinfo and changes files before sharing.

## Installation

Use only artifacts from a trusted source. Back up configuration, state and
any service overrides before upgrading. Run the simulation first from the
verified artifact directory. Stop if APT proposes unrelated changes. Desktop
packages including Qt and GTK may require another exact version of common.
This package set targets headless installations.

Before upgrading, check that /var/lib/transmission-daemon/downloads is a real
directory or mount point. The installer refuses to change permissions through
a symlink, even with a statoverride. If the directory is a symlink, migrate to
a bind mount or set download-dir to the actual destination before upgrading
and restore a regular directory at the original path.

```sh
sudo apt-get -s --no-remove install ./*.deb
sudo apt-get --no-remove install ./*.deb
```

On upgrade, keep the existing configuration when prompted. On first install,
RPC listens on loopback with logins locked. Stop transmission-daemon, set
rpc-username and replace rpc-password in /etc/transmission-daemon/settings.json
using a private editor, then start the service. See /etc/transmission-daemon/README.config.
The daemon saves settings at shutdown. Do not edit them while running.
The service runs as debian-transmission. Grant it access to download locations.

Common contains the regular UI. Optionally unpack the Web archive into an
empty, versioned directory readable by the service. Place a separate
[download-folders.json](../web/README.md#standalone-web-ui-with-download-folders) at the root beside index.html. This
file is served to clients. Folder selection is a UI convenience and cannot
restrict RPC clients. Use a systemd drop-in to set the absolute path, e.g.

```ini
[Service]
Environment=TRANSMISSION_WEB_HOME=/opt/transmission/web
```

Run `systemctl daemon-reload` and restart the service. Remove just this override
and repeat to return to the regular UI.

## Required CI and local acceptance tests

`kas-pr.yml` checks the proposed merge into `release/custom`. Only Markdown
under `docs/` other than the installed `rpc-spec.md` takes the fast path.
Changes to generated Web assets fail the check. The stable status is
**KAS CI**. Before requiring it alongside **Linked issue**, verify its
actual name and source on GitHub Actions with successful, failing, cancelled,
fork and documentation PRs. Review workflow changes before merging.

`kas-suite.yml` always runs the full suite on its input commit. Release
automation must call it with the approved full SHA, require success and
match the returned `sha`. Download `artifact-id` from that run, verify the
SHA256 of `SHA256SUMS` against `checksums`, then verify the files before
signing. Never publish PR artifacts. The upload exists even when a later
test fails. Only the successful suite supplies the promotion record.

The package build runs CTest, including the native libraries, command-line
utilities and KAS checks. To run the remaining checks on Ubuntu with Docker
and Node 22, start at the repository root with a verified build.

```sh
out="build/packages/$(git rev-parse HEAD)"
(cd web && npm ci && npm run lint && node --test tests/*.test.mjs)
./release/ci/browser.sh "$out"
./release/ci/vm.sh "$out"
```

The browser script installs Chromium and its system dependencies on the
test runner and exercises both packaged UIs with mock RPC. The VM runner
creates one Noble amd64 disk and boots a fresh offline QEMU snapshot per
scenario with systemd. To run a subset, append scenario names after the
directory. `fresh` checks installation and the standalone archive.
`active`, `stopped`, `disabled` and `disabled-active` migrate from the
Transmission PPA. Set `PPA_URL` to an archived mirror if necessary.
The three hashes in `ci/ppa.sha256` apply to either source. Set `VM_IMAGE`
to reuse an image built from `release/ci/Dockerfile`.

`upgrade` checks KAS package replacement and active service restart. Until
a lower KAS release exists, the runner repacks the candidate with a lower
`~ci1` version and matching dependencies inside the temporary container.
This tests package scripts with identical binaries. When preparing the next
release, commit `release/ci/previous.sha256` with a first line of
`# https://.../releases/download/<tag>` and the three verified package
checksum lines from the previous signed release. The fixture must be strictly
older. A missing download or invalid pin fails the run.

`test-noble.sh` modifies system configuration. Run it only through the
disposable guest harness. All data and credentials are synthetic.

## Source and packaging provenance

The source archive includes recursive submodules, build instructions, COPYING
and licenses. Git metadata is excluded. To rebuild, clone the fork, check out
the manifest's forkSha detached, fetch the upstream tag, initialize submodules
recursively and compare `git submodule status --recursive` with the manifest.
Extract the source archive outside the checkout and compare the entire clean
tree including all submodules with `diff -qr --exclude=.git`. Run the usual
build from the verified Git checkout. An archive alone cannot verify ancestry.

The Debian files adapt the [Transmission PPA packaging for Noble](https://ppa.launchpadcontent.net/transmissionbt/ppa/ubuntu/pool/main/t/transmission/transmission_4.1.5-0ppa1~noble1.debian.tar.xz)
(SHA-256 `240dfd585f6e91626f6cbd51916d072f15e544df8c4edb293b8f9c3e119f1f78`).
See [copyright](debian/copyright) for attribution and terms. The build uses
the vendored recipe and does not apply the PPA version or Web patches.
