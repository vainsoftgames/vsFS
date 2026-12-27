"""Windows sync worker tests. No network shares or user profiles."""
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vsfs_sync import Publisher


class SyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT/'.tools')
        self.addCleanup(folder.cleanup)
        self.hot, self.cold = Path(folder.name)/'files', Path(folder.name)/'cold'
        self.hot.mkdir()
        self.cold.mkdir()
        self.src, self.dst = self.hot/'New Text Document.txt', self.cold/'New Text Document.txt'
        self.src.write_bytes(b'pending')
        self.p = Publisher(self.hot, self.cold)

    def test_legacy_conflict(self):
        self.dst.write_bytes(b'other')
        self.p.scan(True)
        self.assertIn('Conflict',self.p.message)
        self.assertEqual(self.dst.read_bytes(),b'other')
        self.assertEqual(self.src.read_bytes(),b'pending')
        self.assertEqual(list(self.cold.iterdir()),[self.dst])

    def test_repeat_and_remote_conflict(self):
        self.p.scan(True)
        self.assertEqual(self.dst.read_bytes(),b'pending')
        self.p = Publisher(self.hot,self.cold)
        self.src.write_bytes(b'local edit')
        self.p.scan(True)
        self.assertEqual(self.dst.read_bytes(),b'local edit')
        self.dst.write_bytes(b'remote edit')
        self.src.write_bytes(b'edit again!')
        self.p.scan(True)
        self.assertIn('Conflict',self.p.message)
        self.assertEqual(self.dst.read_bytes(),b'remote edit')
        self.dst.unlink()
        self.p.scan(True)
        self.assertIn('Conflict',self.p.message)
        self.assertFalse(self.dst.exists())

    def test_wait_retry_and_remount(self):
        with patch('vsfs_sync.time.monotonic') as clock:
            clock.return_value=0
            self.p.scan()
            self.assertFalse(self.dst.exists())
            self.cold.rmdir()
            clock.return_value=16
            self.p.scan()
            self.assertIn('Retrying',self.p.message)
            self.cold.mkdir()
            clock.return_value=33
            self.p.scan()
            self.assertEqual(self.dst.read_bytes(),b'pending')
        with patch.object(Publisher,'publish',side_effect=AssertionError('duplicate upload')):
            Publisher(self.hot,self.cold).scan()

    def test_mutation_during_copy(self):
        original = self.p.digest
        def change(src,out=None):
            value = original(src,out)
            if out:
                self.src.write_bytes(b'an edit during copy')
            return value
        with patch.object(self.p,'digest',change):
            self.p.scan(True)
        self.assertFalse(self.dst.exists())
        self.p.scan(True)
        self.assertEqual(self.dst.read_bytes(),b'an edit during copy')

    def test_verification_failure(self):
        original = self.p.digest
        def damaged(src,out=None):
            value = original(src,out)
            if out:
                out.write(b'bad')
            return value
        with patch.object(self.p,'digest',damaged):
            self.p.scan(True)
        self.assertIn('verification failed',self.p.message)
        self.assertFalse(self.dst.exists())
        self.assertEqual(list(self.cold.iterdir()),[])

    def test_install_failure_rolls_back(self):
        import vsfs_sync
        self.p.scan(True)
        self.src.write_bytes(b'next version')
        original = vsfs_sync.move_locked
        moves = []
        def refuse_second(stream, dest):
            moves.append(dest)
            if len(moves)==2:
                raise OSError('failed to install')
            original(stream,dest)
        with patch.object(vsfs_sync,'move_locked',refuse_second):
            self.p.scan(True)
        self.assertEqual(len(moves),3)
        self.assertEqual(self.dst.read_bytes(),b'pending')
        self.assertEqual(list(self.cold.iterdir()),[self.dst])
        self.p.scan(True)
        self.assertEqual(self.dst.read_bytes(),b'next version')

    def test_racing_create(self):
        import vsfs_sync
        original = vsfs_sync.move_locked
        def compete(stream, dest):
            dest.write_bytes(b'independent')
            original(stream,dest)
        with patch.object(vsfs_sync,'move_locked',compete):
            self.p.scan(True)
        self.assertEqual(self.dst.read_bytes(),b'independent')
        self.p.scan(True)
        self.assertIn('Conflict',self.p.message)

    def test_nested_and_empty(self):
        (self.hot/'nested').mkdir()
        (self.hot/'nested'/'empty').touch()
        self.p.scan(True)
        self.assertEqual((self.cold/'nested'/'empty').read_bytes(),b'')


if __name__ == '__main__':
    unittest.main()

