"""Windows process-level desktop checks with private IPC and no live profile."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def child(folder, args):
    import vsfs_instance as instance
    instance.NAME = 'Local\\vsFS.test.' + folder.name
    import vsfs_gui as gui
    import vsfs_links as links
    gui.PROFILE = folder / 'unused.json'
    original = gui.tk.Tk
    pid = str(os.getpid())

    def make_root():
        (folder / ('tk-' + pid)).touch()
        return original()

    class Probe(gui.App):
        def __init__(self, window, drive_icons):
            super().__init__(window, isolated=True)
            self.add()
            window.withdraw()
            self.hidden = True
            window.after(50, self.control)
            window.after(30000, self.exit)

        def control(self):
            if (folder / ('stop-' + pid)).exists():
                self.exit()
                return
            if (folder / 'block').exists():
                (folder / 'busy').touch()
                until = time.monotonic() + 12
                while (folder / 'block').exists() and time.monotonic() < until:
                    time.sleep(.02)
            self.window.after(50, self.control)

        def restore(self):
            super().restore()
            if len(self.drives) == 2 and self.window.state() == 'normal' and not self.hidden:
                (folder / ('shown-' + pid)).touch()

    def received(app, url):
        links.parse(url)
        with (folder / 'links').open('a', encoding='utf8') as stream:
            print(pid, url, file=stream)

    links.open_link = received
    gui.tk.Tk = make_root
    gui.App = Probe
    gui.main(args)


class DesktopTest(unittest.TestCase):
    def test_backpressure_and_shutdown(self):
        import vsfs_instance as instance
        from unittest.mock import patch
        # Use another process for election because Windows mutexes are recursive.
        name = 'Local\\vsFS.test.' + uuid.uuid4().hex
        code = """
import sys
sys.path.insert(0, sys.argv[1])
import vsfs_instance as instance
instance.NAME = sys.argv[2]
try:
    with instance.desktop(timeout=float(sys.argv[3])) as inbox:
        sys.exit(0 if inbox else 1)
except TimeoutError:
    sys.exit(2)
"""
        args = [sys.executable, '-I', '-B', '-c', code, str(ROOT), name]
        with patch.object(instance, 'NAME', name), instance.desktop() as owner:
            for _ in range(instance.CAPACITY):
                self.assertTrue(owner.send(b''))
            self.assertEqual(subprocess.run(args+['.1'], timeout=4).returncode, 2)
            self.assertEqual(owner.take(), '')
            self.assertEqual(subprocess.run(args+['.1'], timeout=4).returncode, 1)
            owner.closing()
            restarting = subprocess.Popen(args+['5'])
            time.sleep(.4)
            self.assertIsNone(restarting.poll())
        self.assertEqual(restarting.wait(7), 0)

    def test_launch(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT, prefix=uuid.uuid4().hex)
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)

        def launch(*args):
            proc = subprocess.Popen([sys.executable, '-I', '-B', __file__, str(folder), *args],
                                    cwd=folder)
            def cleanup():
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
            self.addCleanup(cleanup)
            return proc

        def until(condition):
            deadline = time.monotonic() + 15
            while not condition():
                self.assertLess(time.monotonic(), deadline, list(folder.iterdir()))
                time.sleep(.05)

        def links():
            path = folder / 'links'
            return path.read_text(encoding='utf8').splitlines() if path.exists() else []

        (folder / 'block').touch()
        clients = [launch() for _ in range(5)]
        until(lambda: (folder / 'busy').exists())
        until(lambda: sum(p.poll() is None for p in clients) == 1)
        primary, = [p for p in clients if p.poll() is None]
        self.assertTrue(all(p.returncode == 0 for p in clients if p != primary))
        urls = ['vsfs://Media/Caf%C3%A9', 'vsfs://Work/A%20B', 'vsfs://Media/']
        for url in urls:
            self.assertEqual(launch('--link', url).wait(8), 0)
        self.assertEqual(launch().wait(8), 0)
        self.assertEqual(links(), [])
        (folder / 'block').unlink()
        until(lambda: len(links()) == len(urls))
        self.assertEqual(links(), [f'{primary.pid} {url}' for url in urls])
        self.assertTrue((folder / f'shown-{primary.pid}').exists())
        self.assertEqual(len(list(folder.glob('tk-*'))), 1)
        (folder / f'stop-{primary.pid}').touch()
        self.assertEqual(primary.wait(8), 0)

        restarted = launch('--link', urls[0])
        until(lambda: len(links()) == 4)
        self.assertEqual(links()[-1], f'{restarted.pid} {urls[0]}')
        (folder / f'stop-{restarted.pid}').touch()
        self.assertEqual(restarted.wait(8), 0)


if __name__ == '__main__':
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir():
        child(Path(sys.argv[1]), sys.argv[2:])
    else:
        unittest.main(verbosity=2)
