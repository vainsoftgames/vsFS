#!/bin/bash
# Run with a disposable APFS mount. Neither the installed app, publisher
# key nor the user's launch-at-login registration is changed.
set -euo pipefail
cd "$(dirname "$0")/.."
work="$(mktemp -d /private/tmp/vsfs-update-tests-XXXXXXXX)"
export COPYFILE_DISABLE=1 MACOSX_DEPLOYMENT_TARGET=14.0
cleanup() {
    if ! /usr/bin/python3 -B -c 'import os,sys; sys.exit(int(os.path.ismount(sys.argv[1])))' "$work/Auto Test"; then
        echo "A test drive is mounted. Keeping $work for recovery." >&2
    else
        rm -rf "$work"
    fi
}
trap cleanup EXIT
cp -R App Sources Tests "$work"
cd "$work"
export CLANG_MODULE_CACHE_PATH="$work/modules"
python3 -B Tests/store_fixture.py "$work"
printf '%s\n' Sources/*.cpp | xargs -n 1 -P 3 xcrun clang++ -std=c++20 -O0 -c
files=()
for file in App/*.swift; do
    [[ "$file" == App/Main.swift ]] || files+=("$file")
done
xcrun swiftc -D VSFS_UPDATE_TESTS -swift-version 5 -Onone -whole-module-optimization -parse-as-library \
    -target "$(uname -m)-apple-macos14.0" -import-objc-header Sources/Bridge.h \
    -module-cache-path "$work/modules" "${files[@]}" Tests/UpdateTests.swift ./*.o \
    -lc++ -lsqlite3 -framework CoreFoundation -framework NetFS -o verify
./verify "$work"
python3 -B Tests/session.py ./verify
