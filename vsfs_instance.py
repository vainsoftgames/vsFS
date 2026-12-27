"""Single Windows desktop instance. Only the script entry point participates."""
from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
import mmap
import os
import struct
import time

# Local kernel objects belong to this interactive session. No persistent files,
# socket listeners, or dependency on the notification icon or Tk message pump.
NAME = r'Local\VainSoft.vsFS.Desktop.v1'
CAPACITY = 32
LIMIT = 13000
HEADER = struct.Struct('<III')  # accepting PID (0 while exiting), head, count
SLOT = LIMIT + 4
kernel = c.WinDLL('kernel32', use_last_error=True)
create = kernel.CreateMutexW
create.argtypes = [c.c_void_p, w.BOOL, w.LPCWSTR]
create.restype = w.HANDLE
wait = kernel.WaitForSingleObject
wait.argtypes = [w.HANDLE, w.DWORD]
wait.restype = w.DWORD
kernel.CloseHandle.argtypes = kernel.ReleaseMutex.argtypes = [w.HANDLE]


def acquire(handle, milliseconds):
    result = wait(handle, milliseconds)
    if result in (0, 0x80):  # includes abandoned mutex after a crash
        return True
    if result == 258:
        return False
    raise c.WinError(c.get_last_error())


@contextmanager
def locked(handle):
    if not acquire(handle, 2000):
        raise TimeoutError('vsFS is busy. Please try again.')
    try:
        yield
    finally:
        kernel.ReleaseMutex(handle)


class Inbox:
    def __init__(self, gate, memory):
        self.gate = gate
        self.memory = memory

    def send(self, data):
        # Called under gate. Publish count last, so a failed writer cannot
        # expose a partially written URL. Empty payload means restore.
        pid, head, count = HEADER.unpack_from(self.memory)
        if not pid or count >= CAPACITY:
            return False
        pos = HEADER.size + ((head + count) % CAPACITY) * SLOT
        struct.pack_into('<I', self.memory, pos, len(data))
        self.memory[pos+4:pos+4+len(data)] = data
        c.windll.user32.AllowSetForegroundWindow(pid)
        HEADER.pack_into(self.memory, 0, pid, head, count + 1)
        return True

    def take(self):
        with locked(self.gate):
            pid, head, count = HEADER.unpack_from(self.memory)
            if not count or not pid:
                return None
            pos = HEADER.size + head * SLOT
            size, = struct.unpack_from('<I', self.memory, pos)
            data = self.memory[pos+4:pos+4+min(size, LIMIT)]
            HEADER.pack_into(self.memory, 0, pid, (head + 1) % CAPACITY, count - 1)
        return data.decode('utf8')

    def closing(self):
        with locked(self.gate):
            HEADER.pack_into(self.memory, 0, 0, 0, 0)


@contextmanager
def desktop(link=None, timeout=10):
    data = b'' if link is None else link.encode('utf8')
    if link is not None and (len(data) > LIMIT or link[:7].lower() != 'vsfs://'):
        raise ValueError('Invalid vsFS link.')
    with ExitStack() as stack:
        def mutex(suffix):
            handle = create(None, False, NAME + suffix)
            if not handle:
                raise c.WinError(c.get_last_error())
            stack.callback(kernel.CloseHandle, handle)
            return handle

        gate = mutex('.queue')
        owner = mutex('.owner')
        memory = stack.enter_context(mmap.mmap(-1, HEADER.size + CAPACITY*SLOT, tagname=NAME+'.requests'))
        inbox = Inbox(gate, memory)
        deadline = time.monotonic() + timeout
        while True:
            with locked(gate):
                primary = acquire(owner, 0)
                if primary:
                    stack.callback(kernel.ReleaseMutex, owner)
                    HEADER.pack_into(memory, 0, os.getpid(), 0, 0)
                    break
                if inbox.send(data):
                    break
            if time.monotonic() >= deadline:
                raise TimeoutError('vsFS is closing or busy. Please try again.')
            time.sleep(.05)
        yield inbox if primary else None
