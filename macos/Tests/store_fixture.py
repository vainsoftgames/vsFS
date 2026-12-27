#!/usr/bin/env python3
"""Create two disposable ad-hoc test apps and a fresh BSDIFF40 test patch."""

import bz2
import plistlib
import struct
import subprocess
import sys
import zipfile
from pathlib import Path


def build(base, version):
    folder = base / version
    app = folder / "vsFS.app"
    root = app / "Contents"
    (root / "MacOS").mkdir(parents=True)
    (root / "Resources").mkdir()
    (root / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "io.vainsoft.vsfs",
                "CFBundleExecutable": "vsFS",
                "CFBundleName": "vsFS",
                "CFBundleShortVersionString": version,
                "CFBundleVersion": "1",
                "CFBundlePackageType": "APPL",
                "LSMinimumSystemVersion": "14.0",
            }
        )
    )
    # An intentionally compressible resource makes a self-contained delta
    # smaller than our archive without needing a bsdiff build dependency.
    (root / "Resources/data").write_bytes(b"vsFS" * 8192)
    subprocess.run(
        ["xcrun", "clang", "-x", "c", "-", "-o", root / "MacOS/vsFS"],
        input=b"int main(void) { return 0; }\n",
        check=True,
    )
    subprocess.run(["codesign", "-s", "-", "--force", app], check=True)
    with zipfile.ZipFile(base / f"{version}.zip", "x") as zip_file:
        for item in app.rglob("*"):
            if item.is_file():
                zip_file.write(item, item.relative_to(folder))


def patch(target):
    data = target.read_bytes()
    control = bz2.compress(struct.pack("<QQQ", 0, len(data), 0))
    diff = bz2.compress(b"")
    body = struct.pack("<8sQQQ", b"BSDIFF40", len(control), len(diff), len(data))
    return body + control + diff + bz2.compress(data)


if __name__ == "__main__":
    path = Path(sys.argv[1])
    if len(sys.argv) == 2:
        for version in ["3.0.9", "3.0.10"]:
            build(path, version)
    else:
        Path(sys.argv[2]).write_bytes(patch(path))
