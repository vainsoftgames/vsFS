#!/usr/bin/env python3
"""Check the mount helper's AppleScript syntax and quoting without elevating."""
import os
from pathlib import Path
import subprocess
import tempfile


def check():
    source = (Path(__file__).resolve().parent.parent / "Sources" / "NFS41.cpp").read_text()
    shell = source.split('R"SH(', 1)[1].split(')SH"', 1)[0]
    script = source.split('R"OSA(', 1)[1].split(')OSA"', 1)[0]
    with tempfile.TemporaryDirectory(dir="/private/tmp") as work:
        subprocess.run(["/bin/sh", "-n", "-c", shell], check=True)
        subprocess.run(["/usr/bin/osacompile", "-o", work + "/mount.scpt", "-e", script], check=True)
        # Never run the privileged helper in a build or automated test.
        demo = script.replace("with administrator privileges with prompt msg", "")
        assert "administrator privileges" not in demo
        label = "192.0.2.1:/Music & Film/O'Brien/$(name) " + '"show"'
        args = ["tcp,resvport,ro", label, str(os.getuid())]
        echo = 'printf "%s|%s|%s" "$1" "$2" "$3"'
        result = subprocess.run(["/usr/bin/osascript", "-e", demo, echo, *args],
                                check=True, capture_output=True, text=True, timeout=15)
        assert result.stdout.rstrip("\r\n") == "|".join(args), result.stdout
    print("PASS  reserved-port helper syntax and literal argument handling without administrator access")


if __name__ == "__main__":
    check()

