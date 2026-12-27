#!/bin/bash
# Build on local APFS even when the source tree lives on SMB.
set -euo pipefail
cd "$(dirname "$0")"
source_root="$PWD"
out="${1:-$source_root/dist}"
if [[ "${VSFS_SIGNING:-adhoc}" == developer-id ]]; then
    [[ $# == 1 && -n "$1" && ! -e "$out" && ! -L "$out" ]] || {
        echo 'Specify a new local directory for the Developer ID build.' >&2
        exit 2
    }
    /bin/bash Scripts/sign-distribution.sh --check
    mkdir -m 700 "$out"
else
    mkdir -p "$out"
fi
out="$(cd "$out" && pwd)"
work="$(mktemp -d /private/tmp/vsfs-compile-XXXXXX)"
trap 'rm -rf "$work"' EXIT
arch="$(uname -m)"
export MACOSX_DEPLOYMENT_TARGET=14.0
export CLANG_MODULE_CACHE_PATH="$work/modules"
export COPYFILE_DISABLE=1
cp -R App Sources Scripts Tests "$work/"
cd "$work"
mkdir -p "vsFS.app/Contents/"{MacOS,Resources} vsFS.iconset
cp App/Info.plist vsFS.app/Contents/Info.plist
plutil -lint vsFS.app/Contents/Info.plist
if [[ "${VSFS_PEER:-auto}" != 0 ]] && command -v go >/dev/null; then
    echo "Compiling the optional Bonjour cache library"
    mkdir -p vsFS.app/Contents/Frameworks
    mkdir -p "$work/peer"
    cp "$source_root"/../peer/{*.go,go.mod,go.sum,NOTICE.txt} "$work/peer/"
    cp -R "$source_root/../peer/replica" "$work/peer/"
    (cd peer && CGO_CFLAGS="-O2 -g -mmacosx-version-min=14.0" \
        CGO_LDFLAGS="-mmacosx-version-min=14.0" CGO_ENABLED=1 go build -mod=readonly -trimpath -ldflags="-s -w" \
        -buildmode=c-shared -o "$work/libvsfspeer.dylib" .)
    cp libvsfspeer.dylib vsFS.app/Contents/Frameworks/
    cp peer/NOTICE.txt vsFS.app/Contents/Resources/Peer-Notices.txt
    codesign --force --sign - --timestamp=none vsFS.app/Contents/Frameworks/libvsfspeer.dylib
elif [[ "${VSFS_PEER:-auto}" == 1 ]]; then
    echo "Go 1.26 or newer is required for VSFS_PEER=1." >&2
    exit 1
else
    echo "Building without Bonjour support."
fi
echo "Compiling the $arch storage engine"
printf '%s\n' Sources/*.cpp | xargs -n 1 -P 4 xcrun clang++ \
    -std=c++20 -Wall -Wextra -Wpedantic -Werror -O2 -c
echo "Compiling the SwiftUI application and command line"
xcrun swiftc -swift-version 5 -O -whole-module-optimization -parse-as-library \
    -target "$arch-apple-macos14.0" -import-objc-header Sources/Bridge.h \
    -module-cache-path "$work/modules" App/*.swift ./*.o -lc++ -lsqlite3 -framework CoreFoundation -framework NetFS \
    -o vsFS.app/Contents/MacOS/vsFS
xcrun swift -module-cache-path "$work/modules" Scripts/Icon.swift "$work/vsFS.iconset"
iconutil --convert icns --output vsFS.app/Contents/Resources/vsFS.icns vsFS.iconset
case "${VSFS_SIGNING:-adhoc}" in
    development)
        python3 -B Scripts/sign.py vsFS.app "$source_root/../Certs/vsFS_Mac_Dev.provisionprofile"
        ;;
    adhoc) codesign --force --sign - --timestamp=none vsFS.app ;;
    developer-id) /bin/bash Scripts/sign-distribution.sh vsFS.app ;;
    *) echo "Set VSFS_SIGNING to adhoc, development or developer-id." >&2; exit 1 ;;
esac
codesign --verify --strict --verbose=1 vsFS.app
xcrun clang++ -std=c++20 -I Sources -Wall -Wextra -Wpedantic -Werror -O2 Tests/storage.cpp \
    Storage.o Database.o Library.o Offline.o Cache.o Peer.o Publish.o Sync.o Status.o NFS41.o -framework CoreFoundation -framework NetFS -lsqlite3 -o storage-test
./storage-test
./vsFS.app/Contents/MacOS/vsFS --help >/dev/null
ditto -c -k --norsrc --keepParent vsFS.app "vsFS-macOS-$arch.zip"
ditto --norsrc vsFS.app "$out/vsFS.app"
codesign --verify --strict --deep "$out/vsFS.app"
cp "vsFS-macOS-$arch.zip" "$out/"
(cd "$out" && shasum -a 256 "vsFS-macOS-$arch.zip" >"vsFS-macOS-$arch.zip.sha256")
echo "Built $out/vsFS.app"
echo "Archive $out/vsFS-macOS-$arch.zip"

