from pathlib import Path
import ctypes, subprocess, tempfile, mmap, time, shutil, os
from concurrent.futures import ThreadPoolExecutor

root = Path(__file__).resolve().parents[1]
letter = next(chr(i)+':' for i in range(90, 75, -1)
              if not ctypes.windll.kernel32.GetLogicalDrives() & (1 << (i-65)))
mount = Path(letter+'/')
with tempfile.TemporaryDirectory(dir=root/'.tools') as run, tempfile.TemporaryDirectory() as temp:
    cold,hot = Path(temp)/'cold',Path(run)/'hot'
    hot.mkdir()
    (cold/'nested').mkdir(parents=True)
    (cold/'empty').mkdir()
    data = bytes(range(256))*10000
    src = cold/'nested'/'café.bin'
    src.write_bytes(data)
    (cold/'a.txt').write_text('hello')
    def launch():
        return subprocess.Popen([root/'target/bonjour/release/vsfs-library.exe',cold,hot,letter],
             stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    proc=launch()
    try:
        with ThreadPoolExecutor(1) as pool:
            ready=pool.submit(proc.stdout.readline)
            try:
                msg=ready.result(15)
            except TimeoutError:
                proc.kill()
                raise
        assert msg.startswith(b'READY '),msg
        assert sorted(p.name for p in mount.iterdir())==['a.txt','empty','nested']
        assert not list((mount/'empty').iterdir())
        path=mount/'nested'/src.name
        assert path.stat().st_size==len(data)
        assert not list(hot.glob('.vsfs-[0-9]*/*'))
        disk=shutil.disk_usage(mount)
        source_disk=shutil.disk_usage(cold)
        print(disk,source_disk)
        assert abs(disk.total-source_disk.total)<4096 and abs(disk.free-source_disk.free)<16*1024**2
        with ThreadPoolExecutor(4) as pool:
            assert all(v==data for v in pool.map(lambda _:path.read_bytes(),range(8)))
        assert len(list(hot.glob('.vsfs-[0-9]*/*')))==1
        with path.open('rb') as f:
            view=mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ)
        with view:
            assert view[-4096:]==data[-4096:]
        assert (mount/'a.txt').read_text()=='hello'
        (mount/'fresh').mkdir()
        new=mount/'fresh'/'example.txt'
        new.write_bytes(b'new')
        with new.open('ab') as f:
            f.write(b' file')
            f.flush()
            os.fsync(f.fileno())
        assert new.read_bytes()==b'new file'
        copy=mount/'fresh'/'copied.bin'
        if not ctypes.windll.kernel32.CopyFileW(str(src),str(copy),1):
            raise ctypes.WinError()
        assert copy.read_bytes()==data
        with path.open('r+b') as f:
            f.seek(4)
            f.write(b'hello')
            f.truncate(12)
        assert path.read_bytes()==data[:4]+b'hello'+data[9:12]
        (mount/'a.txt').write_bytes(b'changed')
        assert (mount/'a.txt').read_bytes()==b'changed'
        assert (cold/'a.txt').read_text()=='hello' and not (cold/'fresh').exists()
        assert src.read_bytes()==data
    finally:
        out=proc.communicate(b'\n',timeout=15)[0]
        print(out)
    assert proc.returncode==0 and b'fills=2' in out
    assert not mount.exists()
    proc=launch()
    try:
        msg=proc.stdout.readline()
        assert msg.startswith(b'READY '),msg
        assert new.read_bytes()==b'new file'
        assert path.read_bytes()==data[:4]+b'hello'+data[9:12]
        assert sorted(p.name for p in mount.iterdir())==['a.txt','empty','fresh','nested']
        assert (mount/'a.txt').read_bytes()==b'changed'
    finally:
        print(proc.communicate(b'\n',timeout=15))
    assert proc.returncode==0
    print('PASS',letter)

