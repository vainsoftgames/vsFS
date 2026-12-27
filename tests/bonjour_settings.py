"""Windows peer configuration and disabled-mode checks. No network pairing."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import vsfs_gui as gui


def wait(check):
    deadline=time.monotonic()+12
    while not check():
        window.update()
        assert time.monotonic()<deadline,drive.status.get()
        time.sleep(.05)


with tempfile.TemporaryDirectory(dir=gui.ROOT/'.tools') as temp:
    root=Path(temp)
    hot,cold=root/'hot',root/'cold'
    hot.mkdir()
    cold.mkdir()
    (cold/'read.txt').write_text('direct')
    gui.PROFILE=root/'profile.json'
    window=tk.Tk()
    window.withdraw()
    app=gui.App(window)
    drive=app.selected
    try:
        assert not drive.sharing.get() and not drive.pin.get()
        drive.hot.set(str(hot))
        drive.cold.set(str(cold))
        drive.letter.set(next(c+':' for c in 'ZYXWV' if not gui.occupied(c+':')))
        with patch.dict(os.environ,VSFS_PEER_PIN='f'*64):
            drive.mount(True)
        wait(lambda:drive.ready)
        mods=subprocess.check_output(['powershell.exe','-NoProfile','-Command',
            f'(Get-Process -Id {drive.process.pid} -ErrorAction Stop).Modules.ModuleName']).lower()
        assert b'vsfs-library.exe' in mods and b'vsfs-peer.dll' not in mods
        assert (Path(drive.active_letter+'/')/'read.txt').read_text()=='direct'
        drive.stop()
        wait(lambda:not drive.process)
        drive.cold.set(r'\\example.invalid\fixture\library')
        drive.sharing.set(True)
        drive.pin.set('invalid')
        try:
            drive.settings()
        except ValueError:
            pass
        else:
            raise AssertionError('malformed ID accepted')
        drive.pin.set('c'*64)
        with patch.object(gui.messagebox,'showerror',side_effect=AssertionError):
            drive.save()
        assert drive.saved['bonjour']
        drive.hot.set(str(root/'other'))
        assert not drive.sharing.get() and not drive.pin.get()
        drive.log_path=root/'stats.log'
        drive.peer_offset=0
        drive.log_path.write_bytes(b'PEERSTAT 2 4194304 524288 3 4 5\n')
        drive.peer_updates()
        assert '4.0 MiB received' in drive.peer_status.get()
        print('PASS disabled DLL, direct read, settings, path reset and status')
    finally:
        if drive.process:
            drive.stop()
            wait(lambda:not drive.process)
        app.exit()

