#!/usr/bin/env python3
"""Paired native and vsFS tests on two mounts of the same NAS folder.

Use mounted SMB and NFS 4.1 paths, with write access from both. This script
does not mount a new NAS share or change a saved profile. Each pair uses
unique random data and independent, temporary vsFS volumes and HOT roots.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import statistics
import subprocess
import tempfile
import time

from mounted import Mount, MiB


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args):
    return subprocess.check_output(args, text=True, timeout=20, stderr=subprocess.STDOUT)


def mountpoint(folder):
    while not folder.is_mount() and folder.parent != folder:
        folder = folder.parent
    return folder


def verify(paths, server):
    smb, nfs = (mountpoint(paths[k]) for k in ["SMB", "NFS"])
    check(smb != nfs and smb != Path("/") and nfs != Path("/"), "Need separate NAS mounts")
    peer = command("/usr/bin/smbutil", "multichannel", "-m", str(smb))
    line = next((o for o in peer.splitlines() if server in o.split() and "session active" in o), "")
    check(line, "No active SMB session with the specified server")
    report = command("/usr/bin/smbutil", "statshares", "-m", str(smb))
    version = re.search(r"SMB_VERSION\s+(\S+)", report)[1]
    route = command("/sbin/route", "-n", "get", server)
    device = re.search(r"interface:\s+(\S+)", route)[1]
    check(device in line.split() and "wifi" in line.lower(), "SMB and NFS must use the Wi-Fi interface")
    mounts = command("/usr/bin/nfsstat", "-m")
    at = str(nfs) + " from " + server + ":"
    check(at in mounts, "NFS mount is not on the same NAS")
    options = mounts.split(at, 1)[1].split("Current mount parameters:", 1)[1].split("NFS parameters:", 1)[1]
    options = options.splitlines()[0].strip().split(",")
    check("vers=4.1" in options and "tcp" in options, "Expected native NFS 4.1 over TCP")
    return {"smbVersion": version, "wifi": device,
            "nfsOptions": [s for s in options if s.startswith(
                ("vers=", "tcp", "rsize=", "wsize=", "readahead=", "sec=", "resvport"))]}


def traffic(iface):
    # Sample outside the timed portion. Wi-Fi bytes include other applications.
    lines = command("/usr/sbin/netstat", "-ibn", "-I", iface).splitlines()
    cells = next(l.split() for l in lines if "<Link#" in l)
    return int(cells[6]), int(cells[9])


def counts(proto, smb):
    if proto == "NFS":
        raw = json.loads(command("/usr/bin/nfsstat", "-c", "-4", "-f", "JSON"))
        ops = raw["Client Info"]["NFSv4 Operation Counts"]
        return {"nfsReadRPCs": ops["Read"], "nfsWriteRPCs": ops["Write"]}
    raw = command("/usr/bin/smbutil", "multichannel", "-m", str(smb))
    return {"smb" + k: int(re.search(r"Total " + k + r" Bytes:\s*(\d+)", raw)[1]) for k in ["RX","TX"]}


def create(file, data, replace=False):
    with file.open("wb" if replace else "xb", buffering=0) as out:
        view = memoryview(data)
        pos = 0
        while pos < len(view):
            n = out.write(view[pos:pos+MiB])
            check(n > 0, "Unexpected short write")
            pos += n
        os.fsync(out.fileno())


def digest(file):
    d = hashlib.sha256()
    with file.open("rb", buffering=0) as inp:
        while chunk := inp.read(MiB):
            d.update(chunk)
    return d.digest()


def matching(file, expected):
    # A second client may retain a directory entry briefly after a rename.
    end = time.monotonic() + 6
    while True:
        try:
            if digest(file) == expected:
                return
        except FileNotFoundError:
            pass
        check(time.monotonic() < end, f"Cross-protocol verification failed for {file.name}")
        time.sleep(0.25)


def save(report, data):
    tmp = report.with_suffix(".writing")
    with tmp.open("x") as output:
        json.dump(data, output, indent=2)
        output.write("\n")
    tmp.replace(report)


def remove_pair(roots, marker, matched):
    """Keep the marker until all children have gone, including on access errors."""
    for proto in (["SMB", "NFS"] if matched else ["SMB"]):
        root = roots[proto]
        check(not root.is_symlink() and not root.is_mount(), f"Unexpected test root {root}")
        identity = root / "identity"
        check(not identity.is_symlink() and identity.read_bytes() == marker,
              f"Test identity changed, retaining {root}")
        try:
            for name in ("SMB", "NFS"):
                child = root / name
                if child.exists():
                    check(not child.is_mount() and not child.is_symlink(), f"Unexpected folder {child}")
                    shutil.rmtree(child)
        except PermissionError:
            if proto == "SMB" and matched:
                continue
            raise
        break
    # Remove the marker and root through the view that created them.
    (roots["SMB"] / "identity").unlink()
    roots["SMB"].rmdir()


def paired(exe, paths, info, idx, size, first, data, report, edit_size):
    order = [first, "NFS" if first == "SMB" else "SMB"]
    peer = {"SMB": "NFS", "NFS": "SMB"}
    smbpoint = mountpoint(paths["SMB"])
    iface = info["wifi"]
    rand = secrets.token_hex(12)
    parent = ".vsfs-pair-" + rand
    roots = {k: path / parent for k, path in paths.items()}
    workspace = Path(tempfile.mkdtemp(prefix="vsfs-pair-", dir="/private/tmp"))
    case = dict(round=idx, first=first, startedUTC=datetime.now(timezone.utc).isoformat(), SMB={}, NFS={})
    print("PAIR", idx, "order", order, parent, flush=True)
    marker = secrets.token_bytes(24)
    created = marked = matched = False
    try:
        check(workspace.stat().st_dev not in [p.stat().st_dev for p in paths.values()], "COLD must be remote")
        roots["SMB"].mkdir()
        created = True
        create(roots["SMB"] / "identity", marker)
        marked = True
        matching(roots["NFS"] / "identity", hashlib.sha256(marker).digest())
        check((roots["NFS"] / "identity").read_bytes() == marker, "The test mounts do not match")
        matched = True
        for key in order:
            # The selected share was provisioned over SMB. Its group access
            # permits either protocol to put private files in these folders.
            (roots["SMB"] / key).mkdir()
            (roots["SMB"] / key / "files").mkdir()

        def timed(key, name, work, length=0, mount=None):
            status = mount.call("status") if mount else None
            counters = counts(key, smbpoint)
            rx0, tx0 = traffic(iface)
            start = time.perf_counter()
            value = work()
            seconds = time.perf_counter() - start
            rx1, tx1 = traffic(iface)
            after = counts(key, smbpoint)
            entry = dict(ms=round(seconds * 1000, 3), wifiRX=rx1 - rx0, wifiTX=tx1 - tx0,
                         **{k: after[k] - v for k, v in counters.items()})
            if length:
                entry["MiBps"] = round(length / (MiB * seconds), 3)
            if mount:
                end = mount.call("status")
                for k in ["coldRead", "hotRead", "uploaded", "seeded", "fills"]:
                    entry[k] = end[k] - status[k]
            case[key][name] = entry
            print(f'  {key:3s} {name:<19} {entry["ms"]:9.2f} ms',
                  f'{entry["MiBps"]:7.2f} MiB/s' if length else "",
                  f'RX {entry["wifiRX"]/MiB:.2f} TX {entry["wifiTX"]/MiB:.2f}', flush=True)
            return value

        payload = os.urandom(size * MiB)
        check_hash = hashlib.sha256(payload).digest()
        tiny = {f"tiny{i:02d}": payload[i*4096:(i+1)*4096] for i in range(24)}
        edit_bytes = edit_size * MiB
        old = payload[:edit_bytes]
        edit = payload[edit_bytes:2 * edit_bytes]
        upload = payload[:2 * edit_bytes]
        offsets = [i * 4 * MiB + 256 * 1024 for i in range(size // 4)]
        random.Random(321 + idx).shuffle(offsets)
        offsets = offsets[:12]
        # Write via the other protocol to avoid a macOS write-cache hit
        # when measuring reads. One matching random byte stream per pair.
        for key in order:
            target = roots[key] / peer[key]
            timed(key, "nativeWrite", lambda: create(target / "native", payload), len(payload))
            check(case[key]["nativeWrite"]["wifiTX"] >= len(payload), "Unexpectedly low Wi-Fi write count")
        for key in order:
            target = roots[key] / peer[key]
            create(target / "stream", payload)
            create(target / "seek", payload[:(max(offsets)//(4*MiB)+1)*4*MiB])
            create(target / "replace", old)
            for n, b in tiny.items():
                create(target / "files" / n, b)
        for key in order:
            source = roots[key] / key
            value = timed(key, "nativeRead", lambda: digest(source / "native"), len(payload))
            check(value == check_hash, "Native transfer digest mismatch")
            check(case[key]["nativeRead"]["wifiRX"] >= len(payload), "Possible native read cache hit")

        for key in order:
            source = roots[key] / key
            other = roots[peer[key]] / key
            drive = workspace / ("Trial " + key)
            cfg = workspace / (key + ".json")
            cfg.write_text(json.dumps(dict(schemaVersion=1, hotPath=str(workspace / ("hot-" + key)),
                coldPath=str(source), mountPath=str(drive), cacheMiB=size*3 + 128,
                reserveMiB=512, expirationSeconds=3600, syncDelaySeconds=3600,
                allowLocalCold=False, hidden=True)))
            m = Mount(exe, cfg)
            try:
                m.start()

                def read_stream(label):
                    result = timed(key, label, lambda: digest(drive / "stream"), len(payload), m)
                    check(result == check_hash, "Mounted stream digest mismatch")

                read_stream("coldRead")
                check(case[key]["coldRead"]["coldRead"] == len(payload), "Wrong first read byte count")
                check(case[key]["coldRead"]["wifiRX"] >= len(payload), "Possible COLD read cache hit")

                def seeks():
                    with (drive / "seek").open("rb", buffering=0) as f:
                        for off in offsets:
                            check(os.pread(f.fileno(), 4096, off) == payload[off:off+4096], "Bad seek")

                timed(key, "random12", seeks, mount=m)

                def catalog():
                    folder = drive / "files"
                    names = list(folder.iterdir())
                    check(set(p.name for p in names) == set(tiny), "Listing mismatch")
                    for path in names:
                        check(path.stat().st_size == 4096, "Size mismatch")

                timed(key, "listStat24", catalog, mount=m)

                def opens():
                    for n, b in tiny.items():
                        check((drive / "files" / n).read_bytes() == b, "Small file mismatch")

                timed(key, "open24", opens, mount=m)
                m.stop()
                m.start()
                read_stream("warmRead")
                check(case[key]["warmRead"]["coldRead"] == 0, "Unexpected refetch after remount")

                case[key]["visibleToPeer"] = {}

                def verify_saved(path, expected, label):
                    matching(path, expected)
                    try:
                        matching(other / path.name, expected)
                        case[key]["visibleToPeer"][label] = True
                    except PermissionError:
                        case[key]["visibleToPeer"][label] = False
                        print("  Peer denied read:", peer[key], label, flush=True)

                def publish(label, name, content, replace):
                    timed(key, label + "Stage", lambda: create(drive / name, content, replace), len(content), m)
                    check(not m.call("status")["conflicts"], "Staging conflict")
                    r = timed(key, label + "Sync", lambda: m.call("sync", timeout=240), len(content), m)
                    check(not r["pending"] and not r["conflicts"] and not r["pulled"], "Sync did not publish")
                    check(case[key][label + "Sync"]["uploaded"] == len(content), "Unexpected upload count")
                    verify_saved(source / name, hashlib.sha256(content).digest(), label)

                publish("new", "published", upload, False)
                publish("edit", "replace", edit, True)
                backups = list(source.glob(".vsfs-previous-*"))
                check(len(backups) == 1, "Missing previous version")
                verify_saved(backups[0], hashlib.sha256(old).digest(), "backup")
                case[key]["verified"] = True
            finally:
                m.stop()
                check(not drive.is_mount(), "Trial still mounted")
        data["pairs"].append(case)
        save(report, data)
        print("VERIFIED PAIR", idx, flush=True)
    finally:
        if any(p.is_mount() for p in workspace.iterdir()):
            raise RuntimeError(f"Busy trial, retaining {workspace}")
        shutil.rmtree(workspace)
        if marked:
            remove_pair(roots, marker, matched)
            print("CLEANED", parent, flush=True)
        elif created:
            roots["SMB"].rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--smb", required=True, type=Path)
    parser.add_argument("--nfs", required=True, type=Path)
    parser.add_argument("--server", required=True)
    parser.add_argument("--size-mib", default=96, type=int, choices=[64, 96, 128, 256])
    parser.add_argument("--edit-mib", default=16, type=int, choices=[16, 32, 64, 128],
                        help="Replacement size in MiB. The new file is twice this size.")
    parser.add_argument("--pairs", default=6, type=int, choices=range(1, 13))
    parser.add_argument("--first", default="SMB", choices=["SMB", "NFS"])
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    check(2 * args.edit_mib <= args.size_mib, "Choose a stream at least twice the edit size")
    exe = args.executable.resolve(strict=True)
    report = args.report.absolute()
    check(not report.exists() and not report.with_suffix(".writing").exists(), "Use a fresh report path")
    paths = dict(SMB=args.smb.resolve(strict=True), NFS=args.nfs.resolve(strict=True))
    info = verify(paths, args.server)
    print("TRANSPORTS", info, flush=True)
    data = dict(connection=info, sizeMiB=args.size_mib, editMiB=args.edit_mib,
                newMiB=2 * args.edit_mib, pairs=[])
    for idx in range(1, args.pairs + 1):
        first = args.first if idx % 2 else ("NFS" if args.first == "SMB" else "SMB")
        paired(exe, paths, info, idx, args.size_mib, first, data, report, args.edit_mib)
    for k in ("SMB", "NFS"):
        times = {test: round(statistics.median(p[k][test]["ms"] for p in data["pairs"]), 2)
                 for test in data["pairs"][0][k] if test not in ("verified", "visibleToPeer")}
        print("MEDIANS (ms)", k, times, flush=True)


if __name__ == "__main__":
    main()
