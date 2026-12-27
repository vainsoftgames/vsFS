#!/usr/bin/env python3
"""Verify Finder's rendered image, NAS isolation and read-only mount branding."""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from mounted import Mount


def must_fail(call):
    try:
        call()
    except OSError:
        return
    raise AssertionError("Drive icon should be read-only")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--smb", type=Path)
    args = parser.parse_args()
    exe = args.executable.resolve(strict=True)
    asset = exe.parents[1] / "Resources" / "vsFS.icns"
    data = asset.read_bytes()
    assert data[:4] == b"icns"
    root = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="vsfs-brand-"))
    cold = Path(tempfile.mkdtemp(dir=args.smb or root, prefix=".vsfs-icon-"))
    drive = root / ("vsFS Test " + root.name[-5:])
    cfg = root / "settings.json"
    cfg.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "coldPath": str(cold),
                "hotPath": str(root / "hot"),
                "mountPath": str(drive),
                "cacheMiB": 32,
                "reserveMiB": 128,
                "expirationSeconds": 3600,
                "syncDelaySeconds": 15,
                "allowLocalCold": not bool(args.smb),
                "hidden": False,
            }
        )
    )
    mount = Mount(exe, cfg)
    icon = drive / ".VolumeIcon.icns"
    marker = b"pre-existing NAS metadata"
    try:
        check = root / "check"
        subprocess.run(
            [
                "xcrun",
                "swiftc",
                "-module-cache-path",
                root / "modules",
                Path(__file__).with_name("IconCheck.swift"),
                "-o",
                check,
            ],
            check=True,
        )
        (cold / "folder").mkdir()
        if not args.smb:
            (cold / ".VolumeIcon.icns").write_bytes(marker)
            (cold / "folder" / ".VolumeIcon.icns").write_bytes(marker)
        for attempt in range(2):
            mount.start()
            assert icon.read_bytes() == data
            assert (drive / ".volumeicon.icns").read_bytes() == data
            assert not (drive / "folder" / icon.name).exists()
            assert icon.stat().st_mode & 0o222 == 0
            must_fail(lambda: icon.write_bytes(b"no"))
            must_fail(icon.unlink)
            must_fail(lambda: icon.rename(drive / "new.icns"))
            must_fail(lambda: icon.chmod(0o600))
            assert icon.read_bytes() == data
            info = subprocess.check_output(["/usr/bin/xattr", "-px", "com.apple.FinderInfo", drive])
            flags = bytes.fromhex(info.decode())
            assert flags[8] & 4
            if not attempt:
                flags = flags[:9] + bytes([flags[9] | 2]) + flags[10:]
                subprocess.run(
                    ["/usr/bin/xattr", "-wx", "com.apple.FinderInfo", flags.hex(), drive], check=True
                )
            else:
                assert flags[9] & 2, "Unrelated Finder flag lost"
            subprocess.run([check, drive, asset], check=True, timeout=30)
            assert not mount.call("pending")
            assert mount.call("sync")["published"] == 0
            status = mount.call("status")
            assert status["coldRead"] == status["uploaded"] == status["cacheBlocks"] == 0
            mount.stop()
            assert not icon.exists() and not list(drive.iterdir())
            assert not (cold / "._.").exists()
            if args.smb:
                assert {p.name for p in cold.iterdir()} == {"folder"}
            else:
                assert (cold / icon.name).read_bytes() == (cold / "folder" / icon.name).read_bytes() == marker
        print("PASS  Finder artwork, remount, preserved flags, immutable icon, no HOT cache or COLD writes")
    finally:
        mount.stop()
        assert not drive.is_mount() and not cold.is_mount()
        if args.smb:
            shutil.rmtree(cold)
        shutil.rmtree(root)


if __name__ == "__main__":
    main()
