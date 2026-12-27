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


def run(exe, base, count, rounds, sizes):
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
            m = Mount(exe, cfg)
            volumes.append((m, drive))
            m.start()
        cases = []
        with ThreadPoolExecutor(count) as pool:
            for n in range(rounds):
                for kib, mib in sizes:
                    payload = os.urandom(mib * MiB)
                    barrier = threading.Barrier(count)
                    saves = [pool.submit(save_one, d, kib * 1024, payload, barrier) for m, d in volumes]
                    samples = [s.result() for s in saves]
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
    parser.add_argument("--limit-ms", type=float, default=0, help="Fail if a write takes this long")
    args = parser.parse_args()
    report = args.report.absolute()
    check(not report.exists() and not report.with_suffix(".writing").exists(), "Select a new report path")
    sizes = [(1024, 128)]
    if args.mixed:
        sizes += [(4, 8), (64, 32)]
    results = []
    binaries = []
    for exe in args.executables:
        # Leave the temporary directory intact if unmount fails.
        base = Path(tempfile.mkdtemp(prefix="vsfs-pressure-", dir="/private/tmp"))
        cases = run(exe.resolve(strict=True), base, args.volumes, args.rounds, sizes)
        shutil.rmtree(base)
        results.append(cases)
        binaries.append(binary_info(exe.resolve(strict=True)))
        save(report, {"volumes": args.volumes, "binaries": binaries, "builds": results})
        for kib, mib in sizes:
            times = [s["ms"] for c in cases if c["writeKiB"] == kib for s in c["saves"]]
            print(kib, "KiB writes, median ms", statistics.median(times), "max", max(times))
    if args.limit_ms:
        check(
            all(s["worstWriteMs"] < args.limit_ms for cases in results for c in cases for s in c["saves"]),
            "A single write exceeded the time limit",
        )


if __name__ == "__main__":
    main()
