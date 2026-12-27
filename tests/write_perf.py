"""Compare CopyFileW into disposable direct HOT and WinFsp destinations."""
import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
kernel = ctypes.windll.kernel32


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').digest()


def run(base, builds, size, runs):
    src = base/'source.bin'
    with src.open('xb') as f:
        for _ in range(size):
            f.write(os.urandom(1024**2))
        f.flush()
        os.fsync(f.fileno())
    expected = digest(src)
    targets = {'direct':base}
    workers = []
    samples = {'direct':[]}
    try:
        for name in builds:
            cold, hot = base/(name+'-cold'), base/(name+'-hot')
            cold.mkdir()
            hot.mkdir()
            letter = next(chr(i)+':' for i in range(90,75,-1)
                          if not kernel.GetLogicalDrives() & (1 << (i-65)))
            exe = ROOT/'target'/name/'release'/'vsfs-library.exe'
            proc = subprocess.Popen([exe,cold,hot,letter],stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            workers.append(proc)
            line = proc.stdout.readline()
            if not line.startswith(b'READY'):
                raise RuntimeError(line)
            targets[name] = Path(letter+'/')
            samples[name] = []
        order = list(targets)
        for i in range(runs+1):
            for name in order:
                dest = targets[name]/f'{name}-{i}.bin'
                start = time.perf_counter()
                if not kernel.CopyFileW(str(src),str(dest),1):
                    raise ctypes.WinError()
                elapsed = time.perf_counter()-start
                if i:
                    samples[name].append(round(size/elapsed,1))
                if digest(dest) != expected:
                    raise IOError(f'Copy mismatch on {dest}')
            order = order[1:]+order[:1]
        for name, values in samples.items():
            print(name, 'MiB/s', values, 'median', statistics.median(values))
    finally:
        for proc in workers:
            proc.communicate(b'\n',timeout=15)
            if proc.returncode:
                raise RuntimeError(proc.returncode)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('builds',nargs='*',default=None)
    parser.add_argument('--size',type=int,default=128)
    parser.add_argument('--runs',type=int,default=5)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT/'.tools') as tmp:
        builds = args.builds or ['bonjour']
        if set(builds)-{'sync','write','fleet','bonjour'} or len(builds)!=len(set(builds)) or min(args.size,args.runs)<1:
            parser.error('Use unique builds (sync, write, fleet) and positive sizes and runs')
        run(Path(tmp),builds,args.size,args.runs)
