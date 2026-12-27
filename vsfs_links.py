"""Portable vsFS labels are local profile keys, never network authorities."""
from contextlib import ExitStack
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import re
import stat
import unicodedata
from urllib.parse import quote, unquote

from vsfs_sync import create, kernel

PRIVATE = {'.vsfs', '.volumeicon.icns', '.ds_store', '.trashes', '.spotlight-v100',
           '.fseventsd', '.temporaryitems', '.documentrevisions-v100'}
DEVICE = re.compile(r'(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])', re.I)


def require(valid, message='Invalid vsFS link or unsupported Windows name.'):
    if not valid:
        raise ValueError(message)


def nfc(value):
    return unicodedata.normalize('NFC', value)


def validate(label, items):
    label = nfc(label)
    items = tuple(map(nfc, items))
    require(len(items) <= 256 and len('/'.join(items).encode()) <= 4096)
    require(label == label.strip() and not label.startswith('.') and ',' not in label
            and len(label.encode('utf-16-le')) <= 64)
    for name in (label, *items):
        require(name and not any(ch in '\\/:*?"<>|' or unicodedata.category(ch) in ('Cc','Cf')
                                 for ch in name))
    for name in items:
        key = name.casefold()
        require(len(name.encode()) <= 255 and not name.endswith((' ', '.'))
                and not DEVICE.fullmatch(name.partition('.')[0].rstrip(' '))
                and key not in PRIVATE and not key.startswith(('.vsfs-', '._')))
    return label, items


def encode(label, items=()):
    label, items = validate(label, items)
    return 'vsfs://' + '/'.join(quote(s, safe='') for s in (label, *items)) + ('' if items else '/')


def parse(url):
    require(len(url.encode()) <= 13000 and url[:7].lower() == 'vsfs://')
    parts = url[7:].split('/')
    require('@' not in parts[0] and not re.search(r'[%](?![0-9A-Fa-f]{2})|[?#\s]', url))
    if parts[-1] == '':
        parts.pop()
    require(parts)
    label, *items = [unquote(part, errors='strict') for part in parts]
    return validate(label, items)


def lookup(app, label):
    require(not (app.profile_error or app.installing or app.closing), 'Drive profiles are unavailable.')
    matches = [d for d in app.drives if d.saved and nfc(d.saved['name']).casefold() == label.casefold()]
    require(len(matches) == 1, 'Exactly one saved drive must have this name.')
    drive = matches[0]
    require(drive.editor() == drive.saved_editor, 'Save or discard drive changes first.')
    return drive


def mounted(drive):
    require(drive.process and drive.process.poll() is None and drive.ready and drive.library
            and not drive.stopping and drive.active_letter + '\\' == drive.saved['mountPath']
            and all(drive.active.get(k) == drive.saved.get(k) for k in drive.active.keys() | drive.saved.keys()
                    if k != 'id'), 'Mount the saved library with its saved settings first.')
    return Path(drive.saved['mountPath'])


def volume(root, label):
    name, fs = c.create_unicode_buffer(261), c.create_unicode_buffer(261)
    require(kernel.GetVolumeInformationW(str(root), name, 261, None, None, None, fs, 261)
            and fs.value.casefold() in ('vsfs', 'winfsp-vsfs') and nfc(name.value) == nfc(label),
            'The mounted vsFS volume could not be verified.')


def inspect(root, items, stack):
    # Hold every component without delete sharing. Open the reparse point itself.
    path = root
    for index, component in enumerate(('', *items)):
        path = path / component
        handle = create(str(path), 0x80, 3, None, 3, 0x02200000, None)
        if handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
        stack.callback(kernel.CloseHandle, w.HANDLE(handle))
        info = path.lstat()
        if index == 0:
            device = info.st_dev
        require(info.st_dev == device and not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                and (stat.S_ISDIR(info.st_mode) or index == len(items) and stat.S_ISREG(info.st_mode)),
                'This item is outside the mounted library or is a link.')
    return path, stat.S_ISDIR(info.st_mode)


def explorer(path, directory):
    # Select a child PIDL, never invoke an item's default verb.
    shell = c.windll.shell32
    ole = c.windll.ole32
    require(ole.CoInitialize(None) >= 0, 'Explorer is unavailable.')
    with ExitStack() as stack:
        stack.callback(ole.CoUninitialize)
        def pidl(p):
            ptr = c.c_void_p()
            require(shell.SHParseDisplayName(str(p), None, c.byref(ptr), 0, None) >= 0 and ptr.value,
                    'Explorer could not locate this item.')
            stack.callback(ole.CoTaskMemFree, ptr)
            return ptr
        folder = pidl(path if directory else path.parent)
        selection = None
        if not directory:
            shell.ILFindLastID.restype = c.c_void_p
            child = c.c_void_p(shell.ILFindLastID(pidl(path)))
            require(child.value)
            selection = c.byref(child)
        require(shell.SHOpenFolderAndSelectItems(folder, int(not directory), selection, 0) >= 0,
                'Explorer could not reveal this item.')


def resolve(drive, items, reveal):
    root = mounted(drive)
    with ExitStack() as stack:
        volume(root, drive.saved['name'])
        path, directory = inspect(root, items, stack)
        mounted(drive)
        volume(root, drive.saved['name'])
        if reveal:
            explorer(path, directory)


def open_link(app, url):
    from tkinter import messagebox
    try:
        label, items = parse(url)
        drive = lookup(app, label)
        app.restore()
        app.select(drive)
        if not drive.process:
            if messagebox.askyesno('Mount saved library?', f"Mount {drive.saved['name']} to reveal this link?",
                                   default='no', parent=app.window):
                require(lookup(app, label) is drive and not drive.process)
                drive.mount(True)
                if drive.process:
                    drive.pending_link = url
            return
        resolve(drive, items, True)
    except (ValueError, OSError) as error:
        messagebox.showerror('Cannot reveal vsFS link', str(error), parent=app.window)


def copy_link(drive, kind):
    from tkinter import filedialog
    try:
        require(drive.saved, 'Save this drive first.')
        label = drive.saved['name']
        require(lookup(drive.owner, nfc(label)) is drive)
        items = ()
        if kind != 'root':
            root = mounted(drive)
            pick = filedialog.askdirectory if kind == 'folder' else filedialog.askopenfilename
            selected = pick(initialdir=str(root), parent=drive.window)
            if not selected:
                return
            items = Path(selected).relative_to(root).parts
            label, items = validate(label, items)
            require(lookup(drive.owner, label) is drive)
            resolve(drive, items, False)
        link = encode(label, items)
        drive.window.clipboard_clear()
        drive.window.clipboard_append(link)
        drive.notice.set('vsFS link copied.')
    except (ValueError, OSError) as error:
        drive.notice.set(str(error))


def register(exe, registry):
    """Offer a candidate in Default Apps, never set the scheme or UserChoice."""
    r = registry
    hive = r.HKEY_CURRENT_USER
    prog = r'Software\Classes\VainSoft.vsFS.Link'
    cap = r'Software\VainSoft\vsFS\Capabilities'
    entries = [
        (prog, '', 'URL:vsFS link'),
        (prog, 'URL Protocol', ''),
        (prog + r'\shell\open\command', '', f'"{exe}" --link "%1"'),
        (cap, 'ApplicationName', 'vsFS'),
        (cap, 'ApplicationDescription', 'Reveal saved vsFS drive links in Explorer'),
        (cap + r'\URLAssociations', 'vsfs', 'VainSoft.vsFS.Link'),
        (r'Software\RegisteredApplications', 'VainSoft.vsFS', cap)]
    for path, name, value in entries:
        try:
            with r.OpenKey(hive, path) as key:
                require(r.QueryValueEx(key, name) == (value, r.REG_SZ),
                        'Existing vsFS registration differs. No changes made.')
        except FileNotFoundError:
            pass
    for path, name, value in entries:
        with r.CreateKeyEx(hive, path, 0, r.KEY_WRITE) as key:
            r.SetValueEx(key, name, 0, r.REG_SZ, value)


def link_dialog(app):
    import tkinter as tk
    from tkinter import messagebox, ttk
    import winreg
    from gui_design import BG, button, text
    win = tk.Toplevel(app.window, bg=BG, padx=22, pady=20)
    win.title('vsFS Links')
    win.transient(app.window)
    text(win, 'Reveal a saved drive or item in Explorer', 13).pack(anchor='w')
    entry = ttk.Entry(win, width=58)
    entry.pack(fill='x', pady=12)
    entry.focus_set()

    def reveal():
        url = entry.get()
        win.destroy()
        open_link(app, url)

    def offer():
        exe = Path(__file__).resolve().with_name('vsFS.exe')
        try:
            require(exe.is_file() and c.windll.version.GetFileVersionInfoSizeW(str(exe), None),
                    'Install the updated Windows launcher beside the GUI first.')
            if messagebox.askyesno('Register vsFS?', 'List vsFS in Windows Default apps for vsfs links? '
                                    'Your current default will stay unchanged.', parent=win, default='no'):
                register(exe, winreg)
                messagebox.showinfo('Registered', 'Choose vsFS in Windows Settings → Apps → Default apps.', parent=win)
        except (ValueError, OSError) as error:
            messagebox.showerror('Cannot register', str(error), parent=win)

    entry.bind('<Return>', lambda _: reveal())
    button(win, 'Reveal in Explorer', reveal, True).pack(side='left')
    button(win, 'Register in Default apps…', offer).pack(side='right')
