#!/usr/bin/env python3
"""Time verified reads across fresh mounts to avoid confusing kernel and HOT hits."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from mounted import Mount, MiB


def transfer(path):
    digest = hashlib.sha256()
    n = 0
    start = time.perf_counter()
    with path.open("rb", buffering=0) as stream:
        while data := stream.read(MiB):
            n += len(data)
            digest.update(data)
    elapsed = time.perf_counter() - start
    return {"seconds": round(elapsed,4), "MiB/s": round(n / MiB / elapsed,2), "digest": digest.hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable",type=Path)
    parser.add_argument("--nas",required=True,type=Path,help="mounted NAS directory for the temporary test")
    parser.add_argument("--size-mib",default=64,type=int)
    args = parser.parse_args()
    assert 16 <= args.size_mib <= 512
    assert args.nas.stat().st_dev != os.stat("/private/tmp").st_dev
    base = Path(tempfile.mkdtemp(prefix="vsfs-perf-",dir="/private/tmp"))
    cold = Path(tempfile.mkdtemp(prefix=".vsfs-perf-",dir=args.nas))
    drive = base / "Cache Trial"
    config = base / "config.json"
    config.write_text(json.dumps(dict(schemaVersion=1, coldPath=str(cold),hotPath=str(base/"hot"),
                                      mountPath=str(drive),cacheMiB=args.size_mib + 8,reserveMiB=1024,
                                      expirationSeconds=3600,allowLocalCold=False,hidden=True)))
    m = Mount(args.executable.resolve(),config)
    try:
        name = "sample.bin"
        original = base / name
        with original.open("xb") as f:
            for _ in range(args.size_mib):
                f.write(os.urandom(MiB))
            f.flush()
            os.fsync(f.fileno())
        with original.open("rb") as src, (cold/name).open("xb") as dest:
            shutil.copyfileobj(src,dest,length=MiB)
            dest.flush()
            os.fsync(dest.fileno())
        report = {"sizeMiB":args.size_mib, "local":transfer(original)}
        m.start()
        t = time.perf_counter()
        assert [x.name for x in drive.iterdir()] == [name]
        assert (drive/name).stat().st_size == args.size_mib * MiB
        report["listMs"] = round(1000*(time.perf_counter()-t),3)
        assert m.call("status")["coldRead"] == 0
        for i in range(3):
            section = ["first","warm1","warm2"][i]
            info = transfer(drive / name)
            assert info["digest"] == report["local"]["digest"]
            stats = m.call("status")
            assert stats["coldRead"] == (0 if i else args.size_mib*MiB),stats
            info.update(coldRead=stats["coldRead"],hotRead=stats["hotRead"],fills=stats["fills"])
            report[section] = info
            m.stop()
            if i < 2:
                m.start()
        report["direct"] = transfer(cold / name)
        assert report["direct"]["digest"] == report["local"]["digest"]
        print(json.dumps(report,indent=2))
    finally:
        m.stop()
        if drive.is_mount():
            raise RuntimeError(f"Cannot clean an active mount at {drive}")
        shutil.rmtree(cold)
        shutil.rmtree(base)


if __name__ == "__main__":
    main()

