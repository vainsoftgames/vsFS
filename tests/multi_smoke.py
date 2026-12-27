"""Simultaneous independent GUI mounts and persisted settings, only local fixtures."""
import sys
from pathlib import Path
import time
import tempfile
import tkinter as tk
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import vsfs_gui as gui
from drive_icons import DriveIcons, Registry, icon_path, check_preservation, ICO


def wait(predicate):
    end=time.monotonic()+15
    while not predicate():
        window.update()
        assert time.monotonic()<end, [d.status.get() for d in manager.drives]
        time.sleep(.05)


check_preservation()
with tempfile.TemporaryDirectory(dir=gui.ROOT/'.tools') as folder:
    root=Path(folder)
    gui.PROFILE=root/'profiles.json'
    window=tk.Tk()
    window.withdraw()
    registry=Registry()
    events=[]
    icons=DriveIcons(registry,events.append)
    manager=gui.App(window,icons)
    letters=[chr(i)+':' for i in range(85,67,-1) if not gui.occupied(chr(i)+':')]
    with patch.object(gui.messagebox,'showerror',side_effect=AssertionError):
        try:
            first=manager.selected
            second=manager.add()
            for i,d in enumerate(manager.drives):
                hot,cold=root/f'hot{i}',root/f'cold{i}'
                hot.mkdir()
                cold.mkdir()
                (cold/'source').write_text(str(i))
                d.hot.set(str(hot))
                d.cold.set(str(cold))
                d.letter.set(letters[i])
                d.name.set(f'Drive {i}')
                d.ttl.set(['1 minute','1 day'][i])
                d.save()
                d.mount(True)
            wait(lambda: all(d.ready for d in manager.drives))
            for letter in letters[:2]:
                assert registry.keys['user',icon_path(letter)]['']==(f'"{ICO}",0',1)
            for i,d in enumerate(manager.drives):
                path=Path(d.letter.get()+'/')
                assert (path/'source').read_text()==str(i)
                (path/'new').write_text(str(i))
                d.sync_now()
            wait(lambda: all((root/f'cold{i}'/'new').exists() for i in range(2)))
            for i in range(2):
                assert (root/f'cold{i}'/'new').read_text()==str(i)
            first.stop()
            wait(lambda: not first.process)
            assert ('user',icon_path(letters[0])) not in registry.keys
            assert ('user',icon_path(letters[1])) in registry.keys
            assert second.ready and (Path(letters[1]+'/')/'source').read_text()=='1'
            first.mount(True)
            wait(lambda: first.ready)
        finally:
            manager.exit()
            wait(lambda: not manager.running())
        assert all(not gui.occupied(l) for l in letters[:2])
        assert not registry.keys and not icons.active
        assert events.count(letters[0])==4 and events.count(letters[1])==2
        print('PASS Explorer icon lifecycle with disposable WinFsp drives and isolated registry')
        window=tk.Tk()
        window.withdraw()
        manager=gui.App(window)
        assert [d.name.get() for d in manager.drives]==['Drive 0','Drive 1']
        assert [d.ttl.get() for d in manager.drives]==['1 minute','1 day']
        manager.exit()
        print('PASS two drives, independent sync, unmount, exit and reload')

