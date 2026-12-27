"""Per-user Explorer icon leases for drives owned by this GUI session."""
import atexit
import ctypes
from pathlib import Path
import re
import winreg

ICO = Path(__file__).resolve().parent / 'assets' / 'vsFS.ico'
DRIVES = r'Software\Classes\Applications\Explorer.exe\Drives'
ALTERNATE = r'Software\Microsoft\Windows\CurrentVersion\Explorer\DriveIcons'


def refresh(letter):
    # SHCNE_UPDATEITEM, SHCNF_PATHW | SHCNF_FLUSHNOWAIT
    ctypes.windll.shell32.SHChangeNotify(0x2000, 0x2005, ctypes.c_wchar_p(letter+'\\'), None)


class DriveIcons:
    def __init__(self, registry=winreg, notify=refresh):
        self.reg = registry
        self.notify = notify
        self.active = {}
        self.created = {}
        atexit.register(self.close)

    def exists(self, hive, path):
        try:
            with self.reg.OpenKey(hive, path):
                return True
        except FileNotFoundError:
            return False

    def mount(self, letter):
        if letter in self.active or not re.fullmatch('[D-Z]:', letter) or not ICO.is_file():
            return
        r = self.reg
        suffix = '\\'+letter[0]+r'\DefaultIcon'
        try:
            # Defer to customizations even when their value is empty.
            for hive in (r.HKEY_CURRENT_USER, r.HKEY_LOCAL_MACHINE):
                if any(self.exists(hive, base+suffix) for base in (DRIVES, ALTERNATE)):
                    return
            path = DRIVES+suffix
            parent = r'Software\Classes'
            for part in path[len(parent)+1:].split('\\'):
                parent += '\\'+part
                if not self.exists(r.HKEY_CURRENT_USER, parent):
                    with r.CreateKeyEx(r.HKEY_CURRENT_USER, parent, 0, r.KEY_READ | r.KEY_WRITE):
                        self.created[parent] = True
            with r.OpenKey(r.HKEY_CURRENT_USER, path, 0, r.KEY_READ | r.KEY_WRITE) as key:
                if r.QueryInfoKey(key)[:2] != (0, 0):
                    return
                value = f'"{ICO}",0'
                r.SetValueEx(key, '', 0, r.REG_SZ, value)
                self.active[letter] = (path, value)
            self.notify(letter)
        except OSError:
            # Explorer customization is optional and must never block a mount.
            self.prune()

    def eject(self, letter):
        if letter not in self.active:
            return
        r = self.reg
        path, value = self.active[letter]
        try:
            with r.OpenKey(r.HKEY_CURRENT_USER, path, 0, r.KEY_READ | r.KEY_WRITE) as key:
                if r.QueryValueEx(key, '') == (value, r.REG_SZ):
                    r.DeleteValue(key, '')
        except FileNotFoundError:
            pass
        except OSError:
            return  # retry at shutdown
        del self.active[letter]
        self.prune()
        self.notify(letter)

    def prune(self):
        r = self.reg
        for path in reversed(list(self.created)):
            try:
                with r.OpenKey(r.HKEY_CURRENT_USER, path) as key:
                    if r.QueryInfoKey(key)[:2] != (0, 0):
                        continue
                r.DeleteKey(r.HKEY_CURRENT_USER, path)
            except FileNotFoundError:
                pass
            except OSError:
                continue
            del self.created[path]

    def close(self):
        for letter in list(self.active):
            self.eject(letter)
        self.prune()
        atexit.unregister(self.close)

