"""Public VSAS Windows feed. Only fixed, anonymous, same-origin requests."""
import bz2
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import tomllib

ROOT = Path(__file__).resolve().parent
TARGET = 'windows-x64'
ORIGIN = 'https://vainsoft.io/apps/'
LIMIT = 128 * 1024 * 1024
CACHE = ROOT / 'config' / 'updates'


class UpdateError(Exception):
    pass


def require(ok, message='Unexpected VainSoft release details.'):
    if not ok:
        raise UpdateError(message)


def version(value):
    require(isinstance(value, str) and re.fullmatch(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}', value))
    return tuple(map(int, value.split('.')))


def installed(root=ROOT):
    exe = root / 'vsFS.exe'
    if exe.is_file():
        api = ctypes.WinDLL('version', use_last_error=True)
        size = api.GetFileVersionInfoSizeW(str(exe), None)
        if size:
            info = ctypes.create_string_buffer(size)
            fields = ctypes.POINTER(ctypes.c_uint32)()
            length = ctypes.c_uint()
            require(api.GetFileVersionInfoW(str(exe), 0, size, info)
                    and api.VerQueryValueW(info, '\\', ctypes.byref(fields), ctypes.byref(length))
                    and length.value >= 24 and fields[0] == 0xFEEF04BD and fields[5] & 65535 == 0,
                    'Unreadable Windows version resource.')
            return f'{fields[4] >> 16}.{fields[4] & 65535}.{fields[5] >> 16}'
        require(ctypes.get_last_error() in (1812, 1813, 1814), 'Cannot read installed version.')
    # Unversioned development launcher or direct Python invocation.
    with (root / 'crates/vsfs-fixture/Cargo.toml').open('rb') as f:
        value = tomllib.load(f)['package']['version']
    version(value)
    return value


def feed_url(current):
    version(current)
    return f'{ORIGIN}api/update.php?app=vsfs&target={TARGET}&version={current}&patch_algorithms=bsdiff'


def get(url, limit):
    require(url.startswith(ORIGIN))
    path = url[len(ORIGIN):]
    feed = path.startswith('api/')
    if feed:
        require(url == feed_url(installed()))
    else:
        require(re.fullmatch(r'(?:patch-download|download|sha256)\.php\?id=[1-9][0-9]{0,18}', path))
    client = http.client.HTTPSConnection('vainsoft.io', timeout=20)
    deadline = time.monotonic() + (45 if limit <= 512 * 1024 else 300)
    try:
        client.request('GET', '/apps/' + path, headers={'Cache-Control': 'no-cache, no-store'})
        response = client.getresponse()
        if feed and response.status == 404:
            raise UpdateError('No Windows release of vsFS has been published yet.')
        require(response.status == 200, f'Store returned HTTP {response.status}.')
        require(response.getheader('Content-Encoding', 'identity') == 'identity')
        require(response.length is None or response.length <= limit)
        data = bytearray()
        while len(data) <= limit:
            block = response.read1(min(1024 * 1024, limit + 1 - len(data)))
            require(time.monotonic() <= deadline, 'Store transfer timed out.')
            if not block:
                break
            data.extend(block)
        require(len(data) <= limit and response.length in (None, 0))
        return data
    finally:
        client.close()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def valid_hash(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value)


def filename(v):
    return f'vsFS-{v}-{TARGET}.zip'


def parse(data, current):
    feed = json.loads(data)
    require(feed['status'] == 'success' and feed['app']['slug'] == 'vsfs'
            and feed['current_version'] == current and feed['target'] == TARGET)
    if feed['update_available'] is False:
        return None
    item = feed['latest']
    require(feed['update_available'] is True and item['target'] == TARGET
            and version(item['version']) > version(current)
            and item['filename'] == filename(item['version'])
            and type(item['size']) is int and 0 < item['size'] <= LIMIT
            and valid_hash(item['sha256']) and isinstance(item['release_notes'], str))
    match = re.fullmatch(re.escape(ORIGIN) + r'download\.php\?id=([1-9][0-9]{0,18})', item['download_url'])
    require(match and item['sha256_url'] == ORIGIN + 'sha256.php?id=' + match[1])
    item['patch'] = None
    p = feed.get('preferred_patch')
    try:
        if (isinstance(p, dict) and p['algorithm'] == 'bsdiff'
                and type(p['format_version']) is int and p['format_version'] == 1
                and p['source_version'] == current and p['target_version'] == item['version']
                and p.get('platform', TARGET) == p.get('target', TARGET) == TARGET
                and p.get('app_slug', 'vsfs') == 'vsfs'
                and valid_hash(p['sha256']) and valid_hash(p['source_sha256'])
                and p['target_sha256'] == item['sha256']
                and type(p['size']) is int and 32 < p['size'] < item['size']
                and re.fullmatch(re.escape(ORIGIN) + r'patch-download\.php\?id=[1-9][0-9]{0,18}', p['download_url'])):
            item['patch'] = p
    except (KeyError, TypeError):
        pass
    return item


def check():
    current = installed()
    return parse(get(feed_url(current), 512 * 1024), current)


# Bounded BSDIFF40 decoder. Never searches PATH or executes a downloaded tool.
def number(data, offset):
    n = int.from_bytes(data[offset:offset+8], 'little')
    return -(n - (1 << 63)) if n >> 63 else n


def unpack(block, limit):
    decoder = bz2.BZ2Decompressor()
    result = decoder.decompress(block, max_length=limit+1)
    require(decoder.eof and not decoder.unused_data and len(result) <= limit)
    return result


def bspatch(base, patch, size):
    require(patch[:8] == b'BSDIFF40' and len(patch) >= 32 and number(patch, 24) == size)
    a, b = number(patch, 8), number(patch, 16)
    require(a > 0 and b > 0 and 32+a+b < len(patch))
    control = unpack(patch[32:32+a], 24 * 100000)
    require(len(control) % 24 == 0)
    diff = unpack(patch[32+a:32+a+b], size)
    extra = unpack(patch[32+a+b:], size-len(diff))
    require(len(extra) + len(diff) == size)
    out = bytearray()
    old = d = e = 0
    for i in range(0, len(control), 24):
        x, y, seek = (number(control, i+j) for j in (0, 8, 16))
        require(0 <= x <= len(diff)-d and 0 <= y <= len(extra)-e)
        out.extend((diff[d+j] + (base[old+j] if 0 <= old+j < len(base) else 0)) & 255 for j in range(x))
        out.extend(extra[e:e+y])
        d += x
        e += y
        old += x + seek
    require(len(out) == size)
    return out


def verify(data, item):
    require(len(data) == item['size'] and digest(data) == item['sha256'],
            'Download size or SHA-256 mismatch.')


def fresh(item):
    require(get(item['sha256_url'], 128) == (item['sha256'] + '\n').encode(),
            'The store checksum changed. Check for updates again.')


def download(item, full=False, cache=CACHE):
    from vsfs_sync import guarded
    cache.mkdir(parents=True, exist_ok=True)
    data = None
    method = 'Full download'
    p = item['patch']
    if p and not full:
        try:
            with guarded(cache / filename(installed())) as f:
                base = f.read(LIMIT+1)
            require(len(base) <= LIMIT and digest(base) == p['source_sha256'])
            patch = get(p['download_url'], p['size'])
            verify(patch, p)
            result = bspatch(base, patch, item['size'])
            verify(result, item)
            data = result
            method = 'Patch'
        except Exception:
            method = 'Full download after patch fallback'
    if data is None:
        data = get(item['download_url'], item['size'])
    verify(data, item)
    fresh(item)
    require(data[:4] == b'PK\x03\x04', 'Expected a Windows ZIP package.')
    path = cache / item['filename']
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return path, method


def preference(action='read', cache=CACHE, now=None):
    """Serialize startup claims across GUI instances, including failed attempts."""
    db = cache / 'checks.sqlite'
    if action in ('read', 'startup') and not db.exists():
        return False
    cache.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db, timeout=1)
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('CREATE TABLE IF NOT EXISTS checks(enabled INTEGER, last REAL)')
            row = conn.execute('SELECT enabled,last FROM checks').fetchone()
            enabled, last = row or (False, None)
            if action == 'read':
                return bool(enabled)
            now = time.time() if now is None else now
            if action == 'startup' and (not enabled or last is not None and now-last < 86400):
                return False
            if action in ('startup', 'manual'):
                last = now
            else:
                enabled = action == 'enable'
            conn.execute('DELETE FROM checks')
            conn.execute('INSERT INTO checks VALUES (?,?)', (enabled, last))
            return True
    finally:
        conn.close()
