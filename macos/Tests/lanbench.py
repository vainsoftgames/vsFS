#!/usr/bin/env python3
"""Compare Windows and SMB on fresh, temporary, mounted vsFS drives.

Use only with the isolated peer fixture documented in Bonjour-vs-SMB.md.
The real user profile, pairing keys and clean cache are never used.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time

from mounted import Mount, MiB
from transports import check, command, counts, mountpoint, traffic


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("exe", type=Path, help="Disposable benchmark app or ordinary app for --adaptive")
    cli.add_argument("root", type=Path)
    cli.add_argument("report", help="New JSON Lines filename in the test root")
    cli.add_argument("--rounds", type=int, default=6, choices=range(1, 13))
    cli.add_argument("--adaptive", action="store_true", help="Observe standard app decisions instead of forcing sources")
    cli.add_argument("--iface", default="en0")
    args = cli.parse_args()
    root = args.root.resolve(strict=True)
    exe = args.exe.resolve(strict=True)
    check(root.parent == Path("/private/tmp") and root.name.startswith("vsfs-lan-"), "Expected a test directory")
    check(root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077, "Test root is not private")
    check(re.fullmatch(r"[\w-]+\.jsonl", args.report), "Expected a report filename")
    for sub in ("home", "hot", "bench.json", "fixture.json", "owner"):
        check((root / sub).resolve(strict=True) == root / sub, "Unexpected path")
    os.environ["HOME"] = str(root / "home")
    profile = root / "bench.json"
    cfg = json.loads(profile.read_text())
    drive, cold = Path(cfg["mountPath"]), Path(cfg["coldPath"])
    check(cfg["hotPath"] == str(root / "hot") and drive.parent == root and
          drive.name == "vsFS Peer Bench" and not drive.is_symlink() and not drive.is_mount() and
          cfg["hidden"] and not cfg["allowLocalCold"] and cfg.get("syncDelaySeconds") == 3600 and
          re.fullmatch("[0-9a-f]{64}", cfg["peerID"]), "Unsafe test profile")
    check(re.fullmatch(r"\.vsfs-lan-[a-f0-9]{16}", cold.name) and not cold.is_symlink(), "Unexpected SMB fixture")
    marker = (root / "owner").read_bytes()
    check(len(marker) == 32 and (cold / "owner").read_bytes() == marker, "Missing ownership marker")
    smb = mountpoint(cold)
    check(smb.parent == Path("/Volumes"), "Needs mounted SMB")
    command("/usr/bin/smbutil", "statshares", "-m", str(smb))
    manifest = json.loads((root / "fixture.json").read_text())
    check(command(exe, "--config", profile, "peer-id").strip() == manifest["mac"], "Unexpected Mac identity")
    host = json.loads((root / "provider.json").read_text())
    check(host["publicId"] == cfg["peerID"] and
          host["fixture"] == hashlib.sha256((root / "fixture.json").read_bytes()).hexdigest(), "Wrong provider")
    names = ("small.bin", "stream.bin", "large.bin")
    for name, n in zip(names, (MiB // 2, 96 * MiB, 256 * MiB)):
        source = cold / name
        check(manifest["files"][name]["size"] == n and source.stat().st_size == n and not source.is_symlink(),
              "Unexpected file")
    nas = root / (args.report + "-smb.json")
    with nas.open("x") as f:
        json.dump({k: v for k, v in cfg.items() if k != "peerID"}, f)

    def clean(status):
        check(not any(status.get(k) for k in ["pending", "pendingBytes", "unindexed", "activeFills", "syncing",
                                              "uploaded", "staged", "bypasses"]), "Unexpected activity")
        check(status["hotPath"] == cfg["hotPath"] and status["coldPath"] == cfg["coldPath"], "Wrong volume")

    def run(name, mode):
        m = Mount(exe, nas if mode == "SMB" else profile)
        before = m.call("status")
        clean(before)
        check(not before["mounted"] and before["cacheBytes"] == 0, "Each run needs a fresh empty clean cache")
        spec = manifest["files"][name]
        size = spec["size"]
        gen = (cold / name).stat()
        check(gen.st_mtime_ns // 100 + 116444736000000000 == spec["modified"], "Generation mismatch")
        try:
            mount_start = time.perf_counter()
            m.start()
            mount_done = time.perf_counter()
            check(drive.is_mount(), "Mount failed")
            while True:
                before = m.call("status")
                if mode == "SMB":
                    check(not before.get("peerActive"), "SMB run has a peer")
                    break
                check(before.get("peerActive"), "Peer library did not start")
                if before["peerConnections"] >= 4:
                    break
                check(time.perf_counter() - mount_start < 18, "Bonjour connection timeout")
                time.sleep(0.075)
            ready = time.perf_counter()
            clean(before)
            check(not before["cacheBytes"], "Cache not empty")
            rx0 = counts("SMB", smb)["smbRX"]
            wifi0 = traffic(args.iface)[0]
            stamp = datetime.now(timezone.utc).isoformat()
            t0 = time.perf_counter()
            data = (drive / name).read_bytes()
            elapsed = time.perf_counter() - t0
            wifi = traffic(args.iface)[0] - wifi0
            rx = counts("SMB", smb)["smbRX"] - rx0
            check(len(data) == size and hashlib.sha256(data).hexdigest() == spec["sha256"], "Read mismatch")
            del data
            after = m.call("status")
            clean(after)
            check(gen.st_mtime_ns == (cold / name).stat().st_mtime_ns, "COLD changed")
            delta = {k: after.get(k, 0) - before.get(k, 0) for k in
                     ("peerRead", "coldRead", "hotRead", "peerMisses", "peerSkipped", "peerFailures", "fills")}
            check(delta["peerRead"] + delta["coldRead"] == size and after["cacheBytes"] == size,
                  "Not an entire first read " + str(delta))
            if mode == "SMB":
                check(delta["coldRead"] == size, "Unexpected peer data in the SMB baseline")
                if not args.adaptive:
                    check(rx >= size, "SMB traffic did not cover the payload")
            elif not args.adaptive:
                check(delta["peerRead"] == size and delta["coldRead"] == 0, "Mixed source in peer trial")
            out = dict(startedUTC=stamp, name=name, bytes=size, source=mode, ms=elapsed * 1000,
                       MiBps=size / MiB / elapsed, smbRX=rx, wifiRX=wifi, verified=True,
                       mountMs=(mount_done - mount_start) * 1000, readyMs=(ready - mount_start) * 1000,
                       connections=before.get("peerConnections", 0), **delta)
            check(m.call("evict")["cacheBytes"] == 0, "Disposable cache still in use")
            return out
        finally:
            m.stop()

    with (root / args.report).open("x") as report:
        for r in range(1, args.rounds + 1):
            for index, name in enumerate(names):
                modes = ["SMB", "Automatic" if args.adaptive else "Windows"]
                if (r + index) % 2 == 0:
                    modes.reverse()
                for place, mode in enumerate(modes, 1):
                    row = run(name, mode)
                    row.update(round=r, position=place)
                    report.write(json.dumps(row) + "\n")
                    report.flush()
                    print(f"R{r} {name:10} {mode:10} {row['ms']:8.2f} ms {row['MiBps']:6.1f} MiB/s "
                          f"peer {row['peerRead']/MiB:.2f} NAS {row['coldRead']/MiB:.2f} SMB RX {row['smbRX']/MiB:.3f} "
                          f"skipped {row['peerSkipped']} failures {row['peerFailures']} ready {row['readyMs']:.0f} ms",
                          flush=True)


if __name__ == "__main__":
    main()

