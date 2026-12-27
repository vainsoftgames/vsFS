from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cache_model import Cache


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.source.write_bytes(b'fixture' * 100)
        self.key = Cache.digest(self.source)
        self.cache = Cache(self.root / 'hot', 1400)

    def read(self):
        with self.cache.acquire(self.source, self.key) as f:
            return f.read()

    def test_concurrent_fill_once(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            values = list(pool.map(lambda _: self.read(), range(16)))
        self.assertTrue(all(v == self.source.read_bytes() for v in values))
        self.assertEqual(self.cache.fills, 1)

    def test_failed_integrity_hidden(self):
        with self.assertRaises(OSError):
            with self.cache.acquire(self.source, '0' * 64):
                self.fail('must not expose incomplete bytes')
        self.assertEqual(list(self.cache.objects.iterdir()), [])
        self.assertEqual(list(self.cache.partial.iterdir()), [])

    def test_reference_and_pin_protection(self):
        with self.cache.acquire(self.source, self.key):
            self.assertFalse(self.cache.evict(self.key))
        self.cache.pin(self.key)
        self.assertFalse(self.cache.evict(self.key))
        self.cache.pin(self.key, False)
        self.assertTrue(self.cache.evict(self.key))
        self.assertEqual(self.source.read_bytes(), b'fixture' * 100)

    def test_oversized_rejected(self):
        self.cache.capacity = 10
        with self.assertRaises(OSError):
            self.read()
        self.assertEqual(list(self.cache.objects.iterdir()), [])

    def test_strict_offline_hit_rejected(self):
        self.read()
        self.source.unlink()
        with self.assertRaises(OSError):
            self.read()

    def test_corrupt_cache_rejected(self):
        self.read()
        (self.cache.objects / self.key).write_bytes(b'corrupted')
        with self.assertRaises(OSError):
            self.read()

    def test_invalid_digest_rejected(self):
        with self.assertRaises(ValueError):
            self.cache.evict('../source')

    def test_pressure_preserves_referenced_object(self):
        self.cache.capacity = 700
        other = self.root / 'other'
        other.write_bytes(b'x' * 700)
        key = Cache.digest(other)
        with self.cache.acquire(self.source, self.key):
            with self.assertRaises(OSError):
                with self.cache.acquire(other, key):
                    self.fail('capacity must be protected')
        with self.cache.acquire(other, key) as f:
            self.assertEqual(f.read(), b'x' * 700)
        self.assertFalse((self.cache.objects / self.key).exists())
        self.assertTrue(self.source.exists())

    def test_publish_failure_cleans_partial(self):
        with patch('cache_model.os.replace', side_effect=OSError('injected')):
            with self.assertRaises(OSError):
                self.read()
        self.assertEqual(list(self.cache.partial.iterdir()), [])
        self.assertEqual(list(self.cache.objects.iterdir()), [])
        self.assertEqual(self.read(), self.source.read_bytes())

    def test_consumer_failure_releases_reference(self):
        with self.assertRaises(RuntimeError):
            with self.cache.acquire(self.source, self.key):
                raise RuntimeError('consumer failed')
        self.assertTrue(self.cache.evict(self.key))


if __name__ == '__main__':
    unittest.main()
