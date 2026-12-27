#!/usr/bin/env python3
"""Simulate an unexpected exit of a disposable local vsFS test process."""
from pathlib import Path
import argparse
import json
import hashlib
import os
import shutil
import subprocess
import tempfile
from mounted import Mount


def test(exe):
    root = Path(tempfile.mkdtemp(prefix="vsfs-recovery-",dir="/private/tmp"))
    hot, cold, volume = root/"hot",root/"cold",root/"Crash Test"
    cold.mkdir()
    cfg = dict(schemaVersion=1,hotPath=str(hot),coldPath=str(cold),mountPath=str(volume),
               hidden=True,allowLocalCold=True,expirationSeconds=120,cacheMiB=16,reserveMiB=64)
    config = root/"config.json"
    config.write_text(json.dumps(cfg))
    instance = Mount(exe,config)
    runtime = None
    try:
        instance.start()
        runtime = Path((hot/".vsfs-mac"/"live").read_text().splitlines()[0])
        original = os.urandom(256*1024+37)
        with (volume/"pending.bin").open("xb") as fd:
            fd.write(original)
            fd.flush()
            os.fsync(fd.fileno())
        assert len(instance.call("pending")) == 1
        assert not any(cold.iterdir())
        child = instance.process
        child.kill()
        child.wait(timeout=5)
        instance.process = None
        assert not instance.call("status")["mounted"]
        pending = instance.call("pending")
        assert len(pending) == 1
        owner = Path(pending[0]["hotFile"]).name
        # Simulate the exact publication claim and partial upload left by
        # an exit after fsync of the remote lock but before atomic rename.
        lock = cold / (".vsfs-lock-" + hashlib.sha256(b"pending.bin").hexdigest())
        lock.write_text(owner)
        (cold / (".vsfs-upload-" + owner)).write_bytes(original[:4096])
        # Simulate an interrupted create after writing a staging object but
        # before its metadata was committed. This must never be auto-published.
        orphan = hot/".vsfs-mac"/"pending"/("0"*32)
        with orphan.open("xb") as file:
            file.write(b"recover me")
        assert instance.call("status")["unindexed"] == 1
        instance.start()
        assert not runtime.exists()
        assert instance.call("status")["unindexed"] == 1
        assert (volume/"pending.bin").read_bytes() == original
        assert instance.call("push")["ok"]
        assert (cold/"pending.bin").read_bytes() == original
        assert list(cold.iterdir()) == [cold/"pending.bin"]
        instance.call("evict")
        instance.stop()
        assert orphan.read_bytes() == b"recover me"
        print("PASS  interrupted drive recovery, fsynced changes, interrupted publication reclaimed, unindexed data preserved, verified sync")
    finally:
        instance.stop()
        if str(volume) in subprocess.check_output(["/sbin/mount"],text=True):
            subprocess.run(["/sbin/umount",str(volume)],timeout=20,check=True)
        if not volume.is_mount():
            shutil.rmtree(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable",type=Path)
    test(parser.parse_args().executable.resolve(strict=True))

