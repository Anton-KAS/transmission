#!/usr/bin/env bash
# Internal entry point for the disposable, network-isolated Ubuntu builder.
set -euo pipefail
[[ -s /modules && -d /input/.git && $PWD == /home/ubuntu/src && -n ${BUILD_IMAGE:-} ]]
[[ $(dpkg --print-architecture) == amd64 && $(git rev-parse --show-toplevel) == "$PWD" ]]
grep -qx 'VERSION_CODENAME=noble' /etc/os-release
[[ $JOBS =~ ^[1-9][0-9]*$ ]]
export LC_ALL=C.UTF-8 TZ=UTC
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
export SOURCE_DATE_EPOCH
mkdir ../artifacts
node release/version.mjs --suite noble > ../identity.json
tag=$(node -p "require('../identity.json').tag")
version=$(node -p "require('../identity.json').debianVersion")

archive() {
    tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 --numeric-owner \
        --exclude=.git -C "$1" -cf - . | gzip -n > "../artifacts/$2-$tag.tar.gz"
}
archive . transmission-source
# libpsl embeds the input mtime when deciding whether external lists are newer.
touch -d "@$PSL_EPOCH" third-party/libpsl/list/public_suffix_list.dat
# CMake copies public_html before invoking esbuild. Keep only the static inputs.
rm web/public_html/transmission-app.*
cp -R release/debian debian
cat > debian/changelog <<CHANGELOG
transmission ($version) noble; urgency=medium

  * Build Transmission KAS $tag from $(git rev-parse HEAD).

 -- Transmission KAS contributors <Anton-KAS@users.noreply.github.com>  $(date -Ru -d "@$SOURCE_DATE_EPOCH")
CHANGELOG

dpkg-buildpackage -b -us -uc -j"$JOBS"
cmp ../identity.json build/noble/kas-version.json
cp ../*.deb ../*.buildinfo ../*.changes ../artifacts/
chmod 0644 build/noble/build/web-folders/index.html
archive build/noble/build/web-folders transmission-web
python3 release/verify.py
(cd ../artifacts && sha256sum -- * > SHA256SUMS && sha256sum --check SHA256SUMS)
