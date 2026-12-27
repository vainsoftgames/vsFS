#!/bin/bash
# Run inside macos/build.sh after a clean local build. No notary or store submission.
set -euo pipefail
[[ $# == 1 ]] || { echo 'Usage: sign-distribution.sh --check or vsFS.app' >&2; exit 2; }
team=EZA8YAV34W
identity="$(/usr/bin/security find-identity -v -p codesigning | /usr/bin/awk -v suffix="($team)\"" '
  /"Developer ID Application: / && length($2) == 40 && $2 ~ /^[0-9A-F]+$/ && $NF == suffix { print $2 }
')"
[[ "$identity" =~ ^[0-9A-F]{40}$ ]] || {
    echo 'Expected one valid Developer ID Application identity for the vsFS team.' >&2
    exit 1
}
if [[ "$1" == --check ]]; then
    echo 'The vsFS team has one valid Developer ID Application identity.'
    exit 0
fi
# Never re-sign a live installation, provisioned app or unexpected bundle.
[[ "$1" == vsFS.app && "$PWD" == /private/tmp/vsfs-compile-* && ! -L vsFS.app &&
   ! -e vsFS.app/Contents/embedded.provisionprofile && ! -e vsFS.app/Contents/_CodeSignature &&
   -f vsFS.app/Contents/MacOS/vsFS &&
   "$(plutil -extract CFBundleIdentifier raw -o - vsFS.app/Contents/Info.plist)" == io.vainsoft.vsfs ]] || {
    echo 'Use a fresh standalone vsFS build from macos/build.sh.' >&2
    exit 1
}
rule='anchor apple generic and certificate leaf[subject.OU] = "EZA8YAV34W" and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists'
sign() {
    /usr/bin/codesign --force --sign "$identity" --options runtime --timestamp "$1"
    /usr/bin/codesign --verify --strict "-R=$rule" "$1"
}
peer=vsFS.app/Contents/Frameworks/libvsfspeer.dylib
if [[ -f "$peer" ]]; then sign "$peer"; fi
sign vsFS.app
/usr/bin/codesign --verify --deep --strict '-R=identifier "io.vainsoft.vsfs"' vsFS.app
echo 'Developer ID signature verified. This build still needs notarization and stapling.'
