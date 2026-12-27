#!/usr/bin/env python3
"""Mount the real macOS client. Never use an existing HOT folder or NAS file."""
import argparse
import concurrent.futures
import hashlib
import json
import mmap
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import time
import unicodedata

MiB = 1024 * 1024


class Mount:
    def __init__(self, exe, config):
        self.exe = [str(exe), "--config", str(config)]
        self.process = None

    def call(self, *args, success=True, timeout=40):
        proc = subprocess.run(self.exe + list(args), capture_output=True, text=True, timeout=timeout)
        if bool(proc.returncode) == success:
            raise RuntimeError(f"{args}: {proc.stderr} {proc.stdout}")
        return json.loads(proc.stdout)

    def start(self):
        self.process = subprocess.Popen(self.exe + ["serve"], stdout=subprocess.PIPE, text=True)
        if not select.select([self.process.stdout], [], [], 30)[0]:
            raise TimeoutError("volume startup timed out")
        line = self.process.stdout.readline()
        if not line or not json.loads(line).get("mounted"):
            self.process.wait(timeout=10)
            self.process = None
            raise RuntimeError(f"mount failed: {line}")
        assert self.call("status")["mounted"]

    def stop(self):
        p = self.process
        if not p:
            return
        if p.poll() is None:
            try:
                self.call("unmount")
            except Exception:
                if p.poll() is None:
                    p.terminate()
        if p.wait(timeout=20):
            raise RuntimeError("mount process exited with an error")
        self.process = None


def test(m, base, cold, drive, is_nas):
    source = os.urandom(9 * MiB + 411)
    (cold / "Media").mkdir()
    (cold / "Media" / "sample.bin").write_bytes(source)
    (cold / "Empty").mkdir()
    (cold / "original.txt").write_bytes(b"original")
    (cold / "Résumé.txt").write_bytes(b"cafe")
    (cold / unicodedata.normalize("NFD","Thé.txt")).write_bytes(b"tea")
    (cold / ".vsfs-upload-hidden").write_bytes(b"hidden")
    if not is_nas:
        (cold / "link").symlink_to("/etc/hosts")
        (cold / "escape").symlink_to(base)
    expected = {"Media", "Empty", "original.txt", "Résumé.txt", "Thé.txt"}
    assert m.call("doctor")["ok"]
    m.start()
    assert os.path.ismount(drive)
    print("MOUNT", drive, flush=True)
    visible = shutil.disk_usage(drive)
    backing = shutil.disk_usage(cold)
    print("CAPACITY", visible, "COLD", backing, flush=True)
    assert abs(visible.total - backing.total) <= MiB, (visible,backing)
    assert abs(visible.free - backing.free) <= 256 * MiB, (visible,backing)
    info = m.call("status")
    assert info["name"] == drive.name
    assert info["coldTotal"] == backing.total and abs(info["coldFree"] - backing.free) <= 256 * MiB
    subprocess.run(["/bin/df","-h",str(drive)],check=True,timeout=10)
    names = {unicodedata.normalize("NFC", p.name) for p in drive.iterdir()}
    assert names == expected, names
    assert (drive / "Empty").is_dir() and not list((drive / "Empty").iterdir())
    f = drive / "Media" / "sample.bin"
    assert f.stat().st_size == len(source)
    assert not (drive / ".vsfs-upload-hidden").exists()
    assert not (drive / "link").exists()
    assert m.call("status")["coldRead"] == 0
    print("PASS  Finder-style enumeration and stat without hydration", flush=True)
    start = time.monotonic()
    def reader(_):
        with f.open("rb") as file:
            return file.read(4096)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert all(x == source[:4096] for x in pool.map(reader, range(12)))
    first = m.call("status")
    print("READ", first, flush=True)
    # The Mac may issue additional adjacent read-ahead requests during
    # parallel opens. Each 512 KiB range should be fetched exactly once.
    assert 1 <= first["fills"] <= 8, first
    assert first["coldRead"] == first["fills"] * (MiB // 2), first
    assert first["cacheBlocks"] == first["fills"], first
    with f.open("rb") as file:
        mapped = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
    with mapped:
        assert mapped[-1337:] == source[-1337:]
        assert mapped[4*MiB-300:4*MiB+256] == source[4*MiB-300:4*MiB+256]
    assert f.read_bytes() == source
    complete = m.call("status")
    assert complete["fills"] >= 3 and complete["coldRead"] == len(source), complete
    print(f"PASS  12 reads, mmap after close, byte equality, {time.monotonic()-start:.3f} s", flush=True)
    with f.open("rb") as held:
        busy = m.call("unmount", success=False)
        assert not busy["ok"] and held.read(1) == source[:1]
    m.stop()
    assert not os.path.ismount(drive)
    assert m.call("status")["cacheBlocks"] == complete["cacheBlocks"]
    m.start()
    t = time.monotonic()
    assert f.read_bytes() == source
    warm = m.call("status")
    assert warm["coldRead"] == 0 and warm["hits"] > 0, warm
    print(f"PASS  busy unmount refused, warm remount with no NAS payload, {time.monotonic()-t:.3f} s", flush=True)
    assert (drive / "Résumé.txt").read_bytes() == b"cafe"
    assert (drive / "Thé.txt").read_bytes() == b"tea"
    assert (drive / unicodedata.normalize("NFD","Thé.txt")).read_bytes() == b"tea"
    try:
        (drive / "original.txt").unlink()
    except OSError:
        pass
    else:
        raise AssertionError("published file deletion should fail")
    (drive / "New").mkdir()
    pending = drive / "New" / "hello.txt"
    with pending.open("xb") as file:
        file.write(b"hello")
        file.flush()
        os.fsync(file.fileno())
    with pending.open("ab") as file:
        file.write(b" world")
    pending.rename(pending.with_name("greeting.txt"))
    pending = pending.with_name("greeting.txt")
    assert pending.read_bytes() == b"hello world"
    (drive / "trash.tmp").write_bytes(b"private")
    (drive / "trash.tmp").unlink()
    (drive / "temp-dir").mkdir()
    (drive / "temp-dir").rmdir()
    local = base / "upload.dat"
    local.write_bytes(source)
    subprocess.run(["/bin/cp", str(local), str(drive / "New" / "copy.dat")], check=True, timeout=20)
    assert (drive / "New" / "copy.dat").read_bytes() == source
    with (drive / "original.txt").open("r+b") as file:
        file.seek(1)
        file.write(b"XX")
    assert (drive / "original.txt").read_bytes() == b"oXXginal"
    assert (cold / "original.txt").read_bytes() == b"original"
    assert not (cold / "New").exists()
    assert m.call("evict")["cacheBytes"] == 0
    m.stop()
    assert len(m.call("pending")) == 4
    m.start()
    assert pending.read_bytes() == b"hello world"
    assert (drive / "original.txt").read_bytes() == b"oXXginal"
    print("PASS  staged create, fsync, append, rename, cp, edit, private delete, restart", flush=True)
    result = m.call("sync")
    assert not result["pending"], result
    assert result["seeded"] >= len(source), result
    assert (cold / "New" / "greeting.txt").read_bytes() == b"hello world"
    assert (cold / "New" / "copy.dat").read_bytes() == source
    assert (cold / "original.txt").read_bytes() == b"oXXginal"
    backups = list(cold.glob(".vsfs-previous-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"original"
    assert not list(cold.glob(".vsfs-lock-*"))
    print("PASS  verified sync, automatic edit, previous-version backup", flush=True)
    m.stop()
    m.start()
    assert (drive / "New" / "copy.dat").read_bytes() == source
    assert m.call("status")["coldRead"] == 0, "synced copy was downloaded a second time"
    print("PASS  published data stayed HOT across remount", flush=True)
    (drive / "original.txt").write_bytes(b"local change")
    (cold / "original.txt").write_bytes(b"other author's change")
    conflict = m.call("sync")
    assert conflict["pulled"] == 1 and conflict["archived"] == 1 and not conflict["pending"], conflict
    assert (drive / "original.txt").read_bytes() == b"other author's change"
    versions = base / "hot" / ".vsfs-mac" / "versions"
    assert any(p.read_bytes() == b"local change" for p in versions.glob("*-original.txt"))
    assert (cold / "original.txt").read_bytes() == b"other author's change"
    assert not list(cold.glob(".vsfs-lock-*"))
    m.stop()
    assert not os.path.ismount(drive)
    print("PASS  conflict preserved both versions, clean unmount", flush=True)
    print("SHA256", hashlib.sha256(source).hexdigest(), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--nas", type=Path, help="create and remove a unique fixture inside this mounted NAS folder")
    args = parser.parse_args()
    exe = args.executable.resolve(strict=True)
    base = Path(tempfile.mkdtemp(prefix="vsfs-test-", dir="/private/tmp"))
    drive = base / "Media Library"
    if args.nas:
        nas = args.nas.resolve(strict=True)
        if not nas.is_dir() or nas.stat().st_dev == base.stat().st_dev:
            raise SystemExit("A dedicated mounted NAS path is required")
    cold = Path(tempfile.mkdtemp(prefix=".vsfs-test-", dir=args.nas or base))
    print("FIXTURE", cold, flush=True)
    cfg = base / "config.json"
    cfg.write_text(json.dumps(dict(schemaVersion=1, hotPath=str(base / "hot"), coldPath=str(cold),
                                   mountPath=str(drive), cacheMiB=24, reserveMiB=128, retentionDays=30,
                                   allowLocalCold=not bool(args.nas), hidden=True, syncDelaySeconds=120)))
    m = Mount(exe, cfg)
    try:
        test(m,base,cold,drive,bool(args.nas))
    finally:
        m.stop()
        if os.path.ismount(drive):
            raise RuntimeError(f"Drive still mounted. Keeping test data in {base}")
        if args.nas:
            shutil.rmtree(cold)
        shutil.rmtree(base)
        print("CLEANED", cold, flush=True)


if __name__ == "__main__":
    main()

