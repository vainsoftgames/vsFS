#!/usr/bin/env python3
"""Compare vsFS builds on SMB after mixed reads, remount, staging and verified publication."""

import argparse
import fcntl
import hashlib
import json
import os
import plistlib
import random
import re
import secrets
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from mounted import MiB, Mount
from staging import counters
from transports import (
    check,
    command,
    counts,
    create,
    digest,
    matching,
    mountpoint,
    save,
    traffic,
)


def prepare(file, data):
    with file.open("xb", buffering=0) as f:
        fcntl.fcntl(f, fcntl.F_NOCACHE, 1)
        view = memoryview(data)
        for pos in range(0, len(view), MiB):
            check(f.write(view[pos : pos + MiB]) == MiB, "Short prefill")
        os.fsync(f.fileno())


def binary_info(exe):
    plist = exe.parent.parent / "Info.plist"
    info = plistlib.loads(plist.read_bytes()) if plist.is_file() else {}
    return {
        "version": info.get("CFBundleShortVersionString"),
        "build": info.get("CFBundleVersion"),
        "sha256": digest(exe).hex(),
    }


def mount_info(drive):
    report = command("/usr/bin/nfsstat", "-m")
    text = report.split(str(drive) + " from ", 1)[1].split("Current mount parameters:", 1)[1]
    flags = text.split("NFS parameters:", 1)[1].splitlines()[0].strip().split(",")
    return [v for v in flags if v.startswith(("vers=", "rsize=", "wsize=", "readahead="))]


def socket_pool():
    # System-wide allocations, not the number in use by vsFS. Sample
    # separately from the timed path only when the save is already slow.
    raw = command("/usr/sbin/netstat", "-m")
    m = re.search(r"(\d+)/(\d+) mbuf 16KB clusters in use", raw)
    return {"active": int(m[1]), "allocated": int(m[2])} if m else {}


def details(mount, dest, content, replace):
    phase = "open"
    ended = threading.Event()
    events = []

    def watch():
        while not ended.wait(0.85):
            now = time.monotonic()
            event = {"phase": phase, "elapsedMs": round(1000 * (now - start), 3)}
            try:
                event["pool16K"] = socket_pool()
                current = counters()
                event["rpcDelta"] = {k: current[k] - v for k, v in before.items()}
            except (
                OSError,
                ValueError,
                RuntimeError,
                IndexError,
                KeyError,
                subprocess.SubprocessError,
            ) as exc:
                event["diagnostics"] = type(exc).__name__
            try:
                status = mount.call("status", timeout=1)
                event.update(pending=status["pendingBytes"], staged=status["staged"])
            except (
                OSError,
                ValueError,
                RuntimeError,
                IndexError,
                KeyError,
                subprocess.SubprocessError,
            ) as exc:
                event["state"] = type(exc).__name__
            events.append(event)
            print("DELAY", event, flush=True)

    before = counters()
    monitor = threading.Thread(target=watch, daemon=True)
    start = time.monotonic()
    monitor.start()
    waits = []
    try:
        with dest.open("wb" if replace else "xb", buffering=0) as f:
            opened = last = time.monotonic()
            view = memoryview(content)
            for pos in range(0, len(content), MiB):
                phase = "write " + str(1 + pos // MiB)
                check(f.write(view[pos : pos + MiB]) == MiB, "Short write")
                at = time.monotonic()
                waits.append(1000 * (at - last))
                last = at
            phase = "fsync"
            os.fsync(f.fileno())
            flushed = time.monotonic()
            phase = "close"
        end = time.monotonic()
    finally:
        ended.set()
        monitor.join()
    after = counters()

    def ms(t):
        return round(t * 1000, 3)

    return {
        "ms": ms(end - start),
        "openMs": ms(opened - start),
        "writeMs": ms(last - opened),
        "fsyncMs": ms(flushed - last),
        "closeMs": ms(end - flushed),
        "slowestWriteMs": round(max(waits), 3),
        "slowestWriteMiB": waits.index(max(waits)) + 1,
        "rpc": {k: after[k] - v for k, v in before.items()},
        "events": events,
    }


def one(exe, folder, iface, round_no, size, edit_size, payload, results, stage_only, repeats):
    point = mountpoint(folder)
    base = Path(tempfile.mkdtemp(prefix="vsfs-hot-run-", dir="/private/tmp"))
    cold = folder / (".vsfs-hot-" + secrets.token_hex(12))
    drive = base / "Trial SMB"
    cfg = base / "trial.json"
    cfg.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "hotPath": str(base / "hot"),
                "coldPath": str(cold),
                "mountPath": str(drive),
                "cacheMiB": size * 3 + 128,
                "reserveMiB": 512,
                "expirationSeconds": 3600,
                "syncDelaySeconds": 3600,
                "allowLocalCold": False,
                "hidden": True,
            }
        )
    )
    mount = Mount(exe, cfg)
    marker = secrets.token_bytes(24)
    owned = False

    def snapshot():
        status = mount.call("status")
        stats = counts("SMB", point)
        rx, tx = traffic(iface)
        return {
            **stats,
            "wifiRX": rx,
            "wifiTX": tx,
            **{k: status[k] for k in ("coldRead", "hotRead", "uploaded", "seeded", "fills", "staged")},
        }

    def timed(name, func, length=0, staging=False):
        start = snapshot()
        now = time.monotonic()
        result = func()
        seconds = time.monotonic() - now
        final = snapshot()
        entry = {k: final[k] - v for k, v in start.items()}
        if staging:
            entry.update(result)
            seconds = entry["ms"] / 1000
        else:
            entry["ms"] = round(seconds * 1000, 3)
        if length:
            entry["MiBps"] = round(length / MiB / seconds, 3)
        results[name] = entry
        print(
            f"{name:<15} {entry['ms']:9.2f} ms    {entry.get('MiBps', 0):7.2f} MiB/s",
            f"RX {entry['smbRX'] / MiB:.2f} TX {entry['smbTX'] / MiB:.2f}",
            f"slowest write {entry['slowestWriteMs']:.2f} ms" if staging else "",
            flush=True,
        )
        return result

    try:
        cold.mkdir()
        create(cold / "identity", marker)
        owned = True
        print("FIXTURE", cold, flush=True)
        expected = hashlib.sha256(payload).digest()
        tiny = {f"tiny{i:02d}": payload[i * 4096 : (i + 1) * 4096] for i in range(24)}
        old = payload[: edit_size * MiB]
        edit = payload[edit_size * MiB : 2 * edit_size * MiB]
        new = payload[: 2 * edit_size * MiB]
        offsets = [i * 4 * MiB + 256 * 1024 for i in range(size // 4)]
        random.Random(321 + round_no).shuffle(offsets)
        offsets = offsets[:12]
        prepare(cold / "stream", payload)
        prepare(cold / "seek", memoryview(payload)[: (max(offsets) // (4 * MiB) + 1) * 4 * MiB])
        prepare(cold / "replace", old)
        (cold / "files").mkdir()
        for n, b in tiny.items():
            create(cold / "files" / n, b)
        mount.start()
        check(timed("coldRead", lambda: digest(drive / "stream"), len(payload)) == expected, "Bad cold read")
        check(results["coldRead"]["coldRead"] == len(payload), "Unexpected COLD payload")
        check(results["coldRead"]["smbRX"] >= len(payload), "Unexpected SMB cache hit")

        def probes():
            with (drive / "seek").open("rb", buffering=0) as f:
                for pos in offsets:
                    check(os.pread(f.fileno(), 4096, pos) == payload[pos : pos + 4096], "Bad seek")

        timed("random12", probes)

        def listing():
            files = list((drive / "files").iterdir())
            check({f.name for f in files} == set(tiny), "Directory listing mismatch")
            for f in files:
                check(f.stat().st_size == 4096, "Small stat mismatch")

        timed("listStat24", listing)

        def opens():
            for n, b in tiny.items():
                check((drive / "files" / n).read_bytes() == b, "Small read mismatch")

        timed("open24", opens)
        mount.stop()
        mount.start()
        results["privateMount"] = mount_info(drive)
        check(timed("warmRead", lambda: digest(drive / "stream"), len(payload)) == expected, "Warm mismatch")
        check(results["warmRead"]["coldRead"] == 0, "Refetched cached file")

        def publish(label, name, content, replace):
            timed(label + "Stage", lambda: details(mount, drive / name, content, replace), len(content), True)
            check(results[label + "Stage"]["uploaded"] == 0, "Unexpected background upload")
            state = mount.call("status")
            check(not state["conflicts"] and state["pendingBytes"] == len(content), "Bad staging state")
            if stage_only:
                check(digest(drive / name) == hashlib.sha256(content).digest(), "Staging digest mismatch")
                (drive / name).unlink()
                return
            reply = timed(label + "Sync", lambda: mount.call("sync", timeout=240), len(content))
            check(not reply["pending"] and not reply["conflicts"] and not reply["pulled"], "Sync failed")
            check(results[label + "Sync"]["uploaded"] == len(content), "Upload size mismatch")
            matching(cold / name, hashlib.sha256(content).digest())

        publish("new", "published", new, False)
        if stage_only:
            for i in range(1, repeats):
                publish("new" + str(i + 1), "published", new, False)
        else:
            publish("edit", "replace", edit, True)
            backups = list(cold.glob(".vsfs-previous-*"))
            check(len(backups) == 1 and digest(backups[0]) == hashlib.sha256(old).digest(), "Backup mismatch")
            check(not list(cold.glob(".vsfs-lock-*")) and not list(cold.glob(".vsfs-upload-*")), "Leftovers")
        results["verified"] = True
    finally:
        mount.stop()
        check(not drive.is_mount(), "Busy test volume")
        if owned:
            check(
                not cold.is_symlink() and not cold.is_mount() and (cold / "identity").read_bytes() == marker,
                "Changed test root",
            )
            shutil.rmtree(cold)
        shutil.rmtree(base)
        print("CLEANED", cold, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--smb", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--rounds", default=4, type=int, choices=range(1, 17))
    parser.add_argument("--size", default=256, type=int, choices=[96, 256])
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument("--repeat", default=1, type=int, choices=range(1, 33))
    parser.add_argument(
        "--limit-ms", type=float, default=0, help="Fail if a candidate write exceeds this time"
    )
    args = parser.parse_args()
    check(args.repeat == 1 or args.stage_only, "Only --stage-only supports repetitions")
    report = args.report.absolute()
    check(not report.exists() and not report.with_suffix(".writing").exists(), "Select a new report path")
    smb = args.smb.resolve(strict=True)
    point = mountpoint(smb)
    check(
        smb.is_dir() and point != Path("/") and smb.stat().st_dev != Path("/private/tmp").stat().st_dev,
        "Expected a mounted SMB folder",
    )
    peer = command("/usr/bin/smbutil", "multichannel", "-m", str(point))
    line = next((v for v in peer.splitlines() if "session active" in v and "wifi" in v.lower()), "")
    check(line, "SMB session must use Wi-Fi")
    iface = re.search(r"\ben\d+\b", line)[0]
    edit = 64 if args.size == 256 else 16
    data = {
        "sizeMiB": args.size,
        "newMiB": edit * 2,
        "editMiB": edit,
        "interface": iface,
        "stageOnly": args.stage_only,
        "rounds": [],
    }
    builds = {"baseline": args.executable.resolve(strict=True)}
    if args.compare:
        builds["candidate"] = args.compare.resolve(strict=True)
    data["builds"] = {k: binary_info(v) for k, v in builds.items()}
    share = command("/usr/bin/smbutil", "statshares", "-m", str(point))
    data["smbVersion"] = re.search(r"SMB_VERSION\s+(\S+)", share)[1]
    for i in range(1, args.rounds + 1):
        order = list(builds) if i % 2 else list(reversed(builds))
        payload = os.urandom(args.size * MiB)
        run = {"round": i, "first": order[0], "startedUTC": datetime.now(timezone.utc).isoformat()}
        for label in order:
            print("RUN", i, label, flush=True)
            run[label] = {}
            one(
                builds[label],
                smb,
                iface,
                i,
                args.size,
                edit,
                payload,
                run[label],
                args.stage_only,
                args.repeat,
            )
        data["rounds"].append(run)
        save(report, data)
        del payload
    for build in builds:
        for key in ("newStage", "editStage", "newSync", "editSync"):
            samples = [r[build][key]["ms"] for r in data["rounds"] if key in r[build]]
            if samples:
                print(build, key, "median ms", statistics.median(samples), samples)

    if args.limit_ms:
        target = "candidate" if args.compare else "baseline"
        check(
            all(
                item["slowestWriteMs"] < args.limit_ms
                for case in data["rounds"]
                for name, item in case[target].items()
                if name.endswith("Stage")
            ),
            "A single write exceeded the time limit",
        )


if __name__ == "__main__":
    main()
