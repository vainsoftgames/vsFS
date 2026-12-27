#!/usr/bin/env python3
"""Round-trip portable links through the real vsFS client. No browser needed."""

import argparse
import importlib.util
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

from mounted import Mount


def windows_codec():
    """Load the real Windows name codec without importing its Win32 filesystem driver."""
    path = Path(__file__).resolve().parents[2] / "vsfs_links.py"
    spec = importlib.util.spec_from_file_location("vsfs_links", path)
    codec = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"vsfs_sync": SimpleNamespace(create=None, kernel=None)}):
        spec.loader.exec_module(codec)
    return codec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--windows-codec", action="store_true", help="Compare the shared Windows parser")
    args = parser.parse_args()
    windows = windows_codec() if args.windows_codec else None
    exe = args.executable.resolve(strict=True)
    info = plistlib.loads((exe.parents[1] / "Info.plist").read_bytes())
    assert ["vsfs"] in [i["CFBundleURLSchemes"] for i in info["CFBundleURLTypes"]]
    assert any(x["NSMessage"] == "copyVSFSLink" for x in info["NSServices"])
    base = Path(tempfile.mkdtemp(prefix="vsfs-links-", dir="/private/tmp"))
    drive = base / "Café Files #2"
    cfg = base / "profile.json"
    share = base / "cold"
    share.mkdir()
    nested = share / "My Projects"
    nested.mkdir()
    visible = [
        "video #2.mov", "budget+20%.txt", "Notes?.txt", "💡 ideas.md",
        "Résumé.txt", "%2F.txt", "A@B+8.txt",
    ]
    for item in visible:
        (nested / item).write_bytes(os.urandom(97))
    (nested / "escape").symlink_to(base)
    cfg.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "hotPath": str(base / "hot"),
                "coldPath": str(share),
                "mountPath": str(drive),
                "cacheMiB": 24,
                "reserveMiB": 128,
                "retentionDays": 30,
                "allowLocalCold": True,
                "hidden": True,
            }
        )
    )
    mount = Mount(exe, cfg)

    def call(*args, ok=True):
        p = subprocess.run(
            [exe, "--config", cfg, *args], capture_output=True, text=True, timeout=20, check=False
        )
        assert (p.returncode == 0) == ok, (args, p.stdout, p.stderr)
        return unicodedata.normalize("NFC", p.stdout.rstrip("\n"))

    try:
        label = "vsfs://" + quote(drive.name) + "/"
        assert call("link") == label
        if windows:
            assert windows.encode(unicodedata.normalize("NFD", drive.name)) == label
            assert windows.parse(label) == (drive.name, ())
        call("resolve", label, ok=False)
        for enabled in ["on", "off"]:
            call("mount-on-startup", enabled)
            assert json.loads(cfg.read_text())["mountOnStartup"] == (enabled == "on")
        mount.start()
        assert call("resolve", label) == str(drive)
        assert call("resolve", label[:-1]) == str(drive)
        assert call("resolve", label.lower()) == str(drive)
        assert call("resolve", label + "My%20Projects/") == str(drive / nested.name)
        for item in visible:
            path = nested.name + "/" + item
            value = call("link", path)
            assert value == label + quote(path)
            assert call("resolve", value) == str(drive / path)
            if windows and "?" not in item:  # Question marks are valid only in the Mac fixture.
                parts = (nested.name, item)
                assert windows.parse(value) == (drive.name, parts)
                encoded = windows.encode(drive.name, parts)
                assert encoded == value
                assert call("resolve", encoded.replace("%2B", "+")) == str(drive / path)
        for bad in ["..", "a/../b", "a//b", "/", "/tmp", "a:b", "C:\\Data", ".vsfs-mac/index.sqlite", "._."]:
            call("link", bad, ok=False)
        for bad in [
            "file:///etc/hosts",
            "vsfs://unknown/",
            "vsfs:///tmp",
            "vsfs://user@drive/",
            "vsfs://host:8080/",
            "vsfs://%2F/",
            "vsfs://./",
            "vsfs://../",
            "vsfs://user@" + label[7:],
            label[:-1] + ":123/",
            label + "?",
            label + "#",
            label + "/",
            label + ".vsfs-mac/index.sqlite",
            label + "My%20Projects/escape",
            label + "My%20Projects/..",
            label + "%2e%2e",
            label + "%2fprivate",
            label + "%00",
            label + "%zz",
            label + "%5c",
            label + ".VolumeIcon.icns",
            label + "unknown.txt",
        ]:
            call("resolve", bad, ok=False)
        if windows:
            for part in [
                "%00", "%FF", "%zz", "%2e%2e", "%2F", "%5c", "%3a", "a//b", "#", "?", "._top",
                ".DS_Store", ".VolumeIcon.icns", ".VSFS-private/abc", ".vsfs-mac/index.sqlite",
            ]:
                bad = label + part
                try:
                    windows.parse(bad)
                except ValueError:
                    pass
                else:
                    raise AssertionError("Windows accepted an unsafe link")
                call("resolve", bad, ok=False)
            print("PASS  Windows codec and mounted Mac links in both directions, shared rejection cases")
        status = mount.call("status")
        assert status["coldRead"] == status["uploaded"] == status["pendingBytes"] == 0
        mount.stop()
        call("resolve", label, ok=False)
        print(
            "PASS  volume, mixed case, nested names, escaping, metadata-only lookup, eject and unsafe links"
        )
    finally:
        mount.stop()
        if drive.is_mount():
            raise RuntimeError("Keeping mounted test volume")
        shutil.rmtree(base)


if __name__ == "__main__":
    main()
