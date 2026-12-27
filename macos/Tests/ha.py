#!/usr/bin/env python3
"""Real Mac volume and independent portable client, four loopback replicas and disposable COLD."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time

from mounted import MiB, Mount
from autosync import eventually


def cli(*argv, fail=False):
    run = subprocess.run([str(x) for x in argv], text=True, capture_output=True, timeout=25)
    if (run.returncode != 0) != fail:
        raise RuntimeError(f"{argv[1]} exit {run.returncode}, {run.stdout} {run.stderr}")
    return run.stdout.strip()


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def exercise(exe, helper, base, drive, m, servers):
    cold, parked = base / "COLD", base / "offline"
    library = cold / "Library"
    nested = library / "Photos"
    nested.mkdir(parents=True)
    big = os.urandom(9 * MiB + 139)
    edit = os.urandom(4 * MiB + 19)
    tail = b"previously authorized on SMB"
    (nested / "large.bin").write_bytes(big)
    (library / "edit.bin").write_bytes(edit)
    (library / "Only listed").write_bytes(tail)
    (library / "Empty").touch()
    (library / ".vsfs-previous-secret").write_bytes(b"never")
    (cold / "Single.txt").write_bytes(b"single")
    (cold / "Skip.txt").write_bytes(b"unselected")
    (cold / "Mismatch.txt").write_bytes(b"stale copy")
    (base / "hot").mkdir(mode=0o700)
    (base / "home").mkdir(mode=0o700)
    os.environ["HOME"] = str(base / "home")
    profile = Path(m.exe[2])
    profile.write_text(json.dumps(dict(schemaVersion=1, hotPath=str(base / "hot"),
        coldPath=str(cold), mountPath=str(drive), cacheMiB=64, reserveMiB=128,
        expirationSeconds=3600, syncDelaySeconds=15, allowLocalCold=True, hidden=True)))
    mac = cli(*m.exe, "peer-id")
    assert len(mac) == 64
    client = base / "portable"
    client.mkdir(mode=0o700)
    key = client / "key"
    second = cli(helper, "keygen", key)
    assert cli(helper, "id", key) == second and mac != second
    cli(helper, "keygen", key, fail=True)
    endpoints = []
    configs = {}
    hostdirs = {}
    def start(addr):
        servers[addr] = subprocess.Popen([helper, "serve", configs[addr]], stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
    def stop(addr):
        task = servers.pop(addr)
        assert task.poll() is None, "provider exited early"
        task.terminate()
        assert task.wait(timeout=12) == 0

    for i in range(4):
        node = base / f"node-{i}"
        node.mkdir(mode=0o700)
        (node / "store").mkdir(mode=0o700)
        pin = cli(helper, "keygen", node / "key")
        address = f"127.0.0.1:{free_port()}"
        endpoint = f"{address}@{pin}"
        cfg = node / "server.json"
        cfg.write_text(json.dumps(dict(listen=address, keyFile=str(node / "key"),
             clients=[mac, second], cold=str(cold), store=str(node / "store"),
             include=["Library", "Single.txt", "Mismatch.txt"], limitMiB=64, reserveMiB=16,
             pollSeconds=60, fixture=True)))
        configs[endpoint] = cfg
        hostdirs[endpoint] = node
        cli(helper, "sync", cfg)
        start(endpoint)
        endpoints.append(endpoint)
    endpoints.sort()
    clientfile = client / "client.json"
    clientfile.write_text(json.dumps(dict(keyFile=str(key), cold=str(cold),
        index=str(client / "grants.json"), servers=endpoints, fixture=True)))
    def cluster():
        return json.loads(cli(helper, "status", clientfile))
    def state():
        return m.call("status", timeout=6)

    status = cluster()
    assert status["Online"] == 4
    addresses = [endpoint.split("@")[0] for endpoint in endpoints]
    assert [row["Address"] for row in status["Nodes"]] == addresses
    assert all(row["State"] == "online" for row in status["Nodes"])
    cli(helper, "sync", configs[endpoints[0]], fail=True)
    (cold / "Mismatch.txt").write_bytes(b"changed on original")
    cli(helper, "enroll", clientfile)
    grants = json.loads(cli(helper, "list", clientfile))
    assert {x["Path"] for x in grants} == {"Library/Photos/large.bin", "Library/edit.bin",
        "Library/Only listed", "Library/Empty", "Single.txt"}, grants
    before = profile.read_bytes()
    for targets in [endpoints[:1], endpoints[:1]*2, endpoints+endpoints[:1],
                    [endpoints[0], endpoints[1].split("@")[0]+"@"+mac],
                    [endpoints[0], "192.168.1.5:9300@"+second],
                    [endpoints[0], "127.0.0.1:1@"+second]]:
        cli(*m.exe, "ha-pair", *targets, fail=True)
        assert profile.read_bytes() == before
    cli(*m.exe, "ha-pair", *endpoints)
    assert json.loads(profile.read_text())["replicas"] == endpoints
    m.start()
    cli(*m.exe, "ha-off", fail=True)
    eventually(lambda: state().get("haApproved") == 5, "online SMB access and matching manifests", 18)
    s = state()
    assert s["haActive"] and s["haOnline"] == 4 and s["haAgreed"] == 6, s
    assert [row["address"] for row in s["haNodes"]] == addresses
    assert all(row["state"] == "online" and 0 <= row["lastSeenSeconds"] < 30
               and row["failures"] == 0 for row in s["haNodes"])
    assert s["cacheBytes"] == s["coldRead"] == s["haRead"] == 0 and "peerActive" not in s
    print("PASS  two clients, four providers, 5 of 6 files approved, no COLD payload or HOT fill")

    cold.rename(parked)
    eventually(lambda: not state()["coldOnline"], "COLD disappearance", 10)
    stop(endpoints[0])
    # Break a same-size chunk on the first live server. A read must fail over.
    wanted = hashlib.sha256(big[:4*MiB]).hexdigest()
    damaged = hostdirs[endpoints[1]] / "store" / "chunks" / wanted
    assert damaged.read_bytes() == big[:4*MiB]
    damaged.write_bytes(bytes(4*MiB))
    # Force a fresh process and fresh kernel mount. No browsing or previous
    # content reads can mask an incomplete directory or missing authorization.
    m.stop()
    m.start()
    eventually(lambda: state().get("haOnline") == 3, "offline replica discovery", 10)
    assert not state()["coldOnline"] and state()["cacheBytes"] == 0
    assert "Library" in os.listdir(drive)
    assert "Photos" in os.listdir(drive / "Library")
    assert (drive / "Library/Empty").read_bytes() == b""
    target = drive / "Library/Photos/large.bin"
    start_time = time.monotonic()
    assert target.read_bytes() == big
    seconds = time.monotonic() - start_time
    s = state()
    assert s["haRead"] == len(big) and s["haFailovers"] > 0 and s["haErrors"] > 0, s
    assert s["coldRead"] == s["cacheBytes"] == 0
    print(f"PASS  missing node, corrupted chunk, {len(big)} verified mount bytes in {seconds:.3f}s, "
          f"{s['haFailovers']} fallbacks, no NAS payload")
    for path in ["Mismatch.txt", "Skip.txt", "Library/.vsfs-previous-secret"]:
        try:
            (drive / path).read_bytes()
        except OSError:
            pass
        else:
            raise AssertionError(f"unauthorized read of {path}")
    recovered = client / "recovered.bin"
    cli(helper, "get", clientfile, "Library/Photos/large.bin", recovered)
    assert recovered.read_bytes() == big
    cli(helper, "get", clientfile, "Single.txt", recovered, fail=True)
    assert recovered.read_bytes() == big
    cli(helper, "get", clientfile, "Mismatch.txt", client / "missing", fail=True)
    assert not (client / "missing").exists()
    stop(endpoints[1])
    stop(endpoints[2])
    eventually(lambda: state()["haOnline"] == 1, "one surviving server")
    assert state()["haAgreed"] == 0
    assert (drive / "Library/Only listed").read_bytes() == tail
    assert (drive / "Single.txt").read_bytes() == b"single"
    survivor = state()["haNodes"]
    assert [row["state"] for row in survivor] == ["offline"] * 3 + ["online"], survivor
    assert all(row["failures"] > 0 for row in survivor[:3])
    assert survivor[2]["lastSeenSeconds"] >= 0
    start(endpoints[2])
    eventually(lambda: state()["haNodes"][2]["state"] == "online", "heartbeat recovery", 12)
    recovered = state()["haNodes"][2]
    assert recovered["failures"] == 0 and 0 <= recovered["lastSeenSeconds"] < 30
    stop(endpoints[2])
    eventually(lambda: state()["haOnline"] == 1, "repeat loss")
    print("PASS  per-server heartbeat, missed checks, automatic recovery without remount, repeat loss")
    assert cluster()["Online"] == 1
    cli(helper, "enroll", clientfile, fail=True)
    assert json.loads(cli(helper, "list", clientfile)) == grants
    print("PASS  portable recovery, no overwrite, missing and stale denied, single survivor for approved data")

    # No cached bytes from edit.bin. Reconstruct and verify the entire
    # original from the last provider before modifying across a chunk boundary.
    path = drive / "Library/edit.bin"
    pos = 4 * MiB - 2
    with path.open("r+b", buffering=0) as file:
        file.seek(pos)
        file.write(b"edit")
        os.fsync(file.fileno())
    changed = edit[:pos] + b"edit" + edit[pos+4:]
    assert path.read_bytes() == changed
    new = drive / "Library/new.bin"
    with new.open("xb") as file:
        file.write(b"offline save")
        file.flush()
        os.fsync(file.fileno())
    assert not (parked / "Library/new.bin").exists()
    assert (parked / "Library/edit.bin").read_bytes() == edit
    original = client / "before.bin"
    cli(helper, "get", clientfile, "Library/edit.bin", original)
    assert original.read_bytes() == edit
    stop(endpoints[3])
    m.stop()
    m.start()
    assert state()["haOnline"] == 0
    assert path.read_bytes() == changed and new.read_bytes() == b"offline save"
    assert state()["coldRead"] == 0 and len(state()["pending"]) == 2
    try:
        target.read_bytes()
    except OSError:
        pass
    else:
        raise AssertionError("source-free read unexpectedly succeeded")
    print("PASS  pristine partial edit from one replica, two pending saves survive total outage and restart")
    start(endpoints[2])
    start(endpoints[3])
    eventually(lambda: state()["haOnline"] == 2, "offline provider restart")
    assert target.read_bytes() == big
    assert state()["coldRead"] == 0
    reconnect = time.monotonic()
    parked.rename(cold)
    eventually(lambda: state()["coldOnline"], "verified reconnection", 10)
    assert (cold / "Library/edit.bin").read_bytes() == edit
    assert not (cold / "Library/new.bin").exists()
    eventually(lambda: not state()["pending"] and not state()["syncing"], "15s quiet-time auto-sync", 35)
    assert (cold / "Library/edit.bin").read_bytes() == changed
    assert (cold / "Library/new.bin").read_bytes() == b"offline save"
    assert any(p.read_bytes() == edit for p in library.glob(".vsfs-previous-*"))
    assert not state()["conflicts"]
    print(f"PASS  offline provider restart, automatic reconciliation in {time.monotonic()-reconnect:.2f}s "
          "with 15s quiet period, exact backup and new bytes")
    # Replicate the new generation and check it with both clients.
    for addr in endpoints[2:]:
        stop(addr)
        cli(helper, "sync", configs[addr])
        start(addr)
    eventually(lambda: state()["haApproved"] == 7, "new version enrollment", 22)
    cli(helper, "enroll", clientfile)
    cold.rename(parked)
    eventually(lambda: not state()["coldOnline"], "second outage", 10)
    cli(helper, "get", clientfile, "Library/edit.bin", client / "after.bin")
    assert (client / "after.bin").read_bytes() == changed
    assert (drive / "Mismatch.txt").read_bytes() == b"changed on original"
    m.stop()
    cli(*m.exe, "ha-off")
    assert "replicas" not in json.loads(profile.read_text())
    m.start()
    assert not state()["coldOnline"] and "haActive" not in state()
    try:
        target.read_bytes()
    except OSError:
        pass
    else:
        raise AssertionError("disabled replicas still supplied data")
    print("PASS  new generation during next outage, HA disabled while ejected, verified opt-out")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("executable", type=Path)
    p.add_argument("--helper", type=Path, required=True)
    args = p.parse_args()
    exe = args.executable.resolve(strict=True)
    helper = args.helper.resolve(strict=True)
    base = Path(tempfile.mkdtemp(prefix="vsfs-ha-local-", dir="/private/tmp"))
    drive = base / "Replica Drive"
    m = Mount(exe, base / "profile.json")
    servers = {}
    try:
        exercise(exe, helper, base, drive, m, servers)
    except BaseException:
        if m.process and m.process.poll() is None:
            print("STATUS", m.call("status"))
        raise
    finally:
        try:
            m.stop()
        finally:
            for task in servers.values():
                if task.poll() is None:
                    task.terminate()
                task.wait(timeout=12)
        if os.path.ismount(drive) or base.is_symlink():
            raise RuntimeError(f"Keeping test folder {base}")
        shutil.rmtree(base)
        print("CLEANED", base)


if __name__ == "__main__":
    main()
