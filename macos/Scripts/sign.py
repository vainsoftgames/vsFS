#!/usr/bin/env python3
"""Sign the local development build using an installed Apple identity.

No private keys leave Keychain. Select the certificate by its public
fingerprint in the supplied provisioning profile, never by a person's name.
"""
import datetime
import hashlib
import json
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile


def run(*args):
    return subprocess.check_output([str(x) for x in args])


def main():
    app, profile = (Path(p).resolve(strict=True) for p in sys.argv[1:])
    bundle = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())["CFBundleIdentifier"]
    data = plistlib.loads(run("/usr/bin/security", "cms", "-D", "-i", profile))
    team = data["TeamIdentifier"][0]
    if data["ExpirationDate"] <= datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None):
        raise SystemExit("Renew the expired Mac development profile.")
    entitlements = {
        "com.apple.application-identifier": team + "." + bundle,
        "com.apple.developer.team-identifier": team,
    }
    if "OSX" not in data["Platform"] or any(data["Entitlements"].get(k) != v for k,v in entitlements.items()):
        raise SystemExit("The Mac development profile does not match the vsFS bundle.")
    hw = json.loads(run("/usr/sbin/system_profiler","SPHardwareDataType","-json"))["SPHardwareDataType"][0]
    devices = data.get("ProvisionedDevices", [])
    if not data.get("ProvisionsAllDevices",False) and not any(hw.get(k) in devices for k in ("provisioning_UDID","platform_UUID")):
        raise SystemExit("This Mac is not registered in the development profile.")
    installed = run("/usr/bin/security","find-identity","-v","-p","codesigning").decode()
    dev_ids = set(re.findall(r'([0-9A-F]{40}) "Apple Development:',installed))
    matches = [hashlib.sha1(c).hexdigest().upper() for c in data["DeveloperCertificates"]]
    identity = next((key for key in matches if key in dev_ids),None)
    if not identity:
        raise SystemExit("The Apple Development identity in this profile is unavailable in Keychain.")
    peer = app / "Contents" / "Frameworks" / "libvsfspeer.dylib"
    if peer.is_file():
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", identity, "--timestamp=none",
                        "--options", "runtime", str(peer)], check=True)
    shutil.copyfile(profile,app / "Contents" / "embedded.provisionprofile")
    with tempfile.TemporaryDirectory() as d:
        file = Path(d) / "entitlements.plist"
        file.write_bytes(plistlib.dumps(entitlements))
        subprocess.run(["/usr/bin/codesign","--force","--sign",identity,"--timestamp=none",
                        "--options","runtime","--entitlements",str(file),str(app)],check=True)
    print("Signed",bundle,"with",data["Name"])


if __name__ == "__main__":
    main()

