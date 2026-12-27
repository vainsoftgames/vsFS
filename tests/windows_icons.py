"""Check Windows icon resources and live Tk/tray handles without a mount."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import struct
import sys
import tempfile
import tkinter as tk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import vsfs_gui as gui
import vsfs_tray as tray

assets = ROOT / 'assets'
ico = (assets / 'vsFS.ico').read_bytes()
reserved, kind, count = struct.unpack_from('<HHH', ico)
assert (reserved, kind) == (0, 1) and count > 1
for name in ('vsFS.exe', 'vsfs-library.exe', 'vsfs-drive.exe'):
    binary = (ROOT / 'target/bonjour/release' / name).read_bytes()
    for i in range(count):
        length, offset = struct.unpack_from('<II', ico, 14 + 16*i)
        assert length and ico[offset:offset+length] in binary, (name, i)
    print(name, count, 'matching icon frames')


def render(icon, size):
    gdi = c.windll.gdi32
    gdi.CreateCompatibleDC.restype = gdi.CreateDIBSection.restype = gdi.SelectObject.restype = w.HANDLE
    dc = w.HANDLE(gdi.CreateCompatibleDC(None))
    bits = c.c_void_p()
    header = struct.pack('<IiiHH6I', 40, size, -size, 1, 32, 0, 0, 0, 0, 0, 0)
    bmp = w.HANDLE(gdi.CreateDIBSection(dc, header, 0, c.byref(bits), None, 0))
    assert bits.value
    old = w.HANDLE(gdi.SelectObject(dc, bmp))
    try:
        c.memset(bits, 0, size*size*4)
        assert tray.user.DrawIconEx(dc, 0, 0, w.HICON(icon), size, size, 0, None, 3)
        return c.string_at(bits, size*size*4)
    finally:
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(bmp)
        gdi.DeleteDC(dc)


with tempfile.TemporaryDirectory(dir=ROOT/'.tools') as temp:
    gui.PROFILE = Path(temp)/'desktop.json'
    window = tk.Tk()
    window.withdraw()
    try:
        app = gui.App(window)
        window.update()
        hwnd = tray.user.GetParent(window.winfo_id())
        assert hwnd and app.logo.width() == 32
        for kind, metric in [(0,49), (1,11), (2,49)]:
            size = tray.user.GetSystemMetrics(metric)
            icon = app.tray.data.icon if kind == 2 else tray.user.SendMessageW(hwnd, 0x7f, kind, 0)
            expected = tray.load_image(None, str(assets/'vsFS.ico'), 1, size, size, 0x10)
            try:
                assert icon and expected
                assert render(icon, size) == render(expected, size)
            finally:
                tray.user.DestroyIcon(w.HICON(expected))
        print('PASS window small, window large and notification icon pixels')
    finally:
        window.destroy()
