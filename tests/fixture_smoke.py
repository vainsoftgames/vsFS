"""Bounded native mount smoke test; creates only fresh workspace fixtures."""
from pathlib import Path
import mmap
import subprocess
import time
import uuid
import json

ROOT = Path(__file__).resolve().parents[1]
run = ROOT / '.tools' / ('fixture-' + uuid.uuid4().hex)
exe = ROOT / 'target/debug/vsfs-drive.exe'
expected = b'vsFS cached fixture\n'
log = run.with_suffix('.log')
with log.open('w+') as output:
    process = subprocess.Popen([str(exe), str(run)], stdin=subprocess.PIPE,
                               stdout=output, stderr=output,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    result = {'root': str(run)}
    try:
        mount = Path('V:/')
        deadline = time.monotonic() + 15
        while not mount.exists():
            if process.poll() is not None:
                raise RuntimeError('mount process exited: ' + log.read_text())
            if time.monotonic() > deadline:
                raise TimeoutError('mount readiness timeout')
            time.sleep(.05)
        assert [p.name for p in mount.iterdir()] == ['fixture.bin']
        assert (mount / 'fixture.bin').stat().st_size == len(expected)
        assert list((run / 'hot').iterdir()) == [], 'metadata caused a fill'
        result['metadataWithoutFill'] = True
        for _ in range(2):
            assert (mount / 'fixture.bin').read_bytes() == expected
        result['repeatedRead'] = True
        f = (mount / 'fixture.bin').open('rb')
        view = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        f.close()
        assert view[:] == expected
        view.close()
        result['mappedReadAfterClose'] = True
        try:
            (mount / 'fixture.bin').write_bytes(b'bad')
        except OSError:
            result['writeRejected'] = True
        else:
            raise AssertionError('write accepted')
        assert (run / 'source.bin').read_bytes() == expected
        assert len(list((run / 'hot').iterdir())) == 1
    finally:
        if process.poll() is None:
            try:
                process.communicate(b'\n', timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise RuntimeError('graceful shutdown timed out')
    assert process.returncode == 0, log.read_text()
    result['gracefulShutdown'] = True
    result['unmounted'] = not Path('V:/fixture.bin').exists()
    print(json.dumps(result, indent=2))
