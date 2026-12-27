"""One Windows publisher per mounted library. HOT remains authoritative locally."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager, ExitStack
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import stat
import threading
import time
import uuid

kernel = c.WinDLL('kernel32', use_last_error=True)
create = kernel.CreateFileW
create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
create.restype = w.HANDLE
rename = kernel.SetFileInformationByHandle
rename.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
rename.restype = w.BOOL
CHUNK = 1024 * 1024


class Conflict(Exception):
    pass


def checked(path, directory=False):
    m = path.lstat()
    if (m.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or
            not (stat.S_ISDIR(m.st_mode) if directory else stat.S_ISREG(m.st_mode) and m.st_nlink == 1)):
        raise Conflict(f'Unsafe or unexpected file type at {path.name}')
    return m


@contextmanager
def guarded(path, directory=False, move=False, live=False):
    # Open the entry itself and deny deletion. For a conditional update also
    # deny writers and acquire DELETE access on the very file we verify.
    access = 0x80 if directory else 0x80000000
    handle = create(str(path), access | (0x10000 if move else 0), 3 if directory or live else 1,
                    None, 3, 0x02200000, None)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        checked(path, directory)
        if directory:
            yield
        else:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            handle = None
            with os.fdopen(fd, 'rb') as stream:
                yield stream
    finally:
        if handle is not None:
            kernel.CloseHandle(w.HANDLE(handle))


def move_locked(stream, destination):
    # FILE_RENAME_INFO, ReplaceIfExists = FALSE. No check-then-replace race.
    class Info(c.Structure):
        _fields_ = [('replace', w.DWORD), ('root', w.HANDLE), ('size', w.DWORD),
                    ('name', w.WCHAR * (len(str(destination))*2+1))]
    info = Info()
    info.name = str(destination)
    info.size = len(info.name.encode('utf-16-le'))
    if not rename(msvcrt.get_osfhandle(stream.fileno()), 3, c.byref(info), c.sizeof(info)):
        raise c.WinError(c.get_last_error())


def signature(m):
    return [m.st_ino, m.st_size, m.st_mtime_ns]


def walk(folder, relative=Path(), *, include_empty=False):
    with guarded(folder, directory=True):
        empty = True
        for child in folder.iterdir():
            empty = False
            name = child.name
            if name.lower().startswith('.vsfs-') or name.endswith((' ', '.')) or ':' in name:
                raise Conflict(f'Invalid staged name {name}')
            rel = relative / name
            m = child.lstat()
            if stat.S_ISDIR(m.st_mode):
                yield from walk(child, rel, include_empty=include_empty)
            else:
                yield rel, signature(checked(child))
        if include_empty and empty and relative.parts:
            yield relative, None


class Publisher(threading.Thread):
    def __init__(self, tree, cold):
        super().__init__(name='vsFS publisher', daemon=True)
        self.tree, self.cold = Path(tree), Path(cold)
        self.receipts = self.tree.parent / 'receipts'
        self.message = 'Checking staged files'
        self.cancel = threading.Event()
        self.manual = threading.Event()
        self.wake = threading.Event()
        self.seen = {}
        self.retry = {}

    def request(self):
        self.manual.set()
        self.wake.set()

    def stop(self):
        self.cancel.set()
        self.wake.set()

    def run(self):
        while not self.cancel.is_set():
            self.wake.clear()
            manual = self.manual.is_set()
            self.manual.clear()
            try:
                self.scan(manual)
            except Exception as error:
                self.message = f'Sync paused · retrying · {error}'
            if not self.cancel.is_set():
                self.wake.wait(2)

    def digest(self, src, out=None):
        digest = hashlib.sha256()
        while block := src.read(CHUNK):
            if self.cancel.is_set():
                raise InterruptedError('Unmount requested')
            digest.update(block)
            if out is not None:
                out.write(block)
        return digest.hexdigest()

    def scan(self, manual=False):
        self.receipts.mkdir(exist_ok=True)
        with guarded(self.receipts, directory=True):
            self._scan(manual)

    def _scan(self, manual):
        queue = []
        for rel, version in walk(self.tree):
            if self.cancel.is_set():
                return
            key = hashlib.sha256(str(rel).encode()).hexdigest()
            receipt = self.receipts / key
            try:
                with guarded(receipt) as f:
                    previous = json.load(f)
                if previous['version'] == version:
                    continue
            except FileNotFoundError:
                previous = None
            if self.seen.get(rel, (None,))[0] != version:
                self.seen[rel] = version, time.monotonic()
                self.retry.pop(rel, None)
            queue.append((rel, version, receipt, previous))
        pending = len(queue)
        issues = []
        for rel, version, receipt, previous in queue:
            if self.cancel.is_set():
                return
            if not manual and time.monotonic()-self.seen[rel][1] < 15:
                continue
            if not manual and rel in self.retry and self.retry[rel][0] > time.monotonic():
                issues.append(self.retry[rel][1])
                continue
            self.message = f'{pending} pending · Uploading {rel}'
            try:
                self.publish(rel, version, receipt, previous)
            except (OSError, Conflict) as error:
                reason = 'Conflict' if isinstance(error, Conflict) else 'Retrying'
                issue = f'{reason} · {rel} · {error}'
                issues.append(issue)
                delay = float('inf') if isinstance(error, Conflict) else 15
                self.retry[rel] = time.monotonic()+delay, issue
            else:
                pending -= 1
                self.seen.pop(rel, None)
                self.retry.pop(rel, None)
        if pending:
            self.message = f'{pending} pending · ' + (issues[0] if issues else 'Waiting for 15 s of inactivity')
        else:
            self.message = 'No pending uploads'

    def publish(self, rel, version, receipt, previous):
        src, dest = self.tree/rel, self.cold/rel
        with ExitStack() as stack:
            for root in (self.tree, self.cold):
                path = root
                stack.enter_context(guarded(path, directory=True))
                for part in rel.parent.parts:
                    path /= part
                    if root == self.cold:
                        path.mkdir(exist_ok=True)
                    stack.enter_context(guarded(path, directory=True))
            expected = previous['digest'] if previous else self.original(rel)
            tmp = dest.with_name('.vsfs-upload-'+uuid.uuid4().hex)
            with tmp.open('xb') as out:
                try:
                    with guarded(src, live=True) as inp:
                        digest = self.digest(inp, out)
                    out.flush()
                    os.fsync(out.fileno())
                except BaseException:
                    out.close()
                    tmp.unlink(missing_ok=True)
                    raise
            try:
                self.message = f'Verifying {rel}'
                with guarded(tmp, move=True) as uploaded:
                    if self.digest(uploaded) != digest:
                        raise OSError('Upload verification failed')
                    with guarded(src, live=True) as local:
                        if self.digest(local) != digest:
                            raise InterruptedError('File changed during upload')
                    self.install(src, version, uploaded, dest, digest, expected)
                with guarded(dest) as final:
                    if self.digest(final) != digest:
                        raise Conflict('Published content changed')
                record = receipt.with_suffix('.'+uuid.uuid4().hex)
                with record.open('x') as f:
                    json.dump(dict(version=version, digest=digest), f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(record, receipt)
                if signature(checked(src)) != version:
                    raise InterruptedError('New edit pending')
            finally:
                tmp.unlink(missing_ok=True)

    def original(self, rel):
        try:
            with ExitStack() as stack:
                folder = self.tree.parent
                for part in ('originals', *rel.parent.parts):
                    folder /= part
                    stack.enter_context(guarded(folder, directory=True))
                with guarded(folder/rel.name) as f:
                    data = f.read(33)
                    if len(data) != 32:
                        raise Conflict('Invalid COLD baseline')
                    return data.hex()
        except FileNotFoundError:
            return None

    def install(self, src, version, uploaded, dest, digest, expected):
        with ExitStack() as stack:
            try:
                old = stack.enter_context(guarded(dest, move=True))
            except FileNotFoundError:
                if expected is not None:
                    raise Conflict('COLD file was removed')
                old = None
            if old:
                actual = self.digest(old)
                if actual == digest:
                    return
                if actual != expected:
                    raise Conflict('COLD differs from the last known version')
            if self.cancel.is_set() or signature(checked(src)) != version:
                raise InterruptedError('Local file changed or unmount requested')
            if not old:
                move_locked(uploaded, dest)
                return
            backup = dest.with_name('.vsfs-previous-'+uuid.uuid4().hex)
            move_locked(old, backup)
            try:
                move_locked(uploaded, dest)
            except OSError:
                try:
                    move_locked(old, dest)
                except OSError as e:
                    raise Conflict(f'Previous version retained in {backup.name}') from e
                raise
        backup.unlink()

