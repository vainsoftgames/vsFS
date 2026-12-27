#!/usr/bin/env python3
"""Exercise concurrent saves to separate private mounts, without a NAS."""

import argparse
import hashlib
import json
import os
import shutil
import statistics
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hotbench import binary_info
from mounted import MiB, Mount
from transports import check, digest, save


def save_one(drive, chunk, data, barrier):
    path = drive / "pending"
    block = memoryview(data)
    barrier.wait(timeout=20)
    start = last = time.perf_counter_ns()
    worst = 0
    with path.open("xb", buffering=0) as f:
        opened = last = time.perf_counter_ns()
        for pos in range(0, len(block), chunk):
            check(f.write(block[pos : pos + chunk]) == chunk, "Short write")
            now = time.perf_counter_ns()
            worst = max(worst, now - last)
            last = now
        os.fsync(f.fileno())
        flushed = time.perf_counter_ns()
    end = time.perf_counter_ns()
    check(digest(path) == hashlib.sha256(data).digest(), "Staged data mismatch")
    path.unlink()
    return {
        k: round(v / 1e6, 3)
        for k, v in [
            ("ms", end - start),
            ("openMs", opened - start),
            ("writeMs", last - opened),
            ("worstWriteMs", worst),
            ("fsyncMs", flushed - last),
            ("closeMs", end - flushed),
        ]
    }


def run(exe, base, count, rounds, sizes, paired=None):
    volumes = []
    try:
        for i in range(count):
            root = base / str(i)
            cold, drive, cfg = root / "cold", root / "volume", root / "profile.json"
            cold.mkdir(parents=True)
            cfg.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "coldPath": str(cold),
                        "hotPath": str(root / "hot"),
                        "mountPath": str(drive),
                        "cacheMiB": 512,
                        "reserveMiB": 512,
                        "expirationSeconds": 3600,
                        "syncDelaySeconds": 3600,
                        "allowLocalCold": True,
                        "hidden": True,
                    }
                )
            )
            m = Mount(paired[i] if paired else exe, cfg)
            volumes.append((m, drive))
            m.start()
        cases = []
        with ThreadPoolExecutor(count) as pool:
            for n in range(rounds):
                for kib, mib in sizes:
                    payload = os.urandom(mib * MiB)
                    barrier = threading.Barrier(count)
                    # With two versions paired, alternate submission order. Keep the
                    # report columns in executable order regardless of who went first.
                    order = list(range(count))
                    if paired and n % 2:
                        order.reverse()
                    saves = {i: pool.submit(save_one, volumes[i][1], kib * 1024, payload, barrier) for i in order}
                    samples = [saves[i].result() for i in range(count)]
                    cases.append({"round": n + 1, "writeKiB": kib, "fileMiB": mib, "saves": samples})
                    print(
                        exe.name,
                        n + 1,
                        kib,
                        mib,
                        "ms",
                        [s["ms"] for s in samples],
                        "worst write",
                        max(s["worstWriteMs"] for s in samples),
                        flush=True,
                    )
                    del payload
                    for m, d in volumes:
                        state = m.call("status")
                        check(
                            not state["uploaded"] and not state["pending"] and not state["coldRead"],
                            "Unexpected upload, pending data or remote read",
                        )
        return cases
    finally:
        for m, drive in reversed(volumes):
            m.stop()
            check(not drive.is_mount(), "Still mounted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executables", nargs="+", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 13))
    parser.add_argument("--volumes", type=int, default=2, choices=range(1, 5))
    parser.add_argument("--mixed", action="store_true")
    parser.add_argument("--paired", action="store_true", help="Save identical bytes on two builds at the same time")
    parser.add_argument("--limit-ms", type=float, default=0, help="Fail if a write takes this long")
    args = parser.parse_args()
    report = args.report.absolute()
    check(not report.exists() and not report.with_suffix(".writing").exists(), "Select a new report path")
    sizes = [(1024, 128)]
    if args.mixed:
        sizes += [(4, 8), (64, 32)]
    results = []
    binaries = []
    if args.paired and (len(args.executables) != 2 or args.volumes != 2):
        parser.error("--paired requires two executables and two volumes")
    paths = [p.resolve(strict=True) for p in args.executables]
    groups = [paths] if args.paired else [[p] for p in paths]
    for group in groups:
        # Leave the temporary directory intact if unmount fails.
        base = Path(tempfile.mkdtemp(prefix="vsfs-pressure-", dir="/private/tmp"))
        cases = run(group[0], base, args.volumes, args.rounds, sizes, paired=group if args.paired else None)
        shutil.rmtree(base)
        for i, exe in enumerate(group):
            rows = [{**case, "saves": [case["saves"][i]]} for case in cases] if args.paired else cases
            results.append(rows)
            binaries.append(binary_info(exe))
            for kib, mib in sizes:
                times = [s["ms"] for c in rows if c["writeKiB"] == kib for s in c["saves"]]
                print(binaries[-1]["version"], kib, "KiB writes, median ms", statistics.median(times), "max", max(times))
        save(report, {"volumes": args.volumes, "paired": args.paired, "binaries": binaries, "builds": results})
    if args.limit_ms:
        check(
            all(s["worstWriteMs"] < args.limit_ms for cases in results for c in cases for s in c["saves"]),
            "A single write exceeded the time limit",
        )


if __name__ == "__main__":
    main()
