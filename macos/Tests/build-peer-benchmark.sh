#!/bin/bash
# Build a throwaway read benchmark, never an update or the installed app.
# Force each available peer range to have a 2 s deadline. Keep the normal
# version, pin, digest, access checks and failover. Use F_NOCACHE on SMB
# so a repeat run cannot silently measure the client's SMB file cache.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $# == 1 && "$1" == /private/tmp/* && ! -e "$1" && ! -L "$1" ]] || {
    echo "Specify a new local output directory under /private/tmp." >&2
    exit 2
}
export COPYFILE_DISABLE=1
stage="$(mktemp -d /private/tmp/vsfs-lan-build-XXXXXX)"
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/macos" "$stage/peer"
cp -R App Sources Scripts Tests build.sh "$stage/macos/"
cp ../peer/{*.go,go.mod,go.sum,NOTICE.txt} "$stage/peer/"
cp -R ../peer/replica "$stage/peer/"
python3 -B - "$stage" <<'PY'
from pathlib import Path
import sys
base = Path(sys.argv[1])
def change(name, old, new):
    path = base / name
    src = path.read_text()
    if src.count(old) != 1:
        raise RuntimeError("Benchmark source changed in " + name)
    path.write_text(src.replace(old, new))
change("peer/transport.go", "return p.fetchWithin(v, offset, into, p.policy.choose)",
       "return p.fetchWithin(v, offset, into, func([32]byte, int, time.Time) time.Duration { return 2 * time.Second })")
read = "FD remote = source.openFile(path);"
change("macos/Sources/Cache.cpp", read,
       read + '\n            require(fcntl(remote.get(), F_NOCACHE, 1) != -1, EIO, "Benchmark needs F_NOCACHE");')
PY
VSFS_PEER=1 VSFS_SIGNING=adhoc /bin/bash "$stage/macos/build.sh" "$1"
echo "Disposable benchmark only. Do not install or distribute this build."

