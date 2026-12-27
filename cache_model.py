"""Executable cache contract prototype; not the production Rust backend.

One instance/process per trusted fixture root. No untrusted path resolution,
cross-process locking, persistent pins, or power-loss recovery is provided.
"""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import tempfile
import threading
import time


class Cache:
    def __init__(self, root, capacity):
        if capacity <= 0:
            raise ValueError('capacity must be positive')
        self.root = Path(root)
        self.objects = self.root / 'objects'
        self.partial = self.root / '.partial'
        self.objects.mkdir(parents=True, exist_ok=True)
        self.partial.mkdir(exist_ok=True)
        self.capacity = capacity
        self.lock = threading.RLock()
        self.refs = {}
        self.pins = set()
        self.access = {}
        self.fills = 0

    @staticmethod
    def check_digest(digest):
        if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('expected lowercase SHA-256')

    @staticmethod
    def digest(path):
        h = hashlib.sha256()
        with open(path, 'rb') as source:
            for block in iter(lambda: source.read(1024 * 1024), b''):
                h.update(block)
        return h.hexdigest()

    def pin(self, digest, enabled=True):
        self.check_digest(digest)
        with self.lock:
            if enabled:
                self.pins.add(digest)
            else:
                self.pins.discard(digest)

    def _evict(self, digest):
        if self.refs.get(digest, 0) or digest in self.pins:
            return False
        path = self.objects / digest
        if path.exists():
            path.unlink()
        self.access.pop(digest, None)
        return True

    def evict(self, digest):
        self.check_digest(digest)
        with self.lock:
            return self._evict(digest)

    def _reserve(self, size):
        if size > self.capacity:
            raise OSError('file exceeds configured cache capacity')
        files = [p for p in self.objects.iterdir()
                 if re.fullmatch('[0-9a-f]{64}', p.name) and p.is_file()]
        used = sum(p.stat().st_size for p in files)
        for path in sorted(files, key=lambda p: self.access.get(p.name, 0)):
            if used + size <= self.capacity:
                break
            old_size = path.stat().st_size
            if self._evict(path.name):
                used -= old_size
        if used + size > self.capacity:
            raise OSError('cache capacity protected by references or pins')

    @contextmanager
    def acquire(self, source, expected_digest):
        """Caller supplies authoritative digest; yield a retained read-only handle."""
        self.check_digest(expected_digest)
        source = Path(source)
        target = self.objects / expected_digest
        with self.lock:
            # Source must still be reachable even on a cache hit (strict prototype).
            before = source.stat()
            if not target.exists():
                self._reserve(before.st_size)
                fd, name = tempfile.mkstemp(dir=self.partial)
                temp = Path(name)
                try:
                    h = hashlib.sha256()
                    count = 0
                    with os.fdopen(fd, 'wb') as output, source.open('rb') as input_file:
                        for block in iter(lambda: input_file.read(1024 * 1024), b''):
                            count += len(block)
                            if count > before.st_size:
                                raise OSError('source grew during fill')
                            output.write(block)
                            h.update(block)
                        output.flush()
                        os.fsync(output.fileno())
                    after = source.stat()
                    if (before.st_size, before.st_mtime_ns, before.st_ino) != (
                            after.st_size, after.st_mtime_ns, after.st_ino):
                        raise OSError('source changed during fill')
                    if count != before.st_size or h.hexdigest() != expected_digest:
                        raise OSError('source integrity mismatch')
                    os.replace(temp, target)
                    self.fills += 1
                finally:
                    temp.unlink(missing_ok=True)
            # Detect local corruption before handing out a cached generation.
            if self.digest(target) != expected_digest:
                raise OSError('cached object integrity mismatch')
            handle = target.open('rb')
            self.refs[expected_digest] = self.refs.get(expected_digest, 0) + 1
            self.access[expected_digest] = time.monotonic()
        try:
            yield handle
        finally:
            handle.close()
            with self.lock:
                self.refs[expected_digest] -= 1
