#!/usr/bin/env python3
"""Tiny in-memory NFS 4.1 fixture for Apple's actual kernel client.

Only synthetic bytes exist here. The server binds to a random loopback port,
serves one test case, and exits. No NFS service or root privileges required.
"""
import argparse
import io
import json
import os
from pathlib import Path
import shutil
import socketserver
import struct
import subprocess
import tempfile
import threading
from autosync import eventually
from mounted import Mount, MiB

data = bytes(range(256)) * 21501
root = b"root"
share = b"library"
file_id = b"asset"
entries = {root: {b"Library": share}, share: {b"weights.bin": file_id}}
ids = {root: 2, share: 3, file_id: 4}
content = {file_id: data}
change = {root: 2, share: 3, file_id: 4}
writeverf = b"vsfswr01"
sid = b"vsfs4.1-session!"
stateid = b"\0\0\0\1vsfs-open-id"
total = 89 << 40
free = 17 << 40


def words(*values):
    return struct.pack("!" + "I" * len(values), *values)


def big(n):
    return struct.pack("!Q", n)


def opaque(block):
    return words(len(block)) + block + bytes(-len(block) % 4)


def bitmap(fields):
    bits = [0] * (max(fields,default=0) // 32 + 1)
    for n in fields:
        bits[n//32] |= 1 << (n % 32)
    return words(len(bits), *bits)


def attributes(fh, fields):
    directory = fh in entries
    length = 4096 if directory else len(content[fh])
    stamp = big(1700000000) + words(0)
    available = {
        0: b"", 1: words(2 if directory else 1), 2: words(0), 3: big(change[fh]), 4: big(length),
        5: words(0), 6: words(0), 7: words(0), 8: big(123)+big(1), 9: words(1),
        10: words(90), 11: words(0), 13: words(0), 15: words(0),
        16: words(0), 17: words(1), 18: words(1), 19: opaque(fh), 20: big(ids[fh]),
        21: big(1000), 22: big(1000), 23: big(2000), 26: words(1), 27: big(1<<52),
        28: words(1), 29: words(255), 30: big(256 * 1024), 31: big(256 * 1024),
        33: words(0o755 if directory else 0o644), 34: words(1), 35: words(2 if directory else 1),
        36: opaque(str(os.getuid()).encode()), 37: opaque(str(os.getgid()).encode()),
        41: words(0,0), 42: big(free), 43: big(free), 44: big(total), 45: big(length),
        47: stamp, 50: stamp, 51: big(0)+words(1), 52: stamp, 53: stamp, 55: big(ids[fh]),
    }
    available[0] = bitmap(available)
    included = sorted(set(available) & fields)
    return bitmap(included) + opaque(b"".join(available[k] for k in included))


class Input(io.BytesIO):
    def u32(self):
        return struct.unpack("!I",self.read(4))[0]

    def u64(self):
        return struct.unpack("!Q",self.read(8))[0]

    def blob(self):
        n = self.u32()
        return self.read((n+3) & ~3)[:n]

    def bitmap(self):
        bits = [self.u32() for _ in range(self.u32())]
        return {i*32+j for i,n in enumerate(bits) for j in range(32) if n & (1<<j)}


class Handler(socketserver.StreamRequestHandler):
    def operation(self, p, op):
        if op == 42:  # EXCHANGE_ID
            p.read(8)
            p.blob()
            p.u32()
            assert p.u32() == 0
            for _ in range(p.u32()):
                p.blob()
                p.blob()
                p.read(12)
            return big(1234)+words(1,0x10000,0)+big(0)+opaque(b"vsfs")+opaque(b"fixture")+words(0)
        if op == 43:  # CREATE_SESSION
            p.u64()
            seq = p.u32()
            p.u32()
            attrs = []
            for _ in range(2):
                vals = [p.u32() for _ in range(6)]
                p.read(p.u32()*4)
                vals[5] = min(vals[5],16)
                attrs.append(words(*vals,0))
            p.u32()
            for _ in range(p.u32()):
                auth = p.u32()
                if auth == 1:
                    p.u32(); p.blob(); p.u64(); p.read(p.u32()*4)
                else:
                    assert auth == 0
            return sid + words(seq,0) + b"".join(attrs)
        if op == 53:  # SEQUENCE
            assert p.read(16) == sid
            seq,slot,highest,_cache = (p.u32() for _ in range(4))
            return sid+words(seq,slot,highest,highest,0)
        if op == 41:
            assert p.read(16) == sid
            p.u32(); p.u32()
            return sid + words(1,0)
        if op == 44:
            p.read(16)
            return b""
        if op == 57:
            p.read(8)
            return b""
        if op == 58:
            p.u32()
            return b""
        if op == 24:
            self.fh = root
            return b""
        if op == 22:
            self.fh = p.blob()
            return b""
        if op == 10:
            return opaque(self.fh)
        if op == 9:
            return attributes(self.fh,p.bitmap())
        if op == 15:  # LOOKUP
            child = entries.get(self.fh,{}).get(p.blob())
            if not child:
                raise FileNotFoundError
            self.fh = child
            return b""
        if op == 3:
            mask = p.u32()
            return words(mask,mask)
        if op == 26:
            cookie = p.u64()
            p.read(16)
            fields = p.bitmap()
            items = list(entries.get(self.fh,{}).items())
            result = big(1)
            for n,(name,child) in enumerate(items,start=3):
                if n > cookie:
                    result += words(1) + big(n) + opaque(name) + attributes(child,fields)
            return result + words(0,1)
        if op == 18:  # OPEN
            p.read(12); p.u64(); p.blob()
            create = p.u32()
            fields = set()
            if create:
                how = p.u32()
                if how in (2,3):
                    p.read(8)
                if how != 2:
                    fields = p.bitmap()
                    p.blob()
            claim = p.u32()
            before = change[self.fh]
            after = before
            if claim == 0:
                name = p.blob()
                if create:
                    if self.fh != share or not name.startswith(b".vsfs-"):
                        raise PermissionError
                    if name in entries[share]:
                        raise FileExistsError
                    new_id = len(ids) + 2
                    fh = b"generated-" + words(new_id)
                    ids[fh] = new_id
                    after = change[share] = before + 1
                    change[fh] = 1
                    content[fh] = b""
                    entries[share][name] = fh
                child = entries[self.fh].get(name)
                if not child:
                    raise FileNotFoundError
                self.fh = child
            else:
                assert claim == 4
            return stateid + words(1) + big(before) + big(after) + words(0) + bitmap(fields) + words(0)
        if op == 4:
            p.u32()
            return p.read(16)
        if op == 25:  # READ
            p.read(16)
            offset,count = p.u64(),p.u32()
            value = content[self.fh]
            chunk = value[offset:offset+count]
            self.server.received += len(chunk)
            return words(int(offset + len(chunk) == len(value))) + opaque(chunk)
        if op == 38:  # WRITE a new file in memory, no host filesystem
            p.read(16)
            offset,stable = p.u64(),p.u32()
            chunk = p.blob()
            if self.fh == file_id or offset > MiB or len(chunk) > MiB or stable > 2:
                raise PermissionError
            existing = content[self.fh]
            content[self.fh] = existing[:offset] + chunk + existing[offset+len(chunk):]
            change[self.fh] += 1
            return words(len(chunk),2) + writeverf
        if op == 5:
            p.read(12)
            return writeverf
        if op == 34:  # SETATTR
            p.read(16)
            mask = p.bitmap()
            p.blob()
            return bitmap(mask)
        if op == 28:  # REMOVE
            name = p.blob()
            if not name.startswith(b".vsfs-"):
                raise PermissionError
            if name not in entries[share]:
                raise FileNotFoundError
            del entries[share][name]
            old = change[share]
            change[share] += 1
            return words(1) + big(old) + big(old+1)
        if op == 29:  # RENAME
            src,dst = p.blob(),p.blob()
            if not src.startswith(b".vsfs-") or dst == b"weights.bin":
                raise PermissionError
            if src not in entries[share]:
                raise FileNotFoundError
            entries[share][dst] = entries[share].pop(src)
            old = change[share]
            change[share] += 1
            return (words(1) + big(old) + big(old+1))*2
        if op in (33,52):
            if op == 33:
                p.blob()
            else:
                p.u32()
            return words(1,1)
        if op == 32:
            self.saved = self.fh
            return b""
        if op == 31:
            self.fh = self.saved
            return b""
        return None

    def handle(self):
        try:
            while True:
                payload = b""
                while True:
                    h = self.rfile.read(4)
                    if not h:
                        return
                    mark = struct.unpack("!I",h)[0]
                    assert (mark & 0x7fffffff) <= 2*MiB
                    payload += self.rfile.read(mark & 0x7fffffff)
                    if mark >> 31:
                        break
                p = Input(payload)
                xid = p.u32()
                assert p.read(16) == words(0,2,100003,4)
                proc = p.u32()
                p.u32(); p.blob(); p.u32(); p.blob()
                reply = words(xid,1,0,0,0,0)
                if proc:
                    assert proc == 1
                    tag = p.blob()
                    assert p.u32() == 1, "Only version 4 minor 1 is allowed"
                    count = p.u32()
                    ops = []
                    results = b""
                    status = 0
                    self.fh = None
                    for _ in range(count):
                        op = p.u32()
                        ops.append(op)
                        self.server.ops.add(op)
                        try:
                            body = self.operation(p,op)
                            if body is None:
                                status = 10004
                                body = b""
                        except FileExistsError:
                            status,body = 17,b""
                        except FileNotFoundError:
                            status,body = 2,b""
                        except PermissionError:
                            status,body = 13,b""
                        results += words(op,status)+body
                        if status:
                            break
                    if self.server.trace and (status not in (0,2) or any(x in ops for x in (42,43,4,5,18,34,38,28,29))):
                        print("NFS 4.1",ops,status,flush=True)
                    reply += words(status)+opaque(tag)+words(len(ops))+results
                self.wfile.write(words(len(reply)|0x80000000)+reply)
        except (ConnectionResetError,BrokenPipeError):
            pass
        except Exception as exc:
            self.server.errors.append(exc)
            raise


class Fixture(socketserver.ThreadingTCPServer):
    daemon_threads = True


def test(exe,trace,discover):
    base = Path(tempfile.mkdtemp(prefix="vsfs-v41-",dir="/private/tmp"))
    with Fixture(("127.0.0.1",2049 if discover else 0),Handler) as server:
        server.trace = trace
        server.ops,server.received,server.errors = set(),0,[]
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        drive = base / "NFS Library"
        config = dict(schemaVersion=1,hotPath=str(base/"hot"),
                      coldPath=f"nfs://127.0.0.1:{server.server_address[1]}/Library",
                      mountPath=str(drive),cacheMiB=16,reserveMiB=128,expirationSeconds=3600,
                      allowLocalCold=True,hidden=True,syncDelaySeconds=2)
        path = base/"config.json"
        path.write_text(json.dumps(config))
        mount = Mount(exe,path)
        def finished():
            # Database adoption clears pending before the publisher releases
            # its sibling lock. Wait for the same complete cycle the GUI uses.
            status = mount.call("status")
            return not status["pending"] and not status["syncing"]
        try:
            if discover:
                command = subprocess.check_output([exe,"discover","127.0.0.1"],timeout=25)
                result = json.loads(command)
                assert any(x == {"path":"/Library","visible":True} for x in result["shares"]),result
                print("PASS  NFS 4.1 root discovery over loopback")
            mount.start()
            assert [x.name for x in drive.iterdir()] == ["weights.bin"]
            assert not server.received, "Metadata caused a data read"
            capacity = shutil.disk_usage(drive)
            assert capacity.total == total and capacity.free == free, capacity
            assert (drive/"weights.bin").read_bytes() == data
            assert {42,43,53,26,25}.issubset(server.ops), server.ops
            first = mount.call("status")
            assert first["coldRead"] == len(data),first
            (drive/"private").write_bytes(b"local")
            mount.stop()
            mount.start()
            assert (drive/"private").read_bytes() == b"local"
            assert (drive/"weights.bin").read_bytes() == data
            assert mount.call("status")["coldRead"] == 0
            assert b"private" not in entries[share]
            eventually(finished, "automatic NFS 4.1 upload")
            assert content[entries[share][b"private"]] == b"local"
            assert {38,29}.issubset(server.ops)
            assert set(entries[share]) == {b"weights.bin",b"private"},list(entries[share])
            (drive/"private").write_bytes(b"edited via vsFS")
            eventually(finished, "automatic NFS 4.1 edit")
            assert content[entries[share][b"private"]] == b"edited via vsFS"
            previous = [content[v] for k,v in entries[share].items() if k.startswith(b".vsfs-previous-")]
            assert previous == [b"local"],list(entries[share])
            assert len(entries[share]) == 3 and b"weights.bin" in entries[share], list(entries[share])
            assert not server.errors,server.errors
            print("PASS  kernel NFS 4.1 session, list, 89 TiB total, 17 TiB free, cold read, warm remount, automatic upload, edit and backup")
        finally:
            mount.stop()
            server.shutdown()
            thread.join()
            if not drive.is_mount():
                shutil.rmtree(base)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable",type=Path)
    parser.add_argument("--trace",action="store_true")
    parser.add_argument("--discover",action="store_true",help="also test root enumeration if local port 2049 is free")
    args = parser.parse_args()
    test(args.executable.resolve(strict=True),args.trace,args.discover)

