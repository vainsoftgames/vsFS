import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import time
import ctypes
import json
import socket
from contextlib import ExitStack
import tempfile
import tkinter as tk
import vsfs_gui as gui

window=tk.Tk()
window.withdraw()
manager=gui.App(window)
app=manager.selected
letter=next((chr(n)+':' for n in range(86,91) if not gui.occupied(chr(n)+':')),None)
assert letter, 'No unused test drive letter'
app.letter.set(letter)
try:
    app.mount()
    assert app.process is not None
    deadline=time.monotonic()+15
    while 'Test drive mounted' not in app.status.get():
        window.update()
        assert app.process is not None, app.status.get()
        assert time.monotonic()<deadline, app.status.get()
        time.sleep(.05)
    assert (Path(letter+'/')/'fixture.bin').read_bytes()==b'vsFS cached fixture\n'
    app.stop()
    deadline=time.monotonic()+15
    while app.process:
        window.update()
        assert time.monotonic()<deadline, app.status.get()
        time.sleep(.05)
    assert app.status.get()=='Test drive unmounted',app.status.get()
    print('PASS: GUI starts, mounts selected letter, reads fixture, and unmounts')
    def until(done,timeout=15):
        deadline=time.monotonic()+timeout
        while not done():
            window.update()
            assert time.monotonic()<deadline, app.status.get()
            time.sleep(.05)
    def shutdown():
        if app.process:
            app.stop()
            until(lambda: app.process is None)
    def published(path, expected):
        if app.publisher.message != 'No pending uploads':
            return False
        try:
            return path.read_bytes()==expected
        except (FileNotFoundError, PermissionError):
            # The publisher renames the previous version before installing the new one.
            return False
    with ExitStack() as resources:
        run=resources.enter_context(tempfile.TemporaryDirectory(dir=gui.ROOT/'.tools'))
        resources.callback(shutdown)
        cold,hot=Path(run)/'cold',Path(run)/'hot'
        gui.PROFILE=Path(run)/'profile.json'
        app.name.set('Media \u2605')
        app.hot.set(str(hot))
        app.cold.set(str(cold))
        app.save()
        assert json.loads(gui.PROFILE.read_text())['name']==app.name.get()
        for name in (' ', 'a:b', 'x'*33, '\U0001f44d'*17):
            try:
                gui.definition(str(hot),str(cold),letter,name)
            except ValueError:
                continue
            raise AssertionError(name)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0))
            listener.listen()
            listener.settimeout(5)
            app.cold.set(f'nfs://127.0.0.1:{listener.getsockname()[1]}/export')
            app.library_button.invoke()
            with listener.accept()[0]:
                until(lambda: 'Connecting to COLD' in app.status.get())
                start=time.monotonic()
                app.stop_button.invoke()
                until(lambda: app.process is None)
                assert time.monotonic()-start<3 and not gui.occupied(letter)
            app.cold.set(str(cold))
            print('PASS: canceled stalled NFS connection')
        app.library_button.invoke()
        until(lambda: app.process is None)
        assert 'COLD' in app.status.get(), app.status.get()
        cold.mkdir()
        hot.mkdir()
        (cold/'example.txt').write_text('from the library')
        app.library_button.invoke()
        until(lambda: 'Library mounted' in app.status.get() or app.process is None)
        assert app.process,app.status.get()
        label=ctypes.create_unicode_buffer(64)
        assert ctypes.windll.kernel32.GetVolumeInformationW(letter+'\\',label,64,None,None,None,None,0)
        assert label.value==app.name.get(),repr(label.value)
        print('PASS: Windows volume name')
        assert manager.tray and manager.tray.hwnd and manager.tray.data.icon
        shell_available=manager.tray.available
        if not shell_available:
            manager.close()
            assert not manager.hidden and app.process.poll() is None
            print('PASS: taskbar fallback (no Explorer shell). Simulating tray registration.')
            manager.tray.available=True
        try:
            import vsfs_tray
            manager.close()
            assert window.state()=='withdrawn' and app.process.poll() is None
            ctypes.windll.user32.PostMessageW(ctypes.c_void_p(manager.tray.hwnd),vsfs_tray.CALLBACK,1,0x202)
            until(lambda: not manager.hidden)
            assert window.state()=='normal'
            print('PASS: tray restore')
        finally:
            manager.tray.available=shell_available
        assert (Path(letter+'/')/'example.txt').read_text()=='from the library'
        assert len(list(hot.glob('.vsfs-[0-9]*/*')))==1
        (Path(letter+'/')/'created.txt').write_text('local only')
        assert not (cold/'created.txt').exists()
        assert app.publisher, app.sync_status.get()
        (Path(letter+'/')/'example.txt').write_text('updated')
        app.sync_button.invoke()
        until(lambda: published(cold/'example.txt',b'updated') and published(cold/'created.txt',b'local only'))
        assert (cold/'created.txt').read_text()=='local only'
        until(lambda: app.sync_status.get()=='No pending uploads')
        print('PASS: manual sync of new and edited files')
        with (Path(letter+'/')/'created.txt').open('r+b',buffering=0) as f:
            for data in [b'first edit',b'other edit']:
                f.seek(0)
                f.write(data)
                app.sync_button.invoke()
                until(lambda: published(cold/'created.txt',data))
                until(lambda: app.sync_status.get()=='No pending uploads')
        print('PASS: same-size updates synced on an open stream')
        (Path(letter+'/')/'created.txt').write_text('automatic edit')
        manager.hide()
        until(lambda: published(cold/'created.txt',b'automatic edit'),30)
        manager.restore()
        print('PASS: background edit uploaded while hidden')
        app.stop_button.invoke()
        until(lambda: app.process is None)
        assert app.status.get()=='Library unmounted',app.status.get()
        app.library_button.invoke()
        until(lambda: app.ready or app.process is None)
        assert app.ready
        from unittest.mock import patch
        with patch.object(vsfs_tray, 'track', return_value=4) as select_exit:
            ctypes.windll.user32.PostMessageW(ctypes.c_void_p(manager.tray.hwnd),vsfs_tray.CALLBACK,1,0x205)
            until(lambda: app.process is None)
            select_exit.assert_called_once()
            assert manager.closing
        assert not gui.occupied(letter) and (not manager.tray or not manager.tray.hwnd)
        print('PASS: GUI reports missing COLD, recovers, mounts real folders and unmounts')
finally:
    if app.process:
        app.stop()
        app.process.wait(timeout=10)
    if not manager.closing: window.destroy()
