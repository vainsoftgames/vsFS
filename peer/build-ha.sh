#!/bin/bash
# Build static development tools on local storage. Never install or start a unit.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# != 1 || "$1" != /* || -e "$1" || -L "$1" ]]; then
    echo 'Provide a new, absolute output directory on a local disk.' >&2
    exit 2
fi
out="$1"
umask 077
mkdir -m 700 "$out"
export CGO_ENABLED=0 GOTOOLCHAIN=local
for target in linux-amd64 linux-arm64 windows-amd64 darwin-arm64; do
    system="${target%-*}"
    arch="${target#*-}"
    name="vsfs-ha-$target"
    if [[ "$system" == windows ]]; then name="$name.exe"; fi
    echo "Building $target"
    GOOS="$system" GOARCH="$arch" go build -mod=readonly -trimpath -buildvcs=false \
        -ldflags='-s -w' -o "$out/$name" ./cmd/vsfs-ha
done
cp NOTICE.txt "$out/"
cp -R examples "$out/"
cp ../docs/vsFS-Linux-Handoff.md "$out/"
cp ../docs/HA.md "$out/"
cd "$out"
if command -v sha256sum >/dev/null; then
    sha256sum vsfs-ha-* NOTICE.txt examples/* HA.md vsFS-Linux-Handoff.md >SHA256SUMS
    sha256sum -c SHA256SUMS
else
    shasum -a 256 vsfs-ha-* NOTICE.txt examples/* HA.md vsFS-Linux-Handoff.md >SHA256SUMS
    shasum -a 256 -c SHA256SUMS
fi
echo "Local development bundle in $out"
