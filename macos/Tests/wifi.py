#!/usr/bin/env python3
"""Measure SMB session traffic for fresh files and warm reads on a real Mac.

Only creates files in an isolated subdirectory. Session counters also include
other software using the same NAS connection. No network settings are changed.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
import time

from mounted import Mount, MiB


def counters(nas):
    while not nas.is_mount() and nas.parent != nas:
        nas = nas.parent
    raw = subprocess.check_output(["/usr/bin/smbutil", "multichannel", "-m", str(nas)],
                                  text=True, timeout=10)
    return tuple(int(re.search("Total " + direction + r" Bytes:\s*(\d+)", raw)[1])
                 for direction in ("RX", "TX"))


def make(path, source):
    # Bypass the Mac's write-side file cache so the first read can exercise
    # Wi-Fi. Always inspect the measured SMB bytes before calling a run cold.
    with path.open("xb", buffering=0) as f:
        fcntl.fcntl(f, fcntl.F_NOCACHE, 1)
        for pos in range(0, len(source), MiB):
            piece = memoryview(source)[pos:pos+MiB]
            assert f.write(piece) == len(piece)
        os.fsync(f.fileno())


def read_all(path):
    digest = hashlib.sha256()
    with path.open("rb", buffering=0) as stream:
        while piece := stream.read(MiB):
            digest.update(piece)
    return digest.digest()


def run(exe, nas, size, report):
    if nas.stat().st_dev == Path("/private/tmp").stat().st_dev:
        raise ValueError("Choose a mounted SMB path")
    counters(nas)
    base = Path(tempfile.mkdtemp(prefix="vsfs-link-", dir="/private/tmp"))
    cold = Path(tempfile.mkdtemp(prefix=".vsfs-link-", dir=nas))
    drive = base / "Transfer test"
    config = base / "config.json"
    config.write_text(json.dumps(dict(schemaVersion=1, coldPath=str(cold), hotPath=str(base/"hot"),
                                      mountPath=str(drive), cacheMiB=3*size, reserveMiB=512,
                                      expirationSeconds=3600, syncDelaySeconds=120,
                                      allowLocalCold=False, hidden=True)))
    m = Mount(exe, config)
    results = {}
    print("FIXTURE", cold, flush=True)

    def measure(label, func, useful=0):
        stats = m.call("status")
        rx, tx = counters(nas)
        start = time.perf_counter()
        value = func()
        seconds = time.perf_counter() - start
        read, written = counters(nas)
        after = m.call("status")
        result = dict(ms=round(seconds*1000, 2), smbRX=read-rx, smbTX=written-tx,
                      coldRead=after["coldRead"]-stats["coldRead"],
                      hotRead=after["hotRead"]-stats["hotRead"], fills=after["fills"]-stats["fills"])
        if useful:
            result["usefulMiB/s"] = round(useful / MiB / seconds, 2)
        results[label] = result
        print(label, json.dumps(result), flush=True)
        return value

    try:
        source = os.urandom(size * MiB)
        digest = hashlib.sha256(source).digest()
        for name in ("direct", "stream", "sparse"):
            make(cold / name, source)
        make(cold / "replace", source[:16*MiB])
        for i in range(16):
            make(cold / ("tiny%02d" % i), source[i:i+4096])
        m.start()
        assert measure("SMB baseline", lambda: read_all(cold / "direct"), len(source)) == digest
        assert measure("Cold stream", lambda: read_all(drive / "stream"), len(source)) == digest
        m.stop()
        m.start()
        assert measure("Warm stream", lambda: read_all(drive / "stream"), len(source)) == digest
        offsets = [i * 4 * MiB + 256 * 1024 for i in range(size//4)]
        random.Random(21).shuffle(offsets)

        def probes():
            with (drive / "sparse").open("rb", buffering=0) as f:
                for offset in offsets[:12]:
                    assert os.pread(f.fileno(), 4096, offset) == source[offset:offset+4096]

        measure("Scattered 4 KiB", probes)
        m.stop()
        m.start()
        measure("Warm scattered", probes)

        def sizes():
            for i in range(16):
                assert (drive / ("tiny%02d" % i)).stat().st_size == 4096

        measure("16 file stats", sizes)
        measure("Repeat 16 file stats", sizes)
        def small():
            for i in range(16):
                assert (drive / ("tiny%02d" % i)).read_bytes() == source[i:i+4096]
        measure("Open 16 tiny files", small)
        measure("Reopen 16 tiny files", small)

        edit = source[MiB:17*MiB]
        measure("Replace 16 MiB in HOT", lambda: (drive / "replace").write_bytes(edit), len(edit))
        reply = measure("Sync edit incl backup", lambda: m.call("sync"), len(edit))
        assert not reply["pending"], reply
        assert (cold / "replace").read_bytes() == edit
        backups = list(cold.glob(".vsfs-previous-*"))
        assert len(backups) == 1 and backups[0].read_bytes() == source[:16*MiB]
        def in_place():
            with (drive / "stream").open("r+b") as f:
                f.seek(4096)
                f.write(b"updated")
                f.flush()
                os.fsync(f.fileno())

        measure("In-place edit of warm file", in_place)
        usage = m.call("status")
        if "reusedForEdit" in usage:
            assert usage["reusedForEdit"] >= len(source), usage
            assert not results["In-place edit of warm file"]["coldRead"]
            assert not results["Replace 16 MiB in HOT"]["coldRead"]
            assert results["Scattered 4 KiB"]["coldRead"] < len(offsets)*4*MiB
        expected = hashlib.sha256(source[:4096]+b"updated"+source[4103:]).digest()
        assert read_all(drive / "stream") == expected
        assert read_all(cold / "stream") == digest
        assert not results["Warm stream"]["coldRead"] and not results["Warm scattered"]["coldRead"]
        measure("Idle 6s", lambda: time.sleep(6))
        if report:
            report.write_text(json.dumps(dict(sizeMiB=size, results=results), indent=2) + "\n")
    finally:
        m.stop()
        if os.path.ismount(drive):
            raise RuntimeError(f"Drive is busy. Keeping test data in {base}")
        shutil.rmtree(cold)
        shutil.rmtree(base)
        print("CLEANED", cold, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--nas", required=True, type=Path)
    parser.add_argument("--size-mib", default=64, type=int, choices=[48, 64, 96, 128, 256])
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    run(args.executable.resolve(strict=True), args.nas.resolve(strict=True), args.size_mib, args.report)
