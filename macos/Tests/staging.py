#!/usr/bin/env python3
"""Time local APFS and vsFS writes before any new file is published to COLD."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import statistics
import subprocess
import tempfile
import time

from mounted import MiB, Mount
from transports import check, create, digest, mountpoint, save


def counters():
    raw = subprocess.check_output(["/usr/bin/nfsstat", "-c", "-3", "-f", "JSON"], timeout=10)
    client = json.loads(raw)["Client Info"]
    counts = client["NFSv3 RPC Counts"]
    return {**client["RPC Info"], "writes": counts["Write"], "commits": counts["Commit"]}


def measured(file, payload, expected):
    before = counters()
    durations = []
    view = memoryview(payload)
    start = time.perf_counter_ns()
    with file.open("xb", buffering=0) as out:
        opened = time.perf_counter_ns()
        last = opened
        for pos in range(0, len(view), MiB):
            check(out.write(view[pos:pos + MiB]) == MiB, "Short local write")
            now = time.perf_counter_ns()
            durations.append((now - last) / 1e6)
            last = now
        os.fsync(out.fileno())
        flushed = time.perf_counter_ns()
    closed = time.perf_counter_ns()
    after = counters()
    check(digest(file) == expected, "Local save digest mismatch")
    file.unlink()
    return {
        "ms": round((closed - start) / 1e6, 3),
        "createMs": round((opened - start) / 1e6, 3),
        "writeMs": round(sum(durations), 3),
        "slowestWriteMs": round(max(durations), 3),
        "slowestWriteMiB": 1 + durations.index(max(durations)),
        "fsyncMs": round((flushed - last) / 1e6, 3),
        "closeMs": round((closed - flushed) / 1e6, 3),
        "systemRPCv3": {k: v - before[k] for k, v in after.items()},
    }


def run(exe, report, rounds, warm_first, smb):
    check(not report.exists() and not report.with_suffix(".writing").exists(), "Use a new report path")
    if smb:
        smb = smb.resolve(strict=True)
        check(smb.is_dir() and smb.stat().st_dev != Path("/private/tmp").stat().st_dev,
              "Choose a mounted SMB folder")
        subprocess.run(["/usr/bin/smbutil", "statshares", "-m", str(mountpoint(smb))],
                       stdout=subprocess.DEVNULL, check=True, timeout=10)
    base = Path(tempfile.mkdtemp(prefix="vsfs-apfs-control-", dir="/private/tmp"))
    cold, drive = base / "cold", base / "Local Control"
    if smb:
        cold = smb / (".vsfs-staging-" + secrets.token_hex(12))
    marker = secrets.token_bytes(24)
    owned = False
    cfg = base / "trial.json"
    m = Mount(exe, cfg)
    try:
        cold.mkdir()
        if smb:
            create(cold / "identity", marker)
            owned = True
        cfg.write_text(json.dumps(dict(schemaVersion=1, coldPath=str(cold), hotPath=str(base / "hot"),
                                       mountPath=str(drive), cacheMiB=896, reserveMiB=512,
                                       expirationSeconds=3600, syncDelaySeconds=3600,
                                       allowLocalCold=not bool(smb), hidden=True)))
        if warm_first:
            original = cold / "prefill"
            with original.open("xb") as f:
                if smb:
                    fcntl.fcntl(f, fcntl.F_NOCACHE, 1)
                stream = hashlib.sha256()
                for _ in range(256):
                    part = os.urandom(MiB)
                    stream.update(part)
                    check(f.write(part) == len(part), "Short prefill write")
                f.flush()
                os.fsync(f.fileno())
            expected_stream = stream.digest()
        m.start()
        if warm_first:
            check(digest(drive / "prefill") == expected_stream, "Cache fill mismatch")
        result = {"cold": "SMB" if smb else "APFS", "sizeMiB": 128, "prefillMiB": 256 if warm_first else 0, "pairs": []}
        for i in range(rounds):
            payload = os.urandom(result["sizeMiB"] * MiB)
            expected = hashlib.sha256(payload).digest()
            pair = {"round": i + 1}
            order = [("APFS", base), ("vsFS", drive)]
            for kind, path in (reversed(order) if i % 2 else order):
                if warm_first and kind == "vsFS":
                    m.stop()
                    m.start()
                    check(digest(drive / "prefill") == expected_stream, "Cache read mismatch")
                    check(m.call("status")["coldRead"] == 0, "Unexpected refetch")
                pair[kind] = measured(path / ("trial-" + str(i)), payload, expected)
                print(i + 1, kind, pair[kind], flush=True)
            state = m.call("status")
            check(not state["pending"] and not state["uploaded"] and not state["coldRead"],
                  "Unexpected data outside HOT")
            result["pairs"].append(pair)
            save(report, result)
        for k in ("APFS", "vsFS"):
            times = [pair[k]["ms"] for pair in result["pairs"]]
            print(k, "median ms", statistics.median(times), "range", min(times), max(times))
    finally:
        m.stop()
        check(not drive.is_mount(), "Local control is busy")
        if smb and owned:
            check(not cold.is_symlink() and not cold.is_mount() and
                  (cold / "identity").read_bytes() == marker, "Test identity changed")
            if warm_first:
                (cold / "prefill").unlink(missing_ok=True)
            (cold / "identity").unlink()
            cold.rmdir()
        shutil.rmtree(base)
        print("CLEANED", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--pairs", type=int, choices=range(1, 17), default=8)
    parser.add_argument("--warm-first", action="store_true",
                        help="Remount and read a 256 MiB cached file before each vsFS write.")
    parser.add_argument("--smb", type=Path, help="Use a temporary subfolder on a mounted SMB share")
    args = parser.parse_args()
    run(args.executable.resolve(strict=True), args.report.absolute(), args.pairs, args.warm_first, args.smb)
