#!/usr/bin/env bash
# Run from a clean Git checkout. Only committed files enter the build container.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
if [[ -n $(git status --porcelain --ignore-submodules=none) ]]; then
    echo "Commit or remove local changes before packaging" >&2
    exit 1
fi
modules=$(git submodule status --recursive)
if grep -q '^[^ ]' <<<"$modules"; then
    echo "Run git submodule update --init --recursive first" >&2
    exit 1
fi

sha=$(git rev-parse HEAD)
psl_epoch=$(git -C third-party/libpsl/list log -1 --format=%ct)
out=${1:-build/packages/$sha}
if [[ -e $out ]]; then echo "Output already exists: $out" >&2; exit 1; fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export snapshot="$tmp/src"
git init -q "$snapshot"
base=$(python3 -c 'import json; print(json.load(open("release/kas.json"))["upstream"])')
git -C "$snapshot" fetch -q --update-shallow --no-tags --no-recurse-submodules "$PWD" "$sha" "refs/tags/$base:refs/tags/$base"
git -C "$snapshot" checkout -q --detach "$sha"
# The inner shell expands Git's submodule variables.
# shellcheck disable=SC2016
git submodule foreach --recursive --quiet '
    git checkout-index --all --prefix="$snapshot/$displaypath/" &&
    printf "%s %s\n" "$sha1" "$displaypath"
' > "$tmp/modules"

if [[ -n ${NOBLE_BUILDER:-} ]]; then
    image=$(docker image inspect --format '{{.Id}}' "$NOBLE_BUILDER")
else
    docker build --platform linux/amd64 --iidfile "$tmp/image" -f release/Dockerfile.noble .
    image=$(cat "$tmp/image")
fi
mkdir "$tmp/artifacts"
docker run --rm --pull=never --platform linux/amd64 --network none \
    -e "JOBS=${JOBS:-4}" -e "BUILD_IMAGE=$image" -e "PSL_EPOCH=$psl_epoch" \
    -v "$snapshot:/input:ro" -v "$tmp/modules:/modules:ro" \
    "$image" bash -c 'set -e; cp -R /input src; cd src; ./release/package.sh >&2; tar -C ../artifacts -cf - .' \
    | tar -xf - -C "$tmp/artifacts"
mkdir -p "$(dirname "$out")"
mv "$tmp/artifacts" "$out"
echo "Verified packages: $out"
