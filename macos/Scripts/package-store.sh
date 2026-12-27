#!/bin/bash
# Package an already signed, stapled distribution build. This command
# never publishes, submits to a notary or modifies the existing bundle.
set -euo pipefail
[[ $# == 2 ]] || { echo 'Usage: package-store.sh /path/to/vsFS.app OUTPUT_FOLDER' >&2; exit 2; }
root="$(cd "$(dirname "$0")/.." && pwd)"
app="$(cd "$1" && pwd -P)"
[[ ${app##*/} == vsFS.app && ! -e "$app/Contents/embedded.provisionprofile" ]] || {
    echo 'Use a standalone distribution copy of vsFS.app. Keep development profiles private.' >&2
    exit 1
}
rule='anchor apple generic and identifier "io.vainsoft.vsfs" and certificate leaf[subject.OU] = "EZA8YAV34W" and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists'
verify_bundle() {
    local bundle="$1"
    codesign --verify --strict --deep --verbose=1 "$bundle"
    codesign --verify --strict "-R=$rule" "$bundle"
    xcrun stapler validate "$bundle"
    /usr/sbin/spctl --assess --type execute "$bundle"
    xcrun lipo -verify_arch arm64 "$bundle/Contents/MacOS/vsFS"
}
verify_bundle "$app"
version="$(plutil -extract CFBundleShortVersionString raw -o - "$app/Contents/Info.plist")"
[[ "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || exit 1
name="vsFS-$version-mac-arm64.zip"
mkdir -p "$2"
out="$(cd "$2" && pwd -P)"
[[ ! -e "$out/$name" && ! -e "$out/$name.sha256" ]] || {
    echo 'A package already exists for this version.' >&2
    exit 1
}
work="$(mktemp -d /private/tmp/vsfs-vsas-XXXXXXXX)"
trap 'rm -rf "$work"' EXIT
xcrun swiftc -swift-version 5 -parse-as-library -D VSFS_PUBLISHER -module-cache-path "$work/modules" \
    "$root/App/ArchiveTrust.swift" "$root/Scripts/SignRelease.swift" -o "$work/sign"
"$work/sign" --check
ditto -c -k --norsrc --keepParent "$app" "$work/base.zip"
"$work/sign" --sign "$work/base.zip" "$work/$name"
[[ $(stat -f %z "$work/$name") -le 67108864 ]] || { echo 'Archive exceeds 64 MiB.' >&2; exit 1; }
"$work/sign" --verify "$work/$name"
ditto -x -k "$work/$name" "$work/unpacked"
verify_bundle "$work/unpacked/vsFS.app"
cp -n "$work/$name" "$out/$name"
cmp "$work/$name" "$out/$name"
(cd "$out" && set -C && shasum -a 256 "$name" > "$name.sha256")
echo "Verified $out/$name. Nothing was uploaded."
