#!/usr/bin/env bash
# Run from the repository root with a verified release directory.
set -euo pipefail
out=$(realpath "$1")
shift
if (( !$# )); then set -- fresh active stopped disabled disabled-active upgrade; fi
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R "$out" "$work/kas"

fetch_set() {
    local dir=$1 url=$2 sums=$3 digest file
    mkdir "$work/$dir"
    while read -r digest file; do
        [[ $digest != '#' ]] || continue
        [[ $digest =~ ^[0-9a-f]{64}$ && $file == transmission-*_amd64.deb && $file != */* ]] || exit 1
        curl -fsSL --retry 3 "$url/$file" -o "$work/$dir/$file"
    done < "$sums"
    (cd "$work/$dir" && shasum -a 256 -c -) < "$sums"
}

fetch_set ppa "${PPA_URL:-https://ppa.launchpadcontent.net/transmissionbt/ppa/ubuntu/pool/main/t/transmission}" release/ci/ppa.sha256
if [[ -f release/ci/previous.sha256 ]]; then
    read -r marker url < release/ci/previous.sha256
    [[ $marker == '#' && $url == https://* ]] || exit 1
    fetch_set previous "$url" release/ci/previous.sha256
fi
if [[ -z ${VM_IMAGE:-} ]]; then
    docker build --iidfile "$work/image" - <release/ci/Dockerfile
    VM_IMAGE=$(cat "$work/image")
fi
flags=(--rm --network none)
if [[ -c /dev/kvm ]]; then flags+=(--device=/dev/kvm); fi
docker run "${flags[@]}" -v "$work:/input:ro" \
    -v "$PWD/release/ci:/ci:ro" -v "$PWD/release/test-noble.sh:/test-noble.sh:ro" \
    "$VM_IMAGE" /ci/boot.sh "$@"
