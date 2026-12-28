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

## Local acceptance tests

Use one **disposable offline VM per scenario** with systemd, only loopback,
no Transmission state and the runtime dependencies preinstalled. Include
curl, iproute2, Python 3 and the usual Ubuntu base tools. Supply the output
directory and a directory with the three matching, verified Transmission PPA
4.1.5-0ppa1~noble1 packages in their original filenames.

```sh
sudo DISPOSABLE_VM=yes ./release/test-noble.sh fresh /path/to/output /path/to/ppa
```

Repeat with active, stopped, disabled and disabled-active on separate clean
snapshots. Tests change service configuration and use synthetic credentials.
To exercise both packaged UIs with mock RPC and synthetic destinations,
prepare Node 22, Playwright 1.61.1 and its Chromium in a scratch directory,
then run from the source root on Linux with dpkg-deb available.

```sh
out=$PWD/build/packages/$(git rev-parse HEAD)
work=$(mktemp -d)
npm install --prefix "$work" playwright@1.61.1
"$work/node_modules/.bin/playwright" install chromium
cp web/tests/folders.browser.mjs "$work/"
dpkg-deb -x "$out"/transmission-common_*.deb "$work"
mkdir -p "$work/build/web-folders" "$work/web"
tar -xf "$out"/transmission-web-*.tar.gz -C "$work/build/web-folders"
ln -s "$work/usr/share/transmission/public_html" "$work/web/public_html"
(cd "$work/web" && node --test ../folders.browser.mjs)
```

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
