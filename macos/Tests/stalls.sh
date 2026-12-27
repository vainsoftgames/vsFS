#!/bin/bash
# Test instrumented filesystem calls under a private APFS fixture.
set -euo pipefail
cd "$(dirname "$0")/.."
work="$(mktemp -d /private/tmp/vsfs-stall-tests-XXXXXXXX)"
trap 'rm -rf "$work"' EXIT
cp -R Sources "$work"
mkdir "$work/Tests"
cp Tests/stalls.cpp "$work/Tests"
cd "$work"
flags=(-std=c++20 -Wall -Wextra -Wpedantic -Werror -I Sources -O0)
printf '%s\n' Sources/{Cache,Database,Library,Offline,Peer,Sync,Status}.cpp | \
    xargs -n 1 -P 3 xcrun clang++ "${flags[@]}" -c
xcrun clang++ "${flags[@]}" Tests/stalls.cpp ./*.o -framework CoreFoundation -framework NetFS -lsqlite3 -o stalls
./stalls
