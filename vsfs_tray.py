"""Windows notification area integration on Tk's message thread (64-bit)."""
import ctypes as c
from ctypes import wintypes as w

user = c.windll.user32
notify = c.windll.shell32.Shell_NotifyIconW
CALLBACK = 0x8001
RESTART = user.RegisterWindowMessageW('TaskbarCreated')
PROC = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class Data(c.Structure):
    # NOTIFYICONDATAW through dwInfoFlags (version 2).
    _fields_ = [('size', w.DWORD), ('window', w.HWND), ('id', w.UINT),
                ('flags', w.UINT), ('message', w.UINT), ('icon', w.HICON),
                ('tip', c.c_wchar * 128), ('state', w.DWORD), ('mask', w.DWORD),
                ('info', c.c_wchar * 256), ('timeout', w.UINT),
                ('title', c.c_wchar * 64), ('infoFlags', w.DWORD)]


def api(name, result, *args):
    func = getattr(user, name)
    func.restype, func.argtypes = result, args
    return func


create = api('CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
             c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
subclass = api('SetWindowLongPtrW', c.c_void_p, w.HWND, c.c_int, c.c_void_p)
forward = api('CallWindowProcW', c.c_ssize_t, c.c_void_p, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
popup = api('CreatePopupMenu', w.HMENU)
append = api('AppendMenuW', w.BOOL, w.HMENU, w.UINT, c.c_size_t, w.LPCWSTR)
track = api('TrackPopupMenu', w.UINT, w.HMENU, w.UINT, c.c_int, c.c_int, c.c_int, w.HWND, c.c_void_p)
create_icon = api('CreateIcon', w.HICON, w.HINSTANCE, c.c_int, c.c_int, c.c_byte,
                  c.c_byte, c.c_char_p, c.c_char_p)


def icon_pixel(x,y):
    return (y in (8,9) and 2<=x<=13) or (y in (12,13) and x in (12,13))


class Tray:
    def __init__(self, app):
        self.app = app
        self.pending = None
        self.hwnd = create(0, 'STATIC', 'vsFS tray', 0, 0, 0, 0, 0, None, None, None, None)
        if not self.hwnd:
            raise c.WinError()
        self.callback = PROC(self.dispatch)
        self.original = subclass(self.hwnd, -4, self.callback)
        if not self.original:
            user.DestroyWindow(w.HWND(self.hwnd))
            raise c.WinError()
        # Lavender drive with a dark slot and indicator.
        pixels = b''.join(bytes((32, 21, 19, 255) if icon_pixel(x,y) else (245, 167, 189, 255)) for y in range(16) for x in range(16))
        icon = create_icon(None, 16, 16, 1, 32, bytes(32), pixels)
        self.data = Data(Data.infoFlags.offset + 4, self.hwnd, 1, 7, CALLBACK, icon, 'vsFS')
        self.available = bool(icon and notify(0, c.byref(self.data)))
        app.window.bind('<Destroy>', self.cleanup, add='+')
        self.timer = app.window.after(150, self.drain)

    def drain(self):
        # Reentering Tcl from a ctypes window procedure can crash _tkinter.
        action, self.pending = self.pending, None
        self.timer = self.app.window.after(150, self.drain)
        if action:
            action()

    def dispatch(self, hwnd, msg, wp, lp):
        if msg == CALLBACK:
            if lp == 0x202:
                self.pending = self.app.restore
            elif lp == 0x205:
                self.pending = self.menu
            return 0
        if RESTART and msg == RESTART:
            self.available = bool(notify(0, c.byref(self.data)))
            if not self.available:
                self.pending = self.app.restore
            return 0
        return forward(self.original, hwnd, msg, wp, lp)

    def update_tip(self, text):
        tip = text.encode('utf-16-le')[:250].decode('utf-16-le', errors='ignore')
        if tip != self.data.tip:
            self.data.tip = tip
            notify(1, c.byref(self.data))

    def menu(self):
        app = self.app
        actions = [('Show vsFS', app.restore)]
        for d in app.running():
            if d.publisher and not d.stopping:
                actions.append((d.active_letter+'  Sync now',d.sync_now))
            if not d.stopping:
                actions.append((d.active_letter+('  Unmount' if d.ready else '  Cancel mount'),d.stop))
        actions.append(('Unmount all and exit' if app.running() else 'Exit', app.exit))
        menu = popup()
        try:
            for d in app.running():
                append(menu,3,0,d.active_letter+'  '+(d.sync_status.get() or d.badge.get())[:90].replace('&','&&'))
            for i, (name, _) in enumerate(actions, 1):
                append(menu, 0, i, name)
            user.SetForegroundWindow(w.HWND(self.hwnd))
            x, y = app.window.winfo_pointerxy()
            choice = track(menu, 0x102, x, y, 0, self.hwnd, None)
            user.PostMessageW(w.HWND(self.hwnd), 0, 0, 0)
        finally:
            user.DestroyMenu(w.HMENU(menu))
        if choice:
            actions[choice-1][1]()

    def cleanup(self, event):
        if event.widget is self.app.window and self.hwnd:
            self.app.window.after_cancel(self.timer)
            notify(2, c.byref(self.data))
            subclass(self.hwnd, -4, self.original)
            user.DestroyWindow(w.HWND(self.hwnd))
            user.DestroyIcon(w.HICON(self.data.icon))
            self.hwnd = None
            self.available = False
