#!/usr/bin/env python3
"""Opt-in Mac/Windows Bonjour recovery lab. Requires an isolated Windows partner."""
import argparse
import ctypes
import struct
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time

from mounted import Mount


CHUNK = 512 * 1024
COUNT = 48
EPOCH = 116444736000000000
LABEL = "vsFS Pulse"
CODE = re.compile(r"[0-9a-f]{64}")


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_new(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def json_bytes(obj):
    return json.dumps(obj, sort_keys=True, indent=2).encode() + b"\n"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def read_json(path):
    return json.loads(path.read_text())


def birth_ticks(path):
    # A float st_birthtime loses precision at the 100 ns wire boundary.
    attrs = struct.pack("=HH5I", 5, 0, 0x200, 0, 0, 0, 0)  # Darwin ATTR_CMN_CRTIME
    buffer = ctypes.create_string_buffer(20)
    get = ctypes.CDLL(None, use_errno=True).getattrlist
    get.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong)
    if get(os.fsencode(path), attrs, buffer, len(buffer), 0):
        raise OSError(ctypes.get_errno(), "getattrlist")
    length, sec, ns = struct.unpack("=Iqq", buffer.raw)
    check(length == len(buffer) and 0 <= ns < 10**9, "unexpected birth time")
    return EPOCH + sec * 10**7 + ns // 100


def generation(path):
    # A cached directory entry can still show the time at creation. Refresh the
    # SMB handle after the writer closes, just as the mounted adapter does.
    with path.open("rb") as f:
        st = os.fstat(f.fileno())
    check(st.st_size == CHUNK and not path.is_symlink() and path.is_file(), "wrong file type or size")
    return dict(size=st.st_size, birth=birth_ticks(path),
                modified=EPOCH + st.st_mtime_ns // 100)


def validate_share(path):
    path = path.resolve(strict=True)
    mp = path
    while not mp.is_mount() and mp != mp.parent:
        mp = mp.parent
    check(mp.parent == Path("/Volumes"), "expected a mounted network drive")
    subprocess.run(["/usr/bin/smbutil", "statshares", "-m", str(mp)], check=True,
                   stdout=subprocess.DEVNULL, timeout=10)
    return path


def wait_for(fn, seconds, reason, delay=.25):
    end = time.monotonic() + seconds
    while True:
        value = fn()
        if value:
            return value
        check(time.monotonic() < end, "timeout waiting for " + reason)
        time.sleep(delay)


def fixture_name(i):
    return f"sample-{i:02d}.bin"


def id_for(exe, profile):
    key = subprocess.check_output([str(exe), "--config", str(profile), "peer-id"],
                                  text=True, timeout=15).strip()
    check(CODE.fullmatch(key), "no public ID")
    return key


def prepare(opts):
    exe = opts.exe.resolve(strict=True)
    parent, tools = validate_share(opts.cold), validate_share(opts.tools)
    check(tools.name == ".tools" and parent.stat().st_dev != tools.stat().st_dev,
          "need separate NAS and Windows project shares")
    ips = [ipaddress.IPv4Address(x) for x in (opts.host, opts.client)]
    check(len(set(ips)) == 2 and all(x.is_private and not x.is_loopback for x in ips), "private LAN only")
    birth_ticks(parent)
    root = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="vsfs-pulse-"))
    print("LOCAL", root, flush=True)
    code = secrets.token_hex(10)
    cold, stage = parent / (".vsfs-pulse-" + code), tools / ("pulse-" + code)
    (root / "home").mkdir(mode=0o700)
    (root / "hot").mkdir(mode=0o700)
    os.environ["HOME"] = str(root / "home")
    info = dict(exe=str(exe), cold=str(cold), stage=str(stage), code=code)
    write_new(root / "lab.json", json_bytes(info))
    marker = secrets.token_bytes(32)
    write_new(root / "owner", marker)
    for p in (cold, stage):
        p.mkdir()
        write_new(p / "owner", marker)
    print("STAGE", stage, flush=True)
    src = stage / "input"
    src.mkdir()
    cfg = dict(schemaVersion=1, hotPath=str(root / "hot"), coldPath=str(cold),
               mountPath=str(root / LABEL), cacheMiB=64, reserveMiB=256, expirationSeconds=86400,
               hidden=True, syncDelaySeconds=3600, allowLocalCold=False, mountOnStartup=False)
    profile = root / "base.json"
    write_new(profile, json_bytes(cfg))
    mac = id_for(exe, profile)
    check((root / "home/Library/Application Support/vsFS/Pairing/device.v1").is_file(),
          "expected a disposable Mac identity")
    files = {}
    for i in range(COUNT):
        name = fixture_name(i)
        data = os.urandom(CHUNK)
        write_new(cold / name, data)
        write_new(src / name, data)
        files[name] = dict(sha256=sha(data), **generation(cold / name))
    finalize(root, cold, src, mac, opts.host, opts.client, files)


def finalize(root, cold, src, mac, host, client, files):
    for name, entry in files.items():
        check(sha((cold / name).read_bytes()) == entry["sha256"] == sha((src / name).read_bytes()), "data mismatch")
        entry.update(generation(cold / name))
    for name, entry in files.items():
        check(entry == dict(sha256=entry["sha256"], **generation(cold / name)), "SMB generation changed")
    manifest = json_bytes(dict(mac=mac, host=host, client=client, files=files))
    for p in (root, src):
        write_new(p / "fixture.json", manifest)
    print("MANIFEST", sha(manifest), flush=True)
    print("MAC", mac, flush=True)


def owned(root):
    check(root.resolve(strict=True) == root and root.parent == Path("/private/tmp") and
          root.name.startswith("vsfs-pulse-") and root.stat().st_uid == os.getuid()
          and root.stat().st_mode & 0o077 == 0, "private test directory required")
    d = read_json(root / "lab.json")
    stage, cold = Path(d["stage"]), Path(d["cold"])
    nonce = d["code"]
    check(re.fullmatch("[0-9a-f]{20}", nonce) and stage.name == "pulse-" + nonce and
          stage.parent.name == ".tools" and cold.name == ".vsfs-pulse-" + nonce, "bad test locations")
    owner = (root / "owner").read_bytes()
    check(len(owner) == 32, "owner marker")
    for path in (stage, cold):
        check(validate_share(path) == path and not path.is_symlink() and
              (path / "owner").read_bytes() == owner, "ownership or mount changed")
    check((stage / "input/fixture.json").read_bytes() == (root / "fixture.json").read_bytes(), "plan changed")
    os.environ["HOME"] = str(root / "home")
    return Path(d["exe"]), stage, cold


def run(root, windows_id, active=False, long_outage=False, drops=0):
    exe, stage, cold = owned(root)
    check(CODE.fullmatch(windows_id), "expected a public ID from Windows")
    ready = read_json(stage / "ready.json")
    plan = read_json(root / "fixture.json")
    fixture = sha((root / "fixture.json").read_bytes())
    check(ready["publicID"] == windows_id and ready["fixture"] == fixture, "wrong Windows partner")
    client_only = ready.get("clientOnly", False)
    cfg = read_json(root / "base.json")
    check(cfg["hotPath"] == str(root / "hot") and cfg["mountPath"] == str(root / LABEL) and
          cfg["coldPath"] == str(cold) and cfg["hidden"] and not cfg["allowLocalCold"] and
          not cfg.get("mountOnStartup") and cfg["syncDelaySeconds"] == 3600, "unsafe profile")
    profile = root / "test.json"
    write_new(profile, json_bytes(dict(cfg, peerID=windows_id)))
    check(id_for(exe, profile) == plan["mac"], "Mac public ID changed")
    drive = root / LABEL
    check(not drive.is_symlink() and not drive.is_mount(), "drive already mounted")
    check(not (stage / "STOP").exists() and not (stage / "START-0").exists(), "old lab")
    m = Mount(exe, profile)
    start = time.monotonic()
    evidence = (root / "timeline.jsonl").open("x")
    workers = {}
    used = set()
    linked = None
    server = None

    def note(event, **data):
        row = dict(event=event, utc=now(), elapsed=round(time.monotonic()-start, 3), **data)
        print(json.dumps(row), file=evidence, flush=True)
        print(f"{row['elapsed']:7.3f} {event}", data, flush=True)
        return row

    def signal(name):
        write_new(stage / name, b"")

    def status():
        nonlocal linked
        info = m.call("status", timeout=8)
        check(m.process and m.process.pid == server and m.process.poll() is None and
              info["mounted"] and info["peerActive"] and info["coldOnline"] and
              info["coldPath"] == str(cold) and info["hotPath"] == str(root / "hot") and
              not any(info.get(k) for k in ("pending", "syncing", "unindexed", "uploaded", "staged")),
              "drive or backing state changed " + str({k: info.get(k) for k in
                 ("mounted", "peerActive", "coldOnline", "unindexed", "uploaded", "staged")}))
        if info["peerConnections"] != linked:
            linked = info["peerConnections"]
            note("connections", count=linked)
        return info

    def windows(i):
        p = stage / f"worker-{i}.json"
        try:
            row = read_json(p)
        except (FileNotFoundError, json.JSONDecodeError, PermissionError):
            return None
        check(row["publicID"] == windows_id and row["fixture"] == fixture and row["worker"] == i,
              "provider does not match")
        check(row.get("clientOnly", False) == client_only and
              (row["port"] == 0 if client_only else row["port"] >= 1024), "unexpected connection mode")
        if i in workers:
            check((row["pid"], row["port"]) == workers[i], "unexpected Windows instance")
        return row

    def wait_worker(i, pred, seconds, reason):
        def probe():
            w = windows(i)
            return w if w and pred(w) else None
        return wait_for(probe, seconds, reason, .17)

    def summary(i, w):
        note("windows", worker=i, **{k: w[k] for k in
             ("ageMs", "serving", "connections", "served", "received", "replySpanMs", "muted", "withheld")})

    def read_sample(i, phase, offline):
        check(i not in used, "already sampled")
        used.add(i)
        name = fixture_name(i)
        spec = plan["files"][name]
        check(dict(**generation(cold / name), sha256=spec["sha256"]) == spec, "SMB file changed")
        before = status()
        if offline:
            check(linked == 0, "unexpected connection while Windows unavailable")
        t = time.monotonic()
        b = (drive / name).read_bytes()
        ms = (time.monotonic() - t) * 1000
        check(len(b) == CHUNK and sha(b) == spec["sha256"], "incorrect payload")
        after = status()
        delta = {k: after[k] - before[k] for k in
                 ("peerRead", "coldRead", "peerMisses", "peerFailures", "peerSkipped", "cacheBytes")}
        note("read", index=i, phase=phase, ms=round(ms, 2), sha256=spec["sha256"], **delta)
        check(delta["peerRead"] + delta["coldRead"] == CHUNK and delta["cacheBytes"] == CHUNK, "unexpected warm read")
        if offline:
            check(linked == 0 and delta["coldRead"] == CHUNK and not delta["peerRead"] and
                  not delta["peerMisses"] and not delta["peerFailures"], "failed SMB bypass")
        return delta["peerRead"] == CHUNK

    def prove_peer(i, batch, phase, began):
        # Leave normal adaptive decisions enabled. A cold-source timing sample
        # can be required immediately after reconnecting.
        for attempt in range(10):
            wait_for(lambda: status()["peerConnections"] > 0, 45, "a live peer")
            served = wait_worker(i, lambda w: w["serving"] > 0, 10, "Windows authenticated stream")["served"]
            if read_sample(batch * 10 + attempt, phase, False):
                first_file = time.monotonic() - began
                row = wait_worker(i, lambda w: w["served"] >= served + CHUNK, 12, "matching Windows send")
                check(row["served"] % CHUNK == 0, "wrong server byte count")
                summary(i, row)
                note("peer_verified", phase=phase, attempt=attempt+1, firstFileSeconds=round(first_file, 3))
                return
            # No forced reads, no modification of the app's policy or timers.
            # Sample ordinary new opens while a replacement stream recovers.
            # The previous 3.25 s sleep obscured short recovery intervals.
            time.sleep(.35 if attempt < 4 else 3.0)
        raise RuntimeError("did not verify a Windows read with normal policy")

    def bring_up(i, phase):
        requested = time.monotonic()
        signal(f"START-{i}")
        w = wait_worker(i, lambda v: True, 35, "Windows startup")
        check(all(w["pid"] != pid and (client_only or w["port"] != port) for pid, port in workers.values()),
              "expected a new Windows provider")
        workers[i] = (w["pid"], w["port"])
        note("provider_started", worker=i, pid=w["pid"], port=w["port"], startupMs=w["startupMs"])
        wait_for(lambda: status()["peerConnections"] > 0, 66, "automatic Bonjour discovery")
        note("online", phase=phase, secondsFromCommand=round(time.monotonic()-requested, 3))
        wait_for(lambda: status()["peerConnections"] == 4, 30, "all four authenticated sockets")
        note("pool_ready", phase=phase, secondsFromCommand=round(time.monotonic()-requested, 3))
        prove_peer(i, i, phase, requested)

    def hold(seconds, available):
        until = time.monotonic() + seconds
        while True:
            check((status()["peerConnections"] > 0) == available, "unexpected availability change")
            remaining = until - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(remaining, .8))

    def offline(i, seconds, phase):
        quiet = i == 2
        t = time.monotonic()
        signal("MUTE" if quiet else f"OFF-{i}")
        if quiet:
            w = wait_worker(i, lambda x: x["muted"], 8, "reply gate")
            summary(i, w)
        else:
            down = stage / f"down-{i}.json"
            wait_for(down.is_file, 14, "Windows process exit")
            d = read_json(down)
            check(d["pid"] == workers[i][0] and d["exit"] == (0 if i else 23), "wrong process or exit")
        began = time.monotonic()
        note("outage", phase=phase)
        wait_for(lambda: status()["peerConnections"] == 0, 32, "peer exclusion")
        note("excluded", phase=phase, secondsFromCommand=round(time.monotonic()-t, 3))
        read_sample(40 + i*2, phase, True)
        hold(max(0, seconds - 4 - (time.monotonic() - began)), False)
        read_sample(41 + i*2, phase, True)
        hold(max(0, seconds - (time.monotonic() - began)), False)
        if quiet:
            end = wait_worker(i, lambda x: x["muted"] and x["withheld"] > 0, 5, "suppressed replies")
            check(end["served"] == w["served"], "served while silent")
            summary(i, end)
        note("offline_verified", phase=phase, seconds=round(time.monotonic()-began, 3))

    def reverse():
        before = status()
        signal("REVERSE")
        w = wait_worker(1, lambda v: v["reverseVerified"], 32, "Windows read from Mac HOT")
        after = status()
        check(w["received"] == CHUNK and after["peerServed"]-before["peerServed"] == CHUNK and
              after["coldRead"] == before["coldRead"], "reverse counters disagree")
        note("reverse_verified", sample=40, received=w["received"], attempts=w["reverseAttempts"])

    def quick_restart(previous, phase, slot):
        # Do not wait for the background heartbeat. The file open races the
        # last healthy socket pool while the old process is confirmed gone.
        signal(f"OFF-{previous}")
        down = stage / f"down-{previous}.json"
        wait_for(down.is_file, 14, "process exit")
        receipt = read_json(down)
        check(receipt["pid"] == workers[previous][0] and
              receipt["exit"] == (23 if previous == 0 else 0), "incorrect exit")
        exited = time.monotonic()
        note("active_outage", phase=phase, connections=status()["peerConnections"])
        check(not read_sample(slot, phase + "_down", False), "unavailable process served a file")
        next_id = previous + 1
        requested = time.monotonic()
        signal(f"START-{next_id}")
        note("active_restart", phase=phase, secondsAfterExit=round(time.monotonic() - exited, 3))
        return requested

    def active_return(i, phase, began, pool):
        first_ready = first_file = None
        next_sample = 0
        indices = iter([k for k in pool if k not in used])
        while time.monotonic() - began < 58:
            w = windows(i)
            if w and i not in workers:
                check(all(w["pid"] != pid and (client_only or w["port"] != port) for pid, port in workers.values()),
                      "expected a new Windows provider")
                workers[i] = (w["pid"], w["port"])
                note("provider_started", worker=i, pid=w["pid"], port=w["port"], startupMs=w["startupMs"])
            s = status()
            # The previous worker's sockets may still count as fresh for part
            # of this interval. Require evidence from the replacement too.
            if w and w["serving"] > 0 and s["peerConnections"] and first_ready is None:
                first_ready = time.monotonic() - began
                note("active_online", phase=phase, secondsFromCommand=round(first_ready, 3))
                # Try a fresh file as soon as both sides agree. Don't count
                # the test harness's next scheduled poll as recovery time.
                next_sample = 0
            if first_file and w and w["serving"] >= 4 and s["peerConnections"] == 4:
                check(w["served"] >= CHUNK, "missing Windows send")
                summary(i, w)
                note("active_verified", phase=phase, firstFileSeconds=round(first_file, 3),
                     fullPoolSeconds=round(time.monotonic()-began, 3))
                return
            if time.monotonic() >= next_sample and first_file is None:
                index = next(indices, None)
                check(index is not None, "ran out of fresh active probes")
                if read_sample(index, phase, False):
                    first_file = time.monotonic() - began
                    wait_worker(i, lambda x: x["served"] >= CHUNK * (2 if phase == "active_resume" else 1),
                                8, "peer byte counter after a live read")
                # Continue issuing new read requests during discovery even
                # when there is no usable socket. Never force a peer trial.
                elapsed = time.monotonic() - began
                spacing = 1.0 if elapsed < 3 else 3.0 if elapsed < 19 else 5.0
                if first_ready is not None and elapsed < 5:
                    spacing = .35
                next_sample = time.monotonic() + spacing
            time.sleep(.22)
        raise RuntimeError("automatic connection or verified read timed out " + phase)

    def resume():
        # Truncate only synthetic test transfers in a fault run.
        if drops:
            signal("DROP2" if drops == 2 else "DROP")
        requested = time.monotonic()
        signal("RESUME")
        return requested

    def while_reading():
        read_sample(39, "adaptive_sample", False)
        t = quick_restart(0, "abrupt", 40)
        active_return(1, "active_abrupt", t, range(1, 15))
        reverse()
        t = quick_restart(1, "orderly", 41)
        active_return(2, "active_orderly", t, range(15, 29))
        # Let the adaptive source selector's 15-second trial window reopen.
        hold(17, True)
        signal("MUTE")
        first = wait_worker(2, lambda w: w["muted"], 8, "silent peer")
        t = time.monotonic()
        note("active_outage", phase="silent", connections=status()["peerConnections"])
        check(not read_sample(42, "silent_down", False), "silent provider replied")
        wait_for(lambda: status()["peerConnections"] == 0, 32, "silent peer exclusion")
        note("active_excluded", phase="silent", seconds=round(time.monotonic()-t, 3))
        read_sample(43, "silent_excluded", True)
        w = wait_worker(2, lambda v: v["muted"] and v["withheld"] > 0, 8, "withheld replies")
        check(first["served"] == w["served"], "data sent while worker muted")
        summary(2, w)
        requested = resume()
        active_return(2, "active_resume", requested, list(range(29, 39))+list(range(44, COUNT)))
        return requested

    def stop_lab():
        if not (stage / "STOP").exists():
            signal("STOP")

    completed = False
    try:
        note("lab_start", manifest=fixture, windowsInitiated=client_only, dropFirst=bool(drops), dropCount=drops, longOutage=long_outage)
        m.start()
        server = m.process.pid
        first = status()
        device = drive.stat().st_dev
        check(drive.is_mount() and first["cacheBytes"] == 0, "expected a clean mount")
        note("mounted", pid=server, device=device)
        bring_up(0, "initial")
        if active:
            t = while_reading()
        else:
            hold(36, True)
            w = wait_worker(0, lambda x: x["replySpanMs"] > 30000, 20, "Windows idle heartbeat evidence")
            summary(0, w)
            note("idle_verified", seconds=36)
            # Cross the two-minute boundary for slower background queries.
            offline(0, 130 if long_outage else 65, "abrupt")
            bring_up(1, "after_abrupt")
            reverse()
            offline(1, 36, "orderly")
            bring_up(2, "after_orderly")
            offline(2, 42, "silent")
            t = resume()
            wait_worker(2, lambda w: not w["muted"], 10, "Windows replies enabled")
            wait_for(lambda: status()["peerConnections"] > 0, 65, "automatic recovery on the same port")
            note("online", phase="after_silence", secondsFromCommand=round(time.monotonic()-t, 3))
            wait_for(lambda: status()["peerConnections"] == 4, 30, "four reconnected streams")
            note("pool_ready", phase="after_silence", secondsFromCommand=round(time.monotonic()-t, 3))
            prove_peer(2, 3, "after_silence", t)
        if drops:
            # After the dropped payload, even its replacement socket must
            # return. Check both sides using the original resume timestamp.
            wait_worker(2, lambda w: w.get("dropCount") == drops and w["serving"] == 4, 10, "fault and replenished pool")
            wait_for(lambda: status()["peerConnections"] == 4, 10, "all replacement streams", .08)
            note("fault_recovered", secondsFromCommand=round(time.monotonic() - t, 3))
        check(drive.is_mount() and drive.stat().st_dev == device and m.process.pid == server and
              id_for(exe, profile) == plan["mac"], "Mac mount or pairing changed")
        last = status()
        if client_only:
            reports = [windows(i) for i in range(3)]
            check(all(w["firstSourcePort"] >= 1024 and w["macPort"] >= 1024 for w in reports) and
                  len(set(w["macPort"] for w in reports)) == 1, "expected a stable Mac listener")
        totals = [windows(i)["served"] for i in range(3)]
        note("totals", pid=server, device=device, samples=len(used), windowsSent=totals,
             **{k: last[k] for k in ("peerRead", "coldRead", "peerMisses", "peerFailures",
                                    "peerSkipped", "peerServed", "cacheBytes", "peerConnections")})
        check(last["peerRead"] + last["coldRead"] == CHUNK * len(used) and
              sum(totals) >= last["peerRead"], "inconsistent final counters")
        signal("OFF-2")
        done = stage / "finished.json"
        wait_for(done.is_file, 20, "successful Windows end")
        check(read_json(done)["completed"] == 3 and read_json(done)["fixture"] == fixture, "incomplete Windows run")
        note("verified", providers=len(workers), sameMacMount=True, sameWindowsID=True)
        completed = True
    finally:
        try:
            if not completed:
                stop_lab()
        finally:
            m.stop()
            check(not drive.is_mount(), "temporary drive still mounted")
            note("unmounted")
            evidence.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    init = modes.add_parser("prepare")
    for name in ("exe", "cold", "tools"):
        init.add_argument(name, type=Path)
    init.add_argument("host")
    init.add_argument("client")
    live = modes.add_parser("run")
    live.add_argument("root", type=Path)
    live.add_argument("windows_id")
    scenario = live.add_mutually_exclusive_group()
    scenario.add_argument("--active", action="store_true", help="read through rapid restarts")
    scenario.add_argument("--long-outage", action="store_true", help="keep the first provider offline for 130 seconds")
    faults = live.add_mutually_exclusive_group()
    faults.add_argument("--drop-first", dest="drops", action="store_const", const=1, default=0,
                        help="interrupt one file transfer after the silent peer returns")
    faults.add_argument("--drop-first-two", dest="drops", action="store_const", const=2,
                        help="interrupt two consecutive file transfers after the silent peer returns")
    opts = parser.parse_args()
    os.umask(0o077)
    if opts.action == "prepare":
        prepare(opts)
    else:
        run(opts.root, opts.windows_id, opts.active, opts.long_outage, opts.drops)


if __name__ == "__main__":
    main()
