#!/usr/bin/env python3
"""A second edit during transfer must keep its own complete quiet interval."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from mounted import Mount, MiB
from autosync import eventually


def test(exe, nas):
    base = Path(tempfile.mkdtemp(prefix="vsfs-during-transfer-", dir="/private/tmp"))
    if nas and (not nas.is_dir() or nas.stat().st_dev == base.stat().st_dev):
        raise SystemExit("Choose a mounted NAS folder")
    cold = Path(tempfile.mkdtemp(prefix=".vsfs-overlap-", dir=nas or base))
    drive = base / "Writes"
    cfg = base / "profile.json"
    cfg.write_text(json.dumps(dict(schemaVersion=1, hotPath=str(base / "hot"), coldPath=str(cold),
                                   mountPath=str(drive), cacheMiB=8, reserveMiB=128,
                                   allowLocalCold=not bool(nas), hidden=True, syncDelaySeconds=3)))
    print("FIXTURE", cold, flush=True)
    m = Mount(exe, cfg)
    try:
        m.start()
        target = drive / "video.bin"
        original = os.urandom(32 * MiB)
        target.write_bytes(original)
        # Trigger the first transfer immediately so the test can synchronise
        # with its actual temporary file. No test hooks run inside the service.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(m.call, "sync")
            deadline = time.monotonic() + 10
            while not any(cold.glob(".vsfs-upload-*")):
                if result.done() or time.monotonic() >= deadline:
                    raise AssertionError("Could not observe the in-flight upload")
                time.sleep(0.001)
            with target.open("ab") as f:
                f.write(b"final frame")
                f.flush()
                os.fsync(f.fileno())
            changed = time.monotonic()
            reply = result.result(timeout=20)
        assert len(reply["pending"]) == 1 and reply["conflicts"] == 0, reply
        assert not (cold / target.name).exists(), reply
        assert not list(cold.glob(".vsfs-upload-*")) and not list(cold.glob(".vsfs-lock-*"))
        assert target.read_bytes() == original + b"final frame"
        eventually(lambda: (cold / target.name).exists(), "later automatic save", timeout=30)
        assert time.monotonic() - changed >= 2.9
        eventually(lambda: not m.call("status")["pending"], "verified latest save", timeout=30)
        assert (cold / target.name).read_bytes() == original + b"final frame"
        print("PASS  in-flight save cancelled, second edit stayed readable and won after its own idle interval")
    finally:
        m.stop()
        if os.path.ismount(drive):
            raise RuntimeError(f"Drive is busy. Keeping test data in {base}")
        if nas:
            shutil.rmtree(cold)
        shutil.rmtree(base)
        print("CLEANED", cold)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--nas", type=Path)
    args = parser.parse_args()
    test(args.executable.resolve(strict=True), args.nas)
