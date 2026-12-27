#!/bin/bash
# Build the storage library and its tests on APFS in a disposable folder.
set -euo pipefail
cd "$(dirname "$0")/.."
work="$(mktemp -d /private/tmp/vsfs-sanitizers-XXXXXX)"
trap 'rm -rf "$work"' EXIT
cp -R Sources Tests "$work/"
cd "$work"
flags=(-std=c++20 -I Sources -O1 -g -fno-omit-frame-pointer
       -Wall -Wextra -Wpedantic -Werror -fsanitize=address,undefined)
printf '%s\n' Sources/{Cache,Database,Library,Offline,Peer,Publish,Sync,Status,Storage,NFS41}.cpp | \
    xargs -n 1 -P 4 xcrun clang++ "${flags[@]}" -c
xcrun clang++ "${flags[@]}" Tests/storage.cpp ./*.o -framework CoreFoundation -framework NetFS -lsqlite3 -o core
UBSAN_OPTIONS=halt_on_error=1 ./core
