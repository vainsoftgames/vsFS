"""Windows desktop audit. Local disposable data, ordinary buffered I/O."""
import ctypes
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024**2
clock = time.perf_counter


def sample(fn, n):
    times = []
    for _ in range(n):
        start = clock()
        fn()
        times.append(1000 * (clock() - start))
    return round(median(times), 3), round(sorted(times)[(95*n-1)//100], 3)


def read_file(path):
    buf = bytearray(MIB)
    with path.open('rb', buffering=0) as stream:
        while stream.readinto(buf):
            pass


def probe(path):
    with path.open('rb', buffering=0) as stream:
        if len(stream.read(4096)) != 4096:
            raise IOError('short read')


def run(base, profile):
    cold, hot = base/'cold', base/'hot'
    cold.mkdir()
    hot.mkdir()
    folder = cold/'listing'
    folder.mkdir()
    for i in range(1000):
        (folder/str(i)).touch()
    block = os.urandom(MIB)
    for name, count in [('main', 64), ('large', 256), ('small', 1)]:
        with (cold/name).open('wb') as f:
            for _ in range(count):
                f.write(block)
    used = ctypes.windll.kernel32.GetLogicalDrives()
    letter = next(chr(i)+':' for i in range(90, 75, -1) if not used & (1 << (i-65)))
    mount = Path(letter+'/')
    start = clock()
    proc = subprocess.Popen([ROOT/'target'/profile/'vsfs-library.exe', cold, hot, letter],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
    report = {'profile': profile}
    try:
        with ThreadPoolExecutor(1) as pool:
            ready = pool.submit(proc.stdout.readline)
            try:
                msg = ready.result(15)
            except TimeoutError:
                proc.kill()
                raise
            if not msg.startswith(b'READY '):
                raise RuntimeError(msg)
            report['startup_ms'] = round((clock()-start)*1000, 2)
            for kind, root in [('direct', cold), ('mounted', mount)]:
                report[kind+'_list1000_ms'] = sample(lambda: os.listdir(root/'listing'), 25)
                report[kind+'_stat_ms'] = sample(lambda: (root/'main').stat(), 100)
                report[kind+'_first4k_ms'] = sample(lambda: probe(root/'main'), 1)[0]
                report[kind+'_reopen4k_ms'] = sample(lambda: probe(root/'main'), 100)
                report[kind+'_read64MiB_ms'] = sample(lambda: read_file(root/'main'), 9)
            probe(mount/'small')
            report['small_baseline_ms'] = sample(lambda: probe(mount/'small'), 50)
            start = clock()
            large = pool.submit(probe, mount/'large')
            while not large.done() and not any(hot.glob('*/*.partial')):
                time.sleep(.001)
            if not large.done():
                report['small_during_fill_ms'] = sample(lambda: probe(mount/'small'), 1)[0]
            large.result()
            report['both_complete_ms'] = round(1000*(clock()-start), 2)
    finally:
        try:
            out = proc.communicate(b'\n', timeout=15)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
    if proc.returncode or b'fills=3' not in out:
        raise RuntimeError(out)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', choices=['debug','release','write/release','fleet/release','bonjour/release'], default='debug')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT/'.tools') as base:
        run(Path(base), args.profile)

