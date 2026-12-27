#!/usr/bin/env python3
"""Run the compiled update fixture as focus/URL relays. No user profile, drives or tray."""
import plistlib
from pathlib import Path
import shutil
import subprocess as sp
import time
import sys
import tempfile


def run(binary, root):
    bundle = root/"SessionProbe.app"
    exe = bundle/"Contents/MacOS/SessionProbe"
    exe.parent.mkdir(parents=True)
    shutil.copy2(binary, exe)
    (bundle/"Contents/Info.plist").write_bytes(plistlib.dumps(dict(
        CFBundleIdentifier="io.vainsoft.vsfs.session-tests", CFBundleName="SessionProbe",
        CFBundleExecutable="SessionProbe", CFBundlePackageType="APPL", LSUIElement=True)))
    sp.run(["/usr/bin/codesign", "-s", "-", "--force", str(bundle)], check=True)
    record = root/"events"
    def events():
        return record.read_text().splitlines() if record.exists() else []
    def wait_for(count):
        deadline = time.monotonic() + 9
        while len(events()) < count and time.monotonic() < deadline:
            time.sleep(.04)
        assert len(events()) == count, events()
    procs = []
    def launch(*args):
        proc = sp.Popen([str(exe), *args], stdin=sp.DEVNULL)
        procs.append(proc)
        return proc
    try:
        burst = [launch() for _ in range(8)]
        wait_for(len(burst))
        assert events() == ["owner"] + ["focus"]*7, events()
        time.sleep(.2)
        primary, = [proc for proc in burst if proc.poll() is None]
        assert all(p is primary or p.wait(timeout=3)==0 for p in burst)
        url = "vsfs://Media/Clips/Day%201.mov"
        sp.run(["/usr/bin/open", "-gn", "-a", str(bundle), url], check=True, timeout=6)
        wait_for(9)
        assert events()[-1] == url, events()
        assert launch("restore").wait(timeout=6) == 0
        wait_for(10)
        assert events()[-1] == "focus"
        primary.terminate()
        primary.wait(timeout=4)
        gate = launch("update")
        wait_for(11)
        assert events()[-1] == "updating"
        assert launch().wait(timeout=4) == 16
        fresh = launch("restore")
        wait_for(12)
        assert events()[-1] == "owner" and fresh.poll() is None
        gate.terminate()
        gate.wait(timeout=4)
        assert launch().wait(timeout=5) == 0
        wait_for(13)
        assert events()[-1] == "focus"
        print("PASS  eight simultaneous launches, focus, forced URL delivery, restart, update gap and restore")
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="vsfs-session-", dir="/private/tmp") as folder:
        run(Path(sys.argv[1]).resolve(strict=True), Path(folder))
