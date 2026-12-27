"""Portable label and reveal tests. No registry, Explorer, drive or clipboard changes."""
from contextlib import ExitStack
import ctypes as c
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace as Box
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vsfs_links as links
from drive_icons import Registry


class Links(unittest.TestCase):
    def test_roundtrip(self):
        label = 'Cafe\u0301 Files #2'
        prefix = 'vsfs://Caf%C3%A9%20Files%20%232/'
        self.assertEqual(links.encode(label), prefix)
        for name in ('video #2.mov','budget+20%.txt','💡 ideas.md','Résumé.txt','%2F.txt'):
            url = links.encode(label, ('My Projects',name))
            self.assertTrue(url.startswith(prefix+'My%20Projects/'))
            self.assertEqual(links.parse(url), ('Café Files #2', ('My Projects', name)))
        self.assertEqual(links.parse('VSFS://Media/A+B/%252F/'), ('Media', ('A+B','%2F')))
        self.assertEqual(links.encode('A@B'), 'vsfs://A%40B/')

    def test_bad(self):
        for bad in ('file:///tmp','vsfs:///tmp','vsfs://user@Drive/','vsfs://host:8080/',
                    'vsfs://./','vsfs://../','vsfs://%2F/','vsfs://Media//'):
            with self.assertRaises(ValueError, msg=bad):
                links.parse(bad)
        for part in ('a//b','..','?','#','%00','%ZZ','%FF','%2F','%5c','%3a','%2e%2e',
                     'AUX.txt','x.','x%20','com1','._file','.DS_Store','.VolumeIcon.icns',
                     '.VSFS-pending/files','ab%0a','a:b','C:\\temp','a'*256,'a/'*257):
            with self.assertRaises(ValueError, msg=part):
                links.parse('vsfs://Media/'+part)

    def drive(self, letter):
        saved = dict(name='Media', mountPath=letter+'\\', coldPath='fixture')
        return Box(saved=saved, active=saved.copy(), ready=True, library=True, stopping=False,
                   process=Box(poll=lambda:None), active_letter=letter, editor=lambda:1, saved_editor=1)

    def test_saved_lookup(self):
        app = Box(drives=[],profile_error=False,installing=False,closing=False)
        for letter in ('L:', 'V:'):
            drive = self.drive(letter)
            app.drives = [drive]
            self.assertEqual(links.mounted(links.lookup(app,'MEDIA')).drive, letter)
            drive.active['coldPath'] = 'different'
            with self.assertRaises(ValueError):
                links.mounted(drive)
        app.drives.append(self.drive('X:'))
        with self.assertRaises(ValueError):
            links.lookup(app,'Media')
        with self.assertRaises(ValueError):
            links.lookup(app,'unknown')

    def test_reveal(self):
        d = self.drive('V:')
        with patch.object(links,'volume'), patch.object(links,'inspect',return_value=(Path('sample.exe'),False)), \
                patch.object(links,'explorer') as reveal:
            links.resolve(d, ('sample.exe',), True)
            reveal.assert_called_once_with(Path('sample.exe'),False)
            d.ready = False
            with self.assertRaises(ValueError):
                links.resolve(d, (), True)
            reveal.assert_called_once()

    def test_selection_api(self):
        shell = Mock()
        shell.SHParseDisplayName.return_value = 0
        shell.ILFindLastID.return_value = 123
        shell.SHOpenFolderAndSelectItems.return_value = 0
        def parse(path, _, ptr, *args):
            ptr._obj.value = 123
            return 0
        shell.SHParseDisplayName.side_effect = parse
        with patch.object(c.windll,'shell32',shell),patch.object(c.windll,'ole32') as ole:
            ole.CoInitialize.return_value = 0
            links.explorer(Path('V:/folder/tool.exe'), False)
            self.assertEqual(shell.SHOpenFolderAndSelectItems.call_args.args[1], 1)
            links.explorer(Path('V:/folder'), True)
            self.assertEqual(shell.SHOpenFolderAndSelectItems.call_args.args[1], 0)
            shell.ShellExecuteW.assert_not_called()

    def test_components(self):
        tmp = Path(__file__).resolve().parents[1]/'.tools'
        tmp.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp) as folder:
            root = Path(folder)
            (root/'nested').mkdir()
            (root/'nested'/'sample').write_bytes(b'fixture')
            with ExitStack() as stack:
                self.assertEqual(links.inspect(root, ('nested','sample'), stack),
                                 (root/'nested'/'sample', False))
            real = Path.lstat
            def fake(path):
                if path.name == 'nested':
                    return Box(st_dev=real(root).st_dev, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return real(path)
            with patch.object(Path,'lstat',fake), ExitStack() as stack, self.assertRaises(ValueError):
                links.inspect(root, ('nested','sample'), stack)

    def test_registration(self):
        reg = Registry()
        exe = Path('D:/Example App/vsFS.exe')
        links.register(exe,reg)
        links.register(exe,reg)
        for _, path in reg.keys:
            self.assertNotIn('UserChoice',path)
            self.assertFalse(path.lower().endswith(r'classes\vsfs'))
        with self.assertRaises(ValueError):
            links.register(Path('D:/other/vsFS.exe'),reg)
        cmd = reg.keys['user',r'Software\Classes\VainSoft.vsFS.Link\shell\open\command'][''][0]
        self.assertEqual(cmd, f'"{exe}" --link "%1"')

    def test_hidden_window_forward(self):
        import uuid
        import vsfs_tray as tray
        app = Mock()
        with patch.object(tray, 'LINK_WINDOW', 'vsFS test '+uuid.uuid4().hex), \
                patch.object(tray,'notify',return_value=False), patch.object(links,'open_link') as show:
            receiver = tray.Tray(app)
            try:
                url = links.encode('Café', ('a+b.txt',))
                self.assertTrue(tray.forward_link(url))
                show.assert_not_called()
                receiver.pending = app.restore
                receiver.drain()
                app.restore.assert_called_once()
                receiver.drain()
                show.assert_called_once_with(app, url)
            finally:
                receiver.cleanup(Box(widget=app.window))

    def test_mount_requires_consent(self):
        drive = self.drive('L:')
        drive.process = None
        drive.mount = Mock()
        app = Mock(drives=[drive], profile_error=False, installing=False, closing=False)
        with patch('tkinter.messagebox.askyesno', return_value=False) as confirm:
            links.open_link(app, 'vsfs://media/')
            confirm.assert_called_once()
            drive.mount.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
