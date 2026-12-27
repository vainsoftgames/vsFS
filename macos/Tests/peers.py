#!/usr/bin/env python3
"""Exercise paired vsFS volumes on this Mac only, with disposable identities."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

from mounted import MiB, Mount
from transports import check, command, create, digest, mountpoint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--smb", type=Path, help="Use a new test folder under this mounted SMB share")
    args = parser.parse_args()
    exe = args.executable.resolve(strict=True)
    if args.smb:
        share = args.smb.resolve(strict=True)
        check(share.is_dir() and mountpoint(share) != Path("/"), "Expected a mounted NAS folder")
        command("/usr/bin/smbutil", "statshares", "-m", str(mountpoint(share)))
    base = Path(tempfile.mkdtemp(prefix="vsfs-pair-", dir="/private/tmp"))
    test_home = base / "home"
    test_home.mkdir(mode=0o700)
    os.environ["HOME"] = str(test_home)
    cold = (share if args.smb else base) / (".vsfs-pair-" + secrets.token_hex(12))
    marker = secrets.token_bytes(24)
    owned = False
    mounts = []
    profiles = []
    drives = []

    def cli(i, *args, fail=False):
        proc = subprocess.run(
            mounts[i].exe + list(args), text=True, capture_output=True, timeout=30, check=False
        )
        check((proc.returncode != 0) == fail, f"{args[0]} exited {proc.returncode}: {proc.stderr}")
        return proc.stdout.strip()

    def wait_link():
        end = time.monotonic() + 20
        while True:
            states = [m.call("status") for m in mounts]
            if all(s.get("peerConnections", 0) > 0 for s in states):
                return
            check(
                time.monotonic() < end,
                "Bonjour pairing timed out "
                + str([{k: v for k, v in s.items() if k.startswith("peer")} for s in states]),
            )
            time.sleep(0.2)

    def read(i, name, data, peer=None):
        before = mounts[i].call("status")
        check(digest(drives[i] / name) == hashlib.sha256(data).digest(), "Read content mismatch")
        after = mounts[i].call("status")
        delta = {
            k: after.get(k, 0) - before.get(k, 0)
            for k in ["coldRead", "peerRead", "peerMisses", "peerFailures", "peerSkipped"]
        }
        if peer is True:
            check(delta["peerRead"] == len(data) and delta["coldRead"] == 0, "Unexpected SMB " + str(delta))
        if peer is False:
            check(delta["peerRead"] == 0 and delta["coldRead"] == len(data), "Unexpected peer " + str(delta))
        print("READ", i, name, delta, flush=True)
        return delta

    try:
        cold.mkdir()
        create(cold / "identity", marker)
        owned = True
        print("TEST ROOT", cold, flush=True)
        for i in range(2):
            profile = base / f"volume-{i}.json"
            drive = base / f"Volume {i}"
            # Explicit fixture mode confines both registration and transfers
            # to this Mac, including when COLD is a real SMB test folder.
            profile.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "hotPath": str(base / f"hot-{i}"),
                        "coldPath": str(cold),
                        "mountPath": str(drive),
                        "cacheMiB": 128,
                        "reserveMiB": 512,
                        "expirationSeconds": 3600,
                        "syncDelaySeconds": 3600,
                        "allowLocalCold": True,
                        "hidden": True,
                    }
                )
            )
            profiles.append(profile)
            mounts.append(Mount(exe, profile))
            drives.append(drive)

        a, b = mounts
        first = os.urandom(MiB // 2)
        second = os.urandom(MiB // 2)
        stream = os.urandom(12 * MiB + 13931)
        create(cold / "café.bin", first)
        create(cold / "other.bin", second)
        create(cold / "stream.bin", stream)
        a.start()
        check("peerActive" not in a.call("status"), "Default profile enabled sharing")
        read(0, "café.bin", first, False)
        read(0, "stream.bin", stream, False)
        a.stop()
        check(not list(test_home.rglob("device.v1")), "Default profile created keys")
        ids = [cli(i, "peer-id") for i in range(2)]
        check(all(len(p) == 64 for p in ids) and ids[0] != ids[1], "Invalid volume IDs")
        check(len(list(test_home.rglob("device.v1"))) == 1, "Device record not isolated")
        cli(0, "peer-pair", "short", fail=True)
        cli(0, "peer-pair", ids[0], fail=True)
        cli(0, "peer-pair", ids[1])
        cli(1, "peer-pair", ids[0])
        b.start()
        read(1, "other.bin", second, False)
        a.start()
        wait_link()
        cli(0, "peer-off", fail=True)
        read(1, "café.bin", first, True)
        read(0, "other.bin", second, True)
        for i, name in enumerate(["other.bin", "café.bin"]):
            index = base / f"hot-{i}" / ".vsfs-mac" / "index.sqlite"
            with sqlite3.connect(index.as_uri() + "?mode=ro", uri=True) as db:
                pair_only = db.execute("SELECT path FROM ranges JOIN peer_fills USING(key)").fetchall()
            check(pair_only == [(name,)], "Unexpected peer provenance after a direct fill")
        # Fresh metadata and previously cached multi-piece blocks.
        mixed = read(1, "stream.bin", stream)
        check(mixed["peerRead"] + mixed["coldRead"] == len(stream), "Lost or duplicate bytes")
        check(a.call("status")["peerServed"] >= len(first), "Missing provider accounting")
        pending = os.urandom(MiB // 2)
        create(drives[0] / "private.bin", pending)
        check(
            not (drives[1] / "private.bin").exists() and not (cold / "private.bin").exists(),
            "Peer exposed unpublished data",
        )
        (drives[0] / "private.bin").unlink()
        bad = os.urandom(MiB // 2)
        create(cold / "damage.bin", bad)
        read(0, "damage.bin", bad, False)
        root = base / "hot-0" / ".vsfs-mac"
        with sqlite3.connect((root / "index.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            key = db.execute("SELECT key FROM ranges WHERE path='damage.bin'").fetchone()[0]
        check(len(key) == 64 and set(key) <= set("0123456789abcdef"), "Bad object name")
        (root / "objects" / key).write_bytes(b"x" * len(bad))
        read(1, "damage.bin", bad, False)
        stale = os.urandom(MiB // 2)
        current = os.urandom(MiB // 2 + 127)
        create(cold / "change.bin", stale)
        read(0, "change.bin", stale, False)
        create(cold / "change.bin", current, True)
        read(1, "change.bin", current, False)
        a.stop()
        fallback = os.urandom(MiB // 2)
        create(cold / "fallback.bin", fallback)
        read(1, "fallback.bin", fallback, False)
        b.stop()
        for i in range(2):
            cli(i, "peer-off")
            check("peerID" not in json.loads(profiles[i].read_text()), "Pairing not cleared")
        b.start()
        check("peerActive" not in b.call("status"), "Server stayed enabled after unpair")
        b.stop()
        print(
            "PASS  opt-in, local-only Bonjour, both directions, restored content, pending isolation, "
            "corruption, changed version, unavailable provider and unpair",
            flush=True,
        )
    finally:
        for m in reversed(mounts):
            m.stop()
        check(not any(d.is_mount() for d in drives), "Drive still mounted")
        if owned:
            check(
                not cold.is_mount() and not cold.is_symlink() and (cold / "identity").read_bytes() == marker,
                "Changed test root",
            )
            shutil.rmtree(cold)
        shutil.rmtree(base)
        print("CLEANED", cold, flush=True)


if __name__ == "__main__":
    main()
