#!/usr/bin/env python3
"""Replay the 0.4.1 desktop recovery record without mounting a drive or opening the network."""
import argparse
import hashlib
import json
import math
import re
from pathlib import Path

DEFAULT = Path(__file__).parent / "results" / "bonjour-desktop-0.4.1-11.json"
CHUNK = 512 * 1024
# Hash of the redacted subset of the original plan. Windows receipts
# identify verified files by name and do not duplicate their digests.
PLAN_SUBSET = "4786c113eb382c303baa0d740c76fbdb71a83b187d0a5c50b531406413c6167b"
EXPECTED = {
    "macExecutable": "64db45cdc6c751a79d04e44908b3fb31b17c43f41e4f635f26fe7afdf920d83d",
    "windowsBackend": "326614981ca773509643690062698d28c10f910762b9d41c470d350e06b76fcb",
    "windowsDLL": "e633d2af79479c104c7f98b2d94946a6ca5e766cd88c1436839cde4e766da8d2",
}


BUILDS = {
    "0.4.1 (10)": (EXPECTED, PLAN_SUBSET),
    "0.4.1 (11)": (
        {
            "macExecutable": "26256bd0d62fe414b03f44a9fc89e6aeeeafacb6fedbaa1f42f58418a61a6e1a",
            "windowsBackend": "2f885182e436ce7e1f4b2202f08325af447d31649127af6ccb61517aa54ce723",
            "windowsDLL": "fc007a9663d4495ee42ec2e06fe11aa7b08aca77052b1234aa6fb05511eae428"
        },
        '9ca8020f0750cac0cb5e5b6299ce8804e28794296078758a0050675555dc21ca',
    ),
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check(report):
    require(report["version"] in BUILDS, "unknown build")
    expected, plan = BUILDS[report["version"]]
    require(report["sha256"] == expected, "wrong build")
    require(report["sampling"] == dict(macStartSleepMs=55, macStopSleepMs=65, windowsPumpSleepMs=40,
                                       windowsStatsIntervalMs=2000), "unexpected sampling settings")
    win = report["windows"]
    workers = win["workers"]
    gui = win["readyGuiPid"]
    require(gui > 0 and win["complete"] == dict(guiPid=gui, success=True), "Windows GUI changed or failed")
    require(len(workers) == len({w["pid"] for w in workers}) == 4, "expected four WinFsp processes")
    require(win["statColumns"] == ["links", "received", "served", "misses", "skips", "failures"],
            "unexpected Windows counters")
    hashes = report["expectedSHA256"]
    require(hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest() == plan,
            "file digests differ from the recorded plan")
    require(len(set(hashes.values())) == len(hashes) == 26 and
            all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes.values()), "invalid or repeated file digest")
    events = iter(report["timeline"])
    last = 0
    links = None
    reads = {}

    def take(kind, **fields):
        nonlocal last, links
        # Counts are emitted on change. Require a real transition before
        # accepting online, full-pool or exclusion events.
        while True:
            row = next(events, None)
            require(row and math.isfinite(row["elapsed"]) and row["elapsed"] >= last, "missing or unordered events")
            last = row["elapsed"]
            if row["event"] != "links":
                break
            count = row["count"]
            require((kind == "start" and links is None and count == 0)
                    or (kind in ("online", "pool") and links is not None and links < count <= 4)
                    or (kind == "excluded" and 0 <= count < links), "unexpected connection transition")
            links = count
        require(row["event"] == kind and all(row[k] == v for k, v in fields.items()), f"expected {kind} {fields}")
        return row

    def signal(name):
        before = last
        row = take("signal", name=name)
        at = row["signalAt"]
        require(before <= at <= last and 0 <= row["write"] and abs(last - at - row["write"]) <= .001,
                f"inconsistent {name} timing")
        return at

    def timed(kind, origin, **fields):
        seconds = take(kind, **fields)["seconds"]
        require(abs(last - origin - seconds) <= .001, f"timer mismatch for {kind}")
        return seconds

    def read(index, phase, peer=False):
        row = take("read", index=index, phase=phase)
        name = f"sample-{index:02d}.bin"
        require(index not in reads and hashes[name] == row["digest"], f"wrong or repeated file {name}")
        require(0 < row["ms"] < math.inf and row["cacheBytes"] == CHUNK and row["peerMisses"] == 0
                and row["peerFailures"] == 0 and row["peerSkipped"] == int(not peer), f"bad read of {name}")
        require(links == (4 if peer else 0) and row["peerRead"] == (CHUNK if peer else 0)
                and row["coldRead"] == (0 if peer else CHUNK), f"wrong source for {name}")
        reads[index] = row

    start = take("start")
    require(start["pid"] > 0 and links == 0, "incorrect initial state")
    results = []
    for i, worker in enumerate(workers):
        pid = worker["pid"]
        require(worker["guiPid"] == gui and pid > 0 and pid != gui and worker["exit"] == 0, "bad worker exit")
        files = [f"sample-{10*i+j:02d}.bin" for j in range(5)]
        require(worker["warmFiles"] == files and all(name in hashes for name in files), "Windows warm file mismatch")
        stats = worker["peerStats"]
        reverse = CHUNK if i == 1 else 0
        require(worker["fills"] == 5 + int(i == 1) and stats[0] == [0]*6
                and stats[-1] == [4, reverse, CHUNK, 5, 0, 0], "Windows byte or fill counts disagree")
        require(all(len(b) == 6 and 0 <= b[0] <= 4 and all(x <= y for x, y in zip(a[1:], b[1:]))
                    for a, b in zip(stats, stats[1:])), "invalid Windows counter samples")

        began = signal(f"START-{i}")
        require(links == 0, "stale peer at start")
        online = timed("online", began, i=i)
        require(links > 0, "no live connection")
        full = timed("pool", began, i=i)
        require(links == 4, "incomplete connection pool")
        warm = timed("WindowsWarm", began, i=i, pid=pid)
        read(i * 10, f"windows-{i}", peer=True)
        require(last - began - warm >= reads[i * 10]["ms"] / 1000 - .001, "file read precedes warm receipt")
        first = timed("verified", began, i=i)
        take("result", i=i, worker=pid, online=online, firstFile=first, allLinks=full, warm=warm, under5=True)
        require(0 < online <= full <= warm < first < 5, f"round {i} missed five-second target")
        if i == 0:
            require(timed("idle", last) >= 32 and links == 4, "missing idle heartbeat interval")
        if i == 1:
            signal("REVERSE")
            take("reverse", bytes=CHUNK, report=True)
            require(win["reverse"] == dict(pid=pid, verified=True, peerBytes=CHUNK, sha256=reads[70]["digest"]),
                    "reverse receipt mismatch")

        off = signal(f"OFF-{i}")
        require(links == 4, "lost peer before shutdown")
        excluded = timed("excluded", off, i=i)
        require(0 < excluded < 5 and links == 0, "peer exclusion failed")
        timed("exited", off, i=i, pid=pid)
        down = last
        read(50 + i, f"offline-{i}")
        if i == 0:
            read(70, "reverse-seed")
            read(60, "still-offline")
        require(timed("offline", down, i=i) >= (65, 1, 4, 0)[i] and not links, "short or interrupted outage")
        results.append((online, full, warm, first, excluded))

    end = take("end", pid=start["pid"], coldOnline=True, files=len(reads), peerServed=CHUNK)
    for field in ("coldRead", "peerRead", "cacheBytes", "peerMisses", "peerFailures", "peerSkipped"):
        require(end[field] == sum(row[field] for row in reads.values()), f"wrong total for {field}")
    signal("STOP")
    require(not links and next(events, None) is None, "unexpected final state")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        results = check(json.loads(args.report.read_bytes()))
    except (OSError, KeyError, IndexError, TypeError, ValueError) as error:
        parser.error(str(error))
    print("Seconds       Online   All four       Warm       File   Excluded")
    for i, times in enumerate(results):
        label = f"Restart {i}" if i else "Initial"
        print(f"{label:10}" + "".join(f"{t:11.4f}" for t in times))
    print("PASS  Initial mount and 3 orderly restarts under 5 s. 4 Windows reads on Mac, "
          "6 SMB fallbacks, 1 reverse transfer. All payloads 512 KiB.")


if __name__ == "__main__":
    main()
