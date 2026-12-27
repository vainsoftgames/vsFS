#!/usr/bin/env python3
"""End-to-end newest-wins tests. Only generated files under unique test roots."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from mounted import Mount


def eventually(probe, description, timeout=15):
    deadline = time.monotonic() + timeout
    while True:
        if probe():
            return
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for " + description)
        time.sleep(0.15)


def fixture(m, cfg, cold, drive, initial):
    def state():
        return m.call("status")

    def settled():
        now = state()
        return not now["pending"] and not now["syncing"]

    def finished():
        eventually(settled, "sync completion", timeout=initial + 18)

    def published(name, data):
        target = cold / name
        return target.is_file() and target.read_bytes() == data

    def archived(data):
        root = Path(settings["hotPath"]) / ".vsfs-mac" / "versions"
        for entry in root.glob("*.json"):
            info = json.loads(entry.read_text())
            if info["sha256"] == hashlib.sha256(data).hexdigest():
                assert (root / info["file"]).read_bytes() == data
                return True
        return False

    def backup(data):
        return any(f.read_bytes() == data for f in cold.glob(".vsfs-previous-*"))

    settings = json.loads(cfg.read_text())
    (cold / "uncached").write_bytes(b"untouched")
    m.start()
    assert state()["syncDelaySeconds"] == initial
    a, b = drive / "a.txt", drive / "b.txt"
    a.write_bytes(b"alpha")
    b.write_bytes(b"beta")
    first = time.monotonic()
    time.sleep(initial * 0.45)
    assert not (cold / b.name).exists() and not (cold / a.name).exists()
    with a.open("ab") as f:
        f.write(b" + addition")
        f.flush()
        os.fsync(f)
    last = time.monotonic()
    eventually(lambda: published(b.name, b"beta"), "independent file", initial + 10)
    elapsed = time.monotonic() - first
    assert elapsed >= initial - 0.25, elapsed
    assert not (cold / a.name).exists()
    eventually(lambda: published(a.name, b"alpha + addition"), "updated file", initial + 10)
    elapsed2 = time.monotonic() - last
    assert elapsed2 >= initial - 0.25, elapsed2
    finished()
    print(f"PASS  independent automatic saves after {elapsed:.2f}s and {elapsed2:.2f}s from last write")
    settings["syncDelaySeconds"] = 2
    cfg.write_text(json.dumps(settings))
    assert m.call("apply")["syncDelaySeconds"] == 2
    a.write_bytes(b"hot edit")
    finished()
    assert published(a.name, b"hot edit") and backup(b"alpha + addition"), state()
    print("PASS  automatic edit and verified COLD previous version")

    a.write_bytes(b"local competing save")
    time.sleep(0.25)
    (cold / a.name).write_bytes(b"newer remote edit")
    finished()
    assert published(a.name, b"newer remote edit") and archived(b"local competing save"), state()
    current = a.read_bytes()
    assert current == b"newer remote edit", (current, a.stat(), (cold / a.name).stat())
    assert state()["pulled"] >= 1
    print("PASS  newer COLD wins and displaced HOT bytes and digest are preserved")

    a.write_bytes(b"latest local")
    target = cold / a.name
    target.write_bytes(b"remote concurrent but older")
    older = time.time() - 120
    os.utime(target, (older, older))
    finished()
    assert published(a.name, b"latest local") and backup(b"remote concurrent but older"), state()
    assert a.read_bytes() == b"latest local"
    print("PASS  newer HOT wins when both sides changed, even with reversed write order")

    previous = state()["refreshed"]
    (cold / a.name).write_bytes(b"latest external version")
    eventually(lambda: state()["refreshed"] > previous, "automatic cache refresh")
    before = state()["coldRead"]
    assert a.read_bytes() == b"latest external version"
    assert state()["coldRead"] == before
    print("PASS  COLD-only change prewarmed before first read")
    with (drive / "held").open("wb") as f:
        f.write(b"begin")
        f.flush()
        os.fsync(f)
        time.sleep(3.2)
        info = state()
        assert not (cold / "held").exists(), info
        assert any(p["path"] == "held" and p["open"] for p in info["pending"]), info
        f.write(b" end")
    finished()
    assert published("held", b"begin end")
    print("PASS  open file withheld until closed")

    lock = cold / (".vsfs-lock-" + hashlib.sha256(b"retry").hexdigest())
    lock.write_bytes(b"other publisher")
    (drive / "retry").write_bytes(b"after retry")
    eventually(lambda: state()["conflicts"] == 1, "busy publisher detection")
    assert not (cold / "retry").exists() and lock.read_bytes() == b"other publisher"
    lock.unlink()
    finished()
    assert published("retry", b"after retry") and state()["conflicts"] == 0
    print("PASS  lock contention retries automatically")
    (drive / "restart").write_bytes(b"durable")
    m.stop()
    assert not (cold / "restart").exists()
    m.start()
    finished()
    assert published("restart", b"durable")
    assert not list(cold.glob(".vsfs-lock-*")) and not list(cold.glob(".vsfs-upload-*"))
    print("PASS  remount resumes automatic sync and leaves no staging locks")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--nas", type=Path)
    parser.add_argument("--delay", type=int, default=15)
    args = parser.parse_args()
    exe = args.executable.resolve(strict=True)
    base = Path(tempfile.mkdtemp(prefix="vsfs-autotest-", dir="/private/tmp"))
    drive = base / "Automatic"
    if args.nas and (not args.nas.is_dir() or args.nas.stat().st_dev == base.stat().st_dev):
        raise SystemExit("Choose a mounted NAS folder")
    cold = Path(tempfile.mkdtemp(prefix=".vsfs-auto-", dir=args.nas or base))
    cfg = base / "profile.json"
    settings = dict(schemaVersion=1, hotPath=str(base / "hot"), coldPath=str(cold),
                    mountPath=str(drive), cacheMiB=24, reserveMiB=128, retentionDays=30,
                    allowLocalCold=not bool(args.nas), hidden=True)
    if args.delay != 15:
        settings["syncDelaySeconds"] = args.delay
    cfg.write_text(json.dumps(settings))
    print("FIXTURE", cold)
    m = Mount(exe, cfg)
    try:
        fixture(m, cfg, cold, drive, args.delay)
    except BaseException:
        if m.process and m.process.poll() is None:
            print("STATUS", m.call("status"))
        raise
    finally:
        m.stop()
        if os.path.ismount(drive):
            raise RuntimeError(f"Drive is busy. Keeping test data in {base}")
        if args.nas:
            shutil.rmtree(cold)
        shutil.rmtree(base)
        print("CLEANED", cold)


if __name__ == "__main__":
    main()
