"""No network, mounts, profile writes or installer execution."""
import bz2
import copy
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch, Mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vsfs_updates as store
import vsfs_install as setup
import vsfs_gui as gui
import vsfs_sync as sync


def pack(n):
    return n.to_bytes(8, 'little')


class Updates(unittest.TestCase):
    def setUp(self):
        (store.ROOT/'.tools').mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=store.ROOT/'.tools')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.current = store.installed()
        self.base = self.root/store.filename(self.current)
        self.base.write_bytes(b'PJ')
        data = BytesIO()
        with zipfile.ZipFile(data, 'w') as z:
            z.writestr('vsFS-Setup.exe', b'MZ' + bytes(4096))
        self.zip = data.getvalue()
        control = bz2.compress(pack(2)+pack(len(self.zip)-2)+pack(0))
        diff = bz2.compress(b'\x00\x01')
        self.delta = (b'BSDIFF40'+pack(len(control))+pack(len(diff))+pack(len(self.zip))
                      + control + diff + bz2.compress(self.zip[2:]))
        latest = dict(target=store.TARGET, version='9.0.0', filename=store.filename('9.0.0'),
                      size=len(self.zip), sha256=store.digest(self.zip), release_notes='Fixture notes',
                      download_url=store.ORIGIN+'download.php?id=10', sha256_url=store.ORIGIN+'sha256.php?id=10')
        delta = dict(algorithm='bsdiff', format_version=1, size=len(self.delta), sha256=store.digest(self.delta),
                     source_sha256=store.digest(b'PJ'), target_sha256=latest['sha256'], source_version=self.current,
                     target_version='9.0.0', download_url=store.ORIGIN+'patch-download.php?id=12')
        self.feed = dict(status='success', app=dict(slug='vsfs'), target=store.TARGET,
                         current_version=self.current, update_available=True, latest=latest, preferred_patch=delta)
        self.item = store.parse(json.dumps(self.feed), self.current)
        self.files = {delta['download_url']: self.delta, latest['download_url']: self.zip,
                      latest['sha256_url']: (latest['sha256']+'\n').encode()}
        self.requests = []
        def get(url, limit):
            self.requests.append(url)
            return self.files[url]
        fake = patch.object(store, 'get', get)
        self.real_get = store.get
        fake.start()
        self.addCleanup(fake.stop)

    def test_feed(self):
        self.assertEqual(self.item['release_notes'], 'Fixture notes')
        for key, value in [('version', self.current), ('target','mac-arm64'), ('size', True),
                           ('filename', '../file'), ('sha256_url', store.ORIGIN+'sha256.php?id=11'),
                           ('download_url','https://vainsoft.io@invalid.example/apps/download.php?id=10')]:
            bad = copy.deepcopy(self.feed)
            bad['latest'][key] = value
            with self.assertRaises(store.UpdateError):
                store.parse(json.dumps(bad), self.current)
        self.feed['preferred_patch']['source_version'] = '7.0.0'
        self.assertIsNone(store.parse(json.dumps(self.feed), self.current)['patch'])
        self.feed['update_available'] = False
        self.assertIsNone(store.parse(json.dumps(self.feed), self.current))

    def test_http(self):
        with patch('http.client.HTTPSConnection') as conn:
            for url in ['http://vainsoft.io/apps/download.php?id=1','https://x@vainsoft.io/apps/download.php?id=1',
                        store.ORIGIN+'download.php?id=1&token=123']:
                with self.assertRaises(store.UpdateError):
                    self.real_get(url, 20)
            conn.assert_not_called()
            resp = conn.return_value.getresponse.return_value
            resp.status = 302
            with self.assertRaises(store.UpdateError):
                self.real_get(self.item['download_url'], 20)
            self.assertEqual(conn.call_count, 1)
            resp.status = 200
            resp.getheader.return_value = 'identity'
            resp.length = None
            resp.read1.side_effect = [b'part', b'']
            with patch.object(store.time, 'monotonic', side_effect=[0, 60]), self.assertRaisesRegex(store.UpdateError,'timed out'):
                self.real_get(self.item['download_url'], 20)
            resp.status = 404
            with self.assertRaisesRegex(store.UpdateError, 'published'):
                self.real_get(store.feed_url(self.current), 1024)

    def test_patch(self):
        path, method = store.download(self.item, cache=self.root)
        self.assertEqual(method, 'Patch')
        self.assertEqual(path.read_bytes(), self.zip)
        self.assertNotIn(self.item['download_url'], self.requests)
        self.assertEqual(self.base.read_bytes(), b'PJ')
        with self.assertRaises(store.UpdateError):
            store.bspatch(b'PJ', self.delta, len(self.zip)-1)

    def test_fallback(self):
        self.files[self.item['patch']['download_url']] = b'bad'
        self.assertIn('fallback', store.download(self.item, cache=self.root)[1])
        self.requests.clear()
        store.download(self.item, True, self.root)
        self.base.write_bytes(b'PX')
        store.download(self.item, cache=self.root)
        self.assertNotIn(self.item['patch']['download_url'], self.requests)

    def test_mismatch(self):
        for key, replacement in [('sha256_url', b'0'*64+b'\n'), ('download_url', self.zip[:-1]),
                                 ('download_url', self.zip[:-1]+b'x')]:
            with patch.dict(self.files, {self.item[key]: replacement}), self.assertRaises(store.UpdateError):
                store.download(self.item, True, self.root)
            self.assertFalse((self.root/self.item['filename']).exists())

    def test_daily(self):
        def pref(action, now=100):
            return store.preference(action, self.root, now)
        self.assertFalse(pref('startup'))
        pref('enable')
        self.assertTrue(pref('startup'))
        self.assertFalse(pref('startup', 86499))
        self.assertTrue(pref('startup', 86500))
        pref('manual', 90000)
        self.assertFalse(pref('startup', 173000))
        pref('disable')
        self.assertFalse(pref('startup', 999999))

    def test_staged(self):
        stage = self.root/'.vsfs-pending'
        tree = stage/'files'
        tree.mkdir(parents=True)
        (stage/'source.txt').write_text('fixture')
        (tree/'empty').mkdir()
        with setup.ExitStack() as stack, self.assertRaisesRegex(store.UpdateError, 'empty staged'):
            setup.check_pending(self.root, stack)
        (tree/'empty').rmdir()
        f = tree/'draft'
        f.write_bytes(b'test')
        with setup.ExitStack() as stack, self.assertRaises(store.UpdateError):
            setup.check_pending(self.root, stack)
        receipts = stage/'receipts'
        receipts.mkdir()
        (receipts/store.digest(b'draft')).write_text(json.dumps(dict(
            version=sync.signature(f.stat()), digest=store.digest(b'test'))))
        with setup.ExitStack() as stack:
            setup.check_pending(self.root, stack)
            with setup.ExitStack() as other, self.assertRaises(store.UpdateError):
                setup.check_pending(self.root, other)
        f.write_bytes(b'new')
        with setup.ExitStack() as stack, self.assertRaises(store.UpdateError):
            setup.check_pending(self.root, stack)

    def test_handoff(self):
        path, _ = store.download(self.item, cache=self.root)
        shutil.copyfile(path, self.root/'vsFS.exe')
        with patch.object(setup,'ROOT',self.root), patch.object(setup,'trust') as trust, \
                patch.object(setup.subprocess,'Popen') as launch:
            trust.side_effect = store.UpdateError('untrusted')
            with self.assertRaises(store.UpdateError):
                setup.launch(self.item, path, [])
            launch.assert_not_called()
            trust.side_effect = None
            setup.launch(self.item, path, [])
            launch.assert_called_once()
            self.assertEqual(len(launch.call_args.args[0]), 1)
            path.write_bytes(b'tampered')
            with self.assertRaises(store.UpdateError):
                setup.launch(self.item, path, [])
            launch.assert_called_once()

    def test_native_unsigned(self):
        bad = self.root/'unsigned.exe'
        bad.write_bytes(b'MZ'+bytes(1024))
        with self.assertRaisesRegex(store.UpdateError,'publisher'):
            setup.trust(bad, bad, '9.0.0')

    def test_unsafe_archive(self):
        for name in ('../vsFS-Setup.exe', 'vsFS.exe', 'vsFS-Setup.exe:payload'):
            data = BytesIO()
            with zipfile.ZipFile(data, 'w') as archive:
                archive.writestr(name, b'MZ')
            with self.assertRaises(store.UpdateError):
                setup.extract(data.getvalue(), self.item)

    def test_launch_rechecks_checksum_and_pending(self):
        path, _ = store.download(self.item, cache=self.root)
        shutil.copyfile(path, self.root/'vsFS.exe')
        stage = self.root/'.vsfs-pending'
        (stage/'files').mkdir(parents=True)
        (stage/'source.txt').write_bytes(b'fixture')
        (stage/'files'/'new').write_bytes(b'pending')
        with patch.object(setup,'ROOT',self.root), patch.object(setup,'trust'), \
                patch.object(setup.subprocess,'Popen') as launch:
            with self.assertRaisesRegex(store.UpdateError, 'local saves'):
                setup.launch(self.item, path, [self.root])
            self.files[self.item['sha256_url']] = b'changed'
            with self.assertRaisesRegex(store.UpdateError, 'checksum'):
                setup.launch(self.item, path, [])
            launch.assert_not_called()

    def test_ui(self):
        import vsfs_tray
        window = tk.Tk()
        window.withdraw()
        self.addCleanup(window.destroy)
        with patch.object(gui, 'PROFILE', self.root/'desktop.json'), patch.object(vsfs_tray,'Tray',side_effect=OSError), \
                patch.object(store,'preference',return_value=False), patch.object(store,'check',return_value=self.item):
            app = gui.App(window)
            app.update_button.invoke()
            ui = app.updates
            ui.actions[0].invoke()
            deadline = time.monotonic()+5
            while ui.busy:
                window.update()
                self.assertLess(time.monotonic(), deadline)
            self.assertIn('Fixture notes', ui.notes.get('1.0','end'))
            setup.idle(app)
            app.selected.process = Mock()
            with self.assertRaises(store.UpdateError):
                setup.idle(app)
            app.selected.process = None
            app.selected.name.set('Edited')
            with self.assertRaises(store.UpdateError):
                setup.idle(app)


if __name__ == '__main__':
    unittest.main(verbosity=2)
