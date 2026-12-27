#!/usr/bin/env python3
"""Collect one completed Windows-initiated lab, omitting keys, paths and addresses."""
import argparse
import json
from pathlib import Path
import plistlib
import re

from check_heartbeat import check, require
from heartbeat_lan import COUNT, LABEL, fixture_name, owned, read_json, sha, write_new

RECOVERY_TESTS = {
    "TestFreshProbeAfterOneFailure", "TestHealthySiblingAfterFailure", "TestStaleBonjourDoesNotFetch",
    "TestBoundedRetryBudget", "TestTwoInterruptedTransfers",
    "TestNewPortAfterLoss", "TestRecoverPolicy", "TestSilentSocketBudget", "TestReverseTimeoutRecovery",
    "TestQuestionSpacing", "TestBusyConnectionNotProbed",
}


def digest(path):
    require(path.is_file() and not path.is_symlink(), "missing test artifact")
    return sha(path.read_bytes())


def test_results(path):
    text = path.read_text(encoding="utf-8-sig")
    # A test supervisor that received STOP can exit cleanly after a failed child.
    # Inspect the entire log, then confirm all three exits in finished.json.
    require(re.search(r"^PASS\s*$", text, re.M) and not re.search(r"FAIL|ERROR|panic:", text),
            f"test run failed or incomplete in {path.name}")
    return {k.lower(): re.findall("^--- " + k + r": (\w+)", text, re.M) for k in ("PASS", "SKIP")}


def collect(root, mac_log):
    exe, stage, _ = owned(root)
    require(not (root / LABEL).is_mount() and not (stage / "STOP").exists(), "lab mounted or interrupted")
    manifest = digest(root / "fixture.json")
    plan = read_json(root / "fixture.json")
    require(len(plan["files"]) == COUNT, "incomplete manifest")
    ready, end = (read_json(stage / name) for name in ("ready.json", "finished.json"))
    require(ready["clientOnly"] and ready["fixture"] == end["fixture"] == manifest and end["completed"] == 3,
            "wrong mode, manifest or completion count")
    require(read_json(root / "test.json")["peerID"] == ready["publicID"], "pairing changed")
    test_results(stage / "pulse.log")
    mac, windows = test_results(mac_log), test_results(stage / "native.log")
    for suite in (mac, windows):
        require(RECOVERY_TESTS.issubset(suite["pass"]), "required peer test absent")
    timeline = [json.loads(line) for line in (root / "timeline.jsonl").read_text().splitlines()]
    require(timeline[0]["event"] == "lab_start" and timeline[0]["manifest"] == manifest, "wrong timeline")
    active = any(r["event"] == "active_outage" for r in timeline)
    starts = [r for r in timeline if r["event"] == "provider_started"]
    require([r["worker"] for r in starts] == [0, 1, 2], "wrong Windows startup sequence")
    for r in timeline:
        if r["event"] == "read":
            expected = plan["files"][fixture_name(r["index"])]
            require(r["sha256"] == expected["sha256"], "content differs from manifest")

    providers = []
    for i, start in enumerate(starts):
        worker = read_json(stage / f"worker-{i}.json")
        down = read_json(stage / f"down-{i}.json")
        require(worker["worker"] == i and worker["fixture"] == manifest and worker["publicID"] == ready["publicID"],
                "worker identity differs")
        require(worker["pid"] == start["pid"] == down["pid"] and worker["port"] == start["port"],
                "worker process differs")
        if i == 0 and not active:
            require(worker["replySpanMs"] >= 30000, "missing idle heartbeats")
        fields = ("ageMs", "clientOnly", "connections", "dropCount", "dropped", "firstSourcePort", "macPort", "muted", "pid",
                  "port", "received", "replySpanMs", "reverseAttempts", "reverseVerified", "served", "serving",
                  "started", "startupMs", "utc", "withheld", "worker")
        providers.append({k: worker[k] for k in fields} | dict(exitCode=down["exit"], exitUTC=down["utc"],
                                                               lifetimeMs=down["lifetimeMs"]))

    contents = exe.parents[1]
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    version = f"{info['CFBundleShortVersionString']} ({info['CFBundleVersion']})"
    hashes = dict(windowsNativeSuite=digest(stage / "peer-verify.exe"), windowsLab=digest(stage / "pulse.exe"),
                  macExecutable=digest(exe), macLibrary=digest(contents / "Frameworks/libvsfspeer.dylib"),
                  windowsTestSource=digest(stage / "heartbeat_lab_windows_test.go"),
                  macDriver=digest(Path(__file__).with_name("heartbeat_lan.py")))
    test = ("Rapid restart while serving new reads with the ordinary Mac selection policy" if active else
            "Pinned Bonjour cache with a single mounted Mac client and independent Windows providers")
    report = dict(version=version, test=test,
                  macClock="Seconds from Mac monotonic clock. Intervals from control flag requests include scheduling, startup and polling.",
                  windowsClock="Separate Windows host timestamps. Wall clocks were not used to calculate recovery latency.",
                  scope=("Synthetic files on real SMB. Temporary Windows key via an inherited pipe. Reference metadata "
                         "from SMB. Windows starts paired connections without a listener. Its first client source port is "
                         "recorded for each worker. Reverse streams supply data to the Mac. The third worker has a "
                         "test-only response gate. No actual reboot or adapter outage."),
                  tests=dict(macRace=mac, windows=windows), hashes=hashes, timeline=timeline, providers=providers)
    return report, active


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("local", type=Path, help="private LOCAL directory from prepare")
    parser.add_argument("mac_log", type=Path, help="verbose peer test log from go test -race -v .")
    parser.add_argument("output", type=Path, help="new report.json or report-active.json")
    args = parser.parse_args()
    report, active = collect(args.local, args.mac_log)
    require(args.output.suffix == ".json" and args.output.stem.endswith("-active") == active, "wrong report suffix")
    # Retain observations even if the strict budget subsequently fails.
    write_new(args.output, (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode())
    check(args.output, active, 5.0, set())
    print("Verified", args.output.name, digest(args.output))


if __name__ == "__main__":
    main()
