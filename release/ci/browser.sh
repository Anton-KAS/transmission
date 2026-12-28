#!/usr/bin/env bash
# Test the installed Web roots with the same mock RPC as local development.
set -euo pipefail
out=$(realpath "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp release/ci/package*.json web/tests/folders.browser.mjs "$work/"
cd "$work"
npm ci
node --version
npm --version
node_modules/.bin/playwright install --with-deps chromium --only-shell
node_modules/.bin/playwright --version
dpkg-deb -x "$out"/transmission-common_*.deb .
mkdir -p build/web-folders web
tar -xf "$out"/transmission-web-*.tar.gz -C build/web-folders
ln -s "$work/usr/share/transmission/public_html" web/public_html
cd web
node --test ../folders.browser.mjs
