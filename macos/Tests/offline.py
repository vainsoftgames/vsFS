#!/usr/bin/env python3
"""Drop only an owned COLD subfolder while the real vsFS client stays mounted."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from mounted import MiB, Mount
from autosync import eventually


def test(m, config, base, cold, parked, drive):
    state = lambda: m.call("status", timeout=5)
    data = os.urandom(9 * MiB + 719)
    edit = b"offline sample"
    untouched = os.urandom(8 * MiB + 561)
    (cold / "Assets").mkdir()
    (cold / "Assets" / "warm").write_bytes(data)
    (cold / "partial").write_bytes(untouched)
    (cold / "edit").write_bytes(edit)
    (cold / "newest").write_bytes(b"initial")
    (cold / "metadata").write_bytes(b"needs NAS")
    (cold / "listed").write_bytes(b"listed only")
    (cold / "gone").write_bytes(b"deleted later")
    (cold / "Space me").mkdir()
    full = drive / "Assets" / "warm"
    m.start()
    assert state()["coldOnline"]
    assert {"listed", "gone", "Space me"} <= set(os.listdir(drive))
    assert state()["coldRead"] == 0
    (cold / "gone").unlink()
    eventually(lambda: "gone" not in os.listdir(drive), "online directory change")
    assert full.read_bytes() == data and (drive / "edit").read_bytes() == edit
    assert (drive / "newest").read_bytes() == b"initial"
    assert (drive / "metadata").stat().st_size == 9
    with (drive / "partial").open("rb", buffering=0) as handle:
        assert handle.read(8192) == untouched[:8192]
    warm = state()
    assert warm["coldRead"] < len(data) + len(untouched)
    capacity = shutil.disk_usage(drive).total
    assert capacity == warm["coldTotal"]
    started = time.monotonic()
    cold.rename(parked)
    eventually(lambda: not state()["coldOnline"], "NAS outage", 10)
    print(f"PASS  COLD loss detected in {time.monotonic()-started:.2f}s, drive stayed mounted")
    assert os.path.ismount(drive) and full.read_bytes() == data
    assert m.call("doctor")["coldOnline"] is False
    assert m.call("evict", success=False)["ok"] is False
    (drive / "outbox").mkdir()
    work = drive / "outbox" / "draft.tmp"
    fresh = os.urandom(1 * MiB + 33)
    with work.open("xb") as f:
        f.write(fresh)
        f.flush()
        os.fsync(f)
    work = work.rename(work.with_name("final"))
    assert work.read_bytes() == fresh
    assert m.call("sync", success=False)["ok"] is False
    assert not (parked / "outbox").exists()
    m.stop()
    assert state()["canResumeOffline"]
    m.start()
    live = state()
    assert not live["coldOnline"] and live["pendingBytes"] == len(fresh), live
    if not json.loads(config.read_text())["allowLocalCold"]:
        assert "@" not in live.get("reconnectURL", "") and live["coldState"] != "differentLibrary"
    assert live["cacheBytes"] == warm["cacheBytes"] and live["coldTotal"] == warm["coldTotal"]
    assert shutil.disk_usage(drive).total == capacity
    assert {"Assets", "partial", "metadata", "edit", "newest", "outbox"} <= set(os.listdir(drive))
    assert "warm" in os.listdir(drive / "Assets")
    assert "gone" not in os.listdir(drive) and (drive / "Space me").is_dir()
    assert (drive / "listed").stat().st_size == 11
    print("PASS  names, types, sizes and removals remembered from browsing with no payload")
    assert full.read_bytes() == data and (drive / "edit").read_bytes() == edit
    assert work.read_bytes() == fresh
    assert state()["coldRead"] == 0 and state()["hits"] > 0
    print("PASS  offline process restart, folders, HOT bytes, same capacity, durable new file and rename")
    with (drive / "partial").open("rb", buffering=0) as f:
        assert f.read(4096) == untouched[:4096]
        start = time.monotonic()
        try:
            os.pread(f.fileno(), 4096, len(untouched) - 4096)
        except OSError:
            assert time.monotonic() - start < 5
        else:
            raise AssertionError("uncached tail returned bytes")
    try:
        (drive / "metadata").read_bytes()
    except OSError:
        pass
    else:
        raise AssertionError("metadata-only file must fail")
    assert state()["coldRead"] == 0
    print("PASS  previously read partial head available, uncached tail and metadata-only read refused")
    with (drive / "edit").open("r+b") as f:
        f.seek(2)
        f.write(b"XX")
        f.flush()
        os.fsync(f)
    updated = b"ofXXine sample"
    assert (drive / "edit").read_bytes() == updated
    (drive / "newest").write_bytes(b"pending edit")
    m.stop()
    m.start()
    assert (drive / "edit").read_bytes() == updated
    assert (drive / "newest").read_bytes() == b"pending edit"
    assert work.read_bytes() == fresh and state()["coldRead"] == 0
    cold.mkdir()
    try:
        eventually(lambda: state()["coldState"] == "differentLibrary", "different folder refusal", 10)
        time.sleep(2.5)
        s = state()
        assert not list(cold.iterdir()) and not s["coldOnline"] and len(s["pending"]) == 4, s
        assert (parked / "edit").read_bytes() == edit
        assert not (parked / "outbox").exists()
        assert work.read_bytes() == fresh
    finally:
        cold.rmdir()
    print("PASS  edits and fsync survived second restart, lookalike path received no writes")
    (parked / "newest").write_bytes(b"NAS changed later")
    dev = os.stat(drive).st_dev
    start = time.monotonic()
    parked.rename(cold)
    eventually(lambda: state()["coldOnline"], "reconnect", 15)
    time_to_reconnect = time.monotonic() - start
    eventually(lambda: not state()["pending"] and not state()["syncing"], "flush after outage", 35)
    info = state()
    assert info["reconnects"] == 1 and info["conflicts"] == 0, info
    assert os.path.ismount(drive) and os.stat(drive).st_dev == dev
    assert (cold / "outbox" / "final").read_bytes() == fresh
    assert (cold / "edit").read_bytes() == updated
    assert (cold / "newest").read_bytes() == b"NAS changed later"
    assert (drive / "newest").read_bytes() == b"NAS changed later"
    assert any(p.read_bytes() == edit for p in cold.glob(".vsfs-previous-*"))
    history = base / "hot" / ".vsfs-mac" / "versions"
    digest = hashlib.sha256(b"pending edit").hexdigest()
    assert any((info := json.loads(p.read_text()))["sha256"] == digest and
               (history / info["file"]).read_bytes() == b"pending edit" for p in history.glob("*.json"))
    assert not list(cold.glob(".vsfs-upload-*")) and not list(cold.glob(".vsfs-lock-*"))
    print(f"PASS  same mount reattached in {time_to_reconnect:.2f}s, automatic new and edit sync, "
          "newest wins both ways with verified backups")
    cold.rename(parked)
    eventually(lambda: not state()["coldOnline"], "repeat outage", 10)
    m.stop()
    m.start()
    assert work.read_bytes() == fresh and (drive / "edit").read_bytes() == updated
    assert (drive / "newest").read_bytes() == b"NAS changed later"
    assert state()["coldRead"] == 0 and state()["pending"] == []
    parked.rename(cold)
    eventually(lambda: state()["coldOnline"], "second reconnect", 15)
    print("PASS  next outage and restart used latest published and received HOT bytes without a NAS read")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("executable", type=Path)
    p.add_argument("--nas", type=Path, help="existing mounted SMB folder, never ejected")
    args = p.parse_args()
    exe = args.executable.resolve(strict=True)
    if args.nas and (not args.nas.is_dir() or args.nas.stat().st_dev == Path("/private/tmp").stat().st_dev):
        raise SystemExit("Choose a mounted SMB folder")
    base = Path(tempfile.mkdtemp(prefix="vsfs-offline-", dir="/private/tmp"))
    drive = base / "Resilience"
    root = Path(tempfile.mkdtemp(prefix=".vsfs-offline-", dir=args.nas or base))
    token = os.urandom(32)
    marker = root / "test-owner"
    marker.write_bytes(token)
    cold, parked = root / "source", root / "parked"
    cold.mkdir()
    config = base / "profile.json"
    config.write_text(json.dumps(dict(schemaVersion=1, hotPath=str(base / "hot"), coldPath=str(cold),
                                      mountPath=str(drive), cacheMiB=64, reserveMiB=128,
                                      expirationSeconds=-1, syncDelaySeconds=2,
                                      allowLocalCold=not bool(args.nas), hidden=True)))
    m = Mount(exe, config)
    print("FIXTURE", root)
    try:
        test(m, config, base, cold, parked, drive)
    except BaseException:
        if m.process and m.process.poll() is None:
            print("STATUS", m.call("status"))
        raise
    finally:
        m.stop()
        if os.path.ismount(drive) or root.is_symlink() or marker.read_bytes() != token:
            raise RuntimeError(f"Keeping test data in {base} and {root}")
        shutil.rmtree(root)
        shutil.rmtree(base)
        print("CLEANED", root)


if __name__ == "__main__":
    main()
