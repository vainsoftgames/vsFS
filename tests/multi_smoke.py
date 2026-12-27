"""Simultaneous independent GUI mounts and persisted settings, only local fixtures."""
import sys
from pathlib import Path
import time
import tempfile
import tkinter as tk
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import vsfs_gui as gui


def wait(predicate):
    end=time.monotonic()+15
    while not predicate():
        window.update()
        assert time.monotonic()<end, [d.status.get() for d in manager.drives]
        time.sleep(.05)


with tempfile.TemporaryDirectory(dir=gui.ROOT/'.tools') as folder:
    root=Path(folder)
    gui.PROFILE=root/'profiles.json'
    window=tk.Tk()
    window.withdraw()
    manager=gui.App(window)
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
            assert second.ready and (Path(letters[1]+'/')/'source').read_text()=='1'
            first.mount(True)
            wait(lambda: first.ready)
        finally:
            manager.exit()
            wait(lambda: not manager.running())
        assert all(not gui.occupied(l) for l in letters[:2])
        window=tk.Tk()
        window.withdraw()
        manager=gui.App(window)
        assert [d.name.get() for d in manager.drives]==['Drive 0','Drive 1']
        assert [d.ttl.get() for d in manager.drives]==['1 minute','1 day']
        manager.exit()
        print('PASS two drives, independent sync, unmount, exit and reload')

