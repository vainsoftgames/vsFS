#!/usr/bin/env python3
"""Independent named drives, time-based expiration and local recovery."""
from pathlib import Path
import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from mounted import Mount, MiB


def poll(predicate, limit=10):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.20)
    raise TimeoutError("condition not met")


def prepare(exe, parent, name, expiry):
    cold = parent / (name + "-cold")
    cold.mkdir()
    hot = parent / (name + "-hot")
    cfg = parent / (name + ".json")
    subprocess.run([exe,"--config",str(cfg),"create",name,"--cold",str(cold),"--hot",str(hot),
                    "--expire",expiry,"--sync-delay","120"],check=True)
    result = json.loads(cfg.read_text())
    assert result["mountPath"] == "~/" + name and result["syncDelaySeconds"] == 120
    drive = parent / name
    result.update(allowLocalCold=True,hidden=True,mountPath=str(drive),cacheMiB=8,reserveMiB=8)
    cfg.write_text(json.dumps(result))
    return Mount(exe,cfg),cold,drive,hot,cfg


def test(exe):
    root = Path(tempfile.mkdtemp(prefix="vsfs-volumes-",dir="/private/tmp"))
    alpha,one,first,hot1,cfg1 = prepare(exe,root,"First Volume","never")
    beta,two,second,hot2,cfg2 = prepare(exe,root,"Café Assets","unmount")
    try:
        (one/"marker").write_bytes(b"alpha")
        (two/"marker").write_bytes(b"beta")
        assert alpha.call("doctor")["ok"]
        assert not (hot1/".vsfs-mac").exists() and not first.exists(), "preflight bound the cache"
        alpha.start()
        beta.start()
        assert first.is_mount() and second.is_mount()
        assert (first/"marker").read_bytes() == b"alpha"
        assert (second/"marker").read_bytes() == b"beta"
        (first/"local").write_bytes(b"dirty")
        (second/"other").write_bytes(b"other")
        assert not (one/"local").exists() and not (two/"other").exists()
        assert alpha.call("status")["cacheBytes"] == 5
        assert beta.call("status")["cacheBytes"] == 4
        print("PASS  two active named volumes use independent backing folders",flush=True)
        edited = json.loads(cfg1.read_text())
        stale = root / "stale.json"
        stale.write_text(json.dumps(dict(edited,coldPath=str(two))))
        other = Mount(exe,stale)
        for action in ["status","apply","push","unmount"]:
            assert "different settings" in other.call(action,success=False)["message"]
        assert not (one/"local").exists() and first.is_mount()
        edited.update(expirationSeconds=2,cacheMiB=4,reserveMiB=16)
        cfg1.write_text(json.dumps(edited))
        active = alpha.call("apply")
        assert active["cacheLimit"] == 4*MiB and active["reserve"] == 16*MiB
        assert active["expirationSeconds"] == 2 and active["mounted"]
        assert beta.call("status")["expirationSeconds"] == -1
        print("PASS  live policy change, preflight without binding and stale profile protection",flush=True)
        poll(lambda: alpha.call("status")["cacheBytes"] == 0)
        assert beta.call("status")["cacheBytes"] == 4
        assert (first/"local").read_bytes() == b"dirty"
        assert (one/"marker").read_bytes() == b"alpha"
        assert beta.call("push")["ok"]
        assert (two/"other").read_bytes() == b"other"
        assert not (one/"local").exists()
        beta.stop()
        assert not second.is_mount() and first.is_mount()
        assert beta.call("status")["cacheBytes"] == 0
        assert (first/"local").read_bytes() == b"dirty"
        print("PASS  idle expiration, eject expiration, dirty retention and independent sync",flush=True)
        alpha.stop()
        assert not first.is_mount()
        assert len(alpha.call("pending")) == 1
        changed = json.loads(cfg1.read_text())
        changed.update(expirationSeconds=0)
        cfg1.write_text(json.dumps(changed))
        alpha.start()
        assert (first/"marker").read_bytes() == b"alpha"
        assert (first/"local").read_bytes() == b"dirty"
        alpha.stop()
        assert alpha.call("status")["cacheBytes"] == 5
        changed.update(coldPath=str(two))
        cfg1.write_text(json.dumps(changed))
        result = alpha.call("doctor",success=False)
        assert "another COLD" in result["message"],result
        assert len(alpha.call("pending")) == 1
        print("PASS  no idle expiration, binding to source, persistent local overlay",flush=True)
        # Non-empty mount points must be rejected without replacing data.
        first.chmod(0o700)
        (first/"keep").write_bytes(b"preserve")
        changed.update(coldPath=str(one))
        cfg1.write_text(json.dumps(changed))
        assert "empty" in alpha.call("doctor",success=False)["message"]
        assert (first/"keep").read_bytes() == b"preserve"
        print("PASS  nonempty mount protected",flush=True)
        # Mac directory continuations across multiple 32K RPC responses.
        many = two / "many"
        many.mkdir()
        expected = set()
        for i in range(1750):
            name = "file-" + str(i).zfill(5) + "-a-long-sample-name"
            (many / name).touch()
            expected.add(name)
        beta.start()
        result = list(os.listdir(second/"many"))
        assert len(result) == len(expected) and set(result) == expected, len(result)
        assert beta.call("status")["fills"] == 0
        beta.stop()
        print("PASS  paged listing of 1,750 entries without file hydration",flush=True)
    finally:
        try:
            beta.stop()
        finally:
            alpha.stop()
        if not first.is_mount() and not second.is_mount():
            shutil.rmtree(root)


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("executable",type=Path)
    test(args.parse_args().executable.resolve(strict=True))

