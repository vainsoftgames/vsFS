#!/usr/bin/env python3
"""Verify all packaged heartbeat reports or a specific idle and active pair."""
import argparse
import json
import math
import re
import statistics
from pathlib import Path

CHUNK = 512 * 1024
DEFAULT = Path(__file__).parent / "results" / "bonjour-recovery-0.4.1-final.json"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check(path, active, budget, used):
    report = json.loads(path.read_text())
    timeline = report["timeline"]

    def rows(kind):
        return [r for r in timeline if r["event"] == kind]

    def one(kind):
        [row] = rows(kind)
        return row

    request = one("lab_start")
    require(request["windowsInitiated"], "wrong transport")
    fault = request.get("dropCount", int(request.get("dropFirst", False)))
    require(fault in (0, 1, 2) and bool(fault) == request.get("dropFirst", False), "invalid interruption count")
    require(timeline[-1]["event"] == "unmounted", "no clean shutdown")
    require(all(b["elapsed"] >= a["elapsed"] for a, b in zip(timeline, timeline[1:])), "clock order")
    require(one("verified")["sameMacMount"] and one("verified")["sameWindowsID"], "pairing changed")
    start, end = one("mounted"), one("totals")
    require(all(start[k] == end[k] for k in ("pid", "device")), "Mac restarted")
    require(end["peerConnections"] == 4, "incomplete socket pool")
    workers = report["providers"]
    require(one("verified")["providers"] == len(workers) == 3, "incomplete Windows supervisor")
    expected = [(i, worker["pid"], worker["port"]) for i, worker in enumerate(workers)]
    require([(r["worker"], r["pid"], r["port"]) for r in rows("provider_started")] == expected,
            "replacement process differs from Mac observation")
    require(all(re.fullmatch(r"[a-f0-9]{64}", v) for v in report["hashes"].values()), "invalid artifact digest")
    require([w["exitCode"] for w in workers] == [23, 0, 0], "wrong Windows exit sequence")
    require(len({w["pid"] for w in workers}) == 3, "expected distinct Windows processes")
    require(all(w["clientOnly"] and w["port"] == 0 and w["firstSourcePort"] >= 1024 for w in workers),
            "unexpected Windows listener or missing source port")
    require(len({w["macPort"] for w in workers}) == 1 and workers[0]["macPort"] >= 1024, "Mac endpoint changed")
    require(len({w["firstSourcePort"] for w in workers}) == 3, "expected fresh Windows ports")
    require(workers[2]["withheld"] > 0 and not workers[2]["muted"], "silent peer test missing")
    require(workers[1]["reverseVerified"] and workers[1]["received"] == end["peerServed"] == CHUNK,
            "missing transfer from Mac HOT")
    require(end["windowsSent"] == [w["served"] for w in workers], "Windows send counts disagree")
    require(sum(end["windowsSent"]) >= end["peerRead"], "Windows byte count below verified reads")
    reads = rows("read")
    require(len(reads) == end["samples"] == len({r["index"] for r in reads}), "duplicate test file")
    for r in reads:
        require(re.fullmatch("[0-9a-f]{64}", r["sha256"]) and r["sha256"] not in used, "file hash missing or repeated")
        used.add(r["sha256"])
        require(sorted((r["coldRead"], r["peerRead"])) == [0, CHUNK] and r["cacheBytes"] == CHUNK,
                "missing or mixed read sources")
        require(all(r[k] >= 0 for k in ("peerMisses", "peerSkipped", "peerFailures", "ms")), "invalid read count")
    for name in ("peerRead", "coldRead", "peerMisses", "peerFailures", "peerSkipped", "cacheBytes"):
        require(sum(r[name] for r in reads) == end[name], f"incorrect {name} total")

    if active:
        phases = ["active_abrupt", "active_orderly", "active_resume"]
        links = rows("active_online")
        transfers = rows("active_verified")
        pools = [r["fullPoolSeconds"] for r in transfers]
        offline = ["abrupt_down", "orderly_down", "silent_down", "silent_excluded"]
        require(0 < one("active_excluded")["seconds"] < budget, "late exclusion of a silent peer")
        require([r["phase"] for r in rows("active_restart")] == ["abrupt", "orderly"], "missing restart")
    else:
        require(one("idle_verified")["seconds"] >= 30 and workers[0]["replySpanMs"] >= 30000,
                "idle heartbeat interval unverified")
        phases = ["after_abrupt", "after_orderly", "after_silence"]
        links, transfers = rows("online")[1:], rows("peer_verified")[1:]
        pools = [r["secondsFromCommand"] for r in rows("pool_ready")[1:]]
        offline = ["abrupt", "orderly", "silent"]
        require([r["phase"] for r in rows("excluded")] == offline, "missing outage")
        require(all(0 < r["secondsFromCommand"] < budget for r in rows("excluded")), "late exclusion")
        outages = rows("offline_verified")
        first_outage = 130 if request.get("longOutage", False) else 65
        require([r["phase"] for r in outages] == offline and
                all(r["seconds"] >= s for r, s in zip(outages, (first_outage, 36, 42))), "short outage")
        require([r["phase"] for r in rows("pool_ready")[1:]] == phases, "socket pool order")
    for name in offline:
        cold = [r for r in reads if r["phase"] == name]
        require(len(cold) == (1 if active else 2) and all(r["coldRead"] == CHUNK for r in cold),
                f"missing SMB fallback during {name}")
        if not active or name == "silent_excluded":
            require(not any(r["peerFailures"] or r["peerMisses"] for r in cold), "excluded peer contacted")
    require([r["phase"] for r in links] == [r["phase"] for r in transfers] == phases
            and len(pools) == 3, "missing recovery event")
    require(workers[2].get("dropped", False) == bool(fault) and
            workers[2].get("dropCount", int(workers[2].get("dropped", False))) == fault,
            "unexpected interruption state")
    if fault:
        resumed = [r for r in reads if r["phase"] == phases[-1]]
        failed = [r for r in resumed if r["peerFailures"] and r["coldRead"] == CHUNK]
        first = next((r for r in resumed if r["peerRead"] == CHUNK), None)
        require(len(failed) >= fault and first and first["elapsed"] > failed[fault - 1]["elapsed"],
                "missing fallback and retry")
        restored = one("fault_recovered")["secondsFromCommand"]
        require(transfers[-1]["firstFileSeconds"] <= restored < budget, "replacement pool missed budget")
        print(f"  Interrupted transfers {fault}, all four restored {restored:.3f} s from resume")
    else:
        require(not rows("fault_recovered"), "unexpected fault result")
    results = []
    for phase, link, transfer, pool in zip(phases, links, transfers, pools):
        first = next((r for r in reads if r["phase"] == phase and r["peerRead"] == CHUNK), None)
        require(first is not None, f"no verified Windows payload during {phase}")
        observed = link["secondsFromCommand"]
        file_time = transfer["firstFileSeconds"]
        # Both clocks start at the same Mac control request. Confirmation
        # from the Windows report can arrive after data has already arrived.
        measured = first["elapsed"] - link["elapsed"] + observed
        pool_event = transfer if active else rows("pool_ready")[1 + len(results)]
        require(abs(pool_event["elapsed"] - link["elapsed"] + observed - pool) < 0.05,
                f"pool timer disagrees with timeline for {phase}")
        require(abs(measured - file_time) < 0.05, f"file timer disagrees with timeline for {phase}")
        print(f"{phase:18s} {observed:7.3f} s   {file_time:7.3f} s   {pool:7.3f} s")
        require(all(0 < t < budget for t in (observed, file_time, pool)), f"{phase} exceeded budget")
        results.append(observed)
    return results, report["hashes"], fault, report["version"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("idle", nargs="?", type=Path, help="idle report, with its sibling -active.json")
    parser.add_argument("--limit", type=float, default=5.0, help="strict upper bound in seconds")
    args = parser.parse_args()
    require(math.isfinite(args.limit) and args.limit > 0, "invalid time limit")
    pairs = [args.idle] if args.idle else [DEFAULT, DEFAULT.with_name("bonjour-recovery-0.4.1-fault.json")]
    used = set()
    times = []
    build = None
    for idle in pairs:
        print(idle.stem)
        print("Case                  Online        File   Four links")
        active = idle.with_name(idle.stem + "-active.json")
        left, left_build, left_fault, left_version = check(idle, False, args.limit, used)
        right, right_build, right_fault, right_version = check(active, True, args.limit, used)
        require((left_fault, left_version) == (right_fault, right_version), "mismatched test variants")
        if args.idle is None:
            require(left_fault == (0 if idle == DEFAULT else 2), "expected regular and two-interruption trials")
        if build is None:
            build = left_build
        for key in ("macLibrary", "macExecutable", "macDriver", "windowsNativeSuite", "windowsTestSource"):
            require(build[key] == left_build[key] == right_build[key], f"mismatched build for {key}")
        times.extend(left + right)
    print(f"PASS  {len(times)} recoveries under {args.limit:g} s, {len(used)} distinct file hashes, "
          f"median reconnection {statistics.median(times):.3f} s")


if __name__ == "__main__":
    main()
