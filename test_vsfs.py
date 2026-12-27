import unittest
from vsfs import validate


class DriveValidation(unittest.TestCase):
    def setUp(self):
        self.drive = dict(schemaVersion=1, id='test', mode='read-only',
                          coldPath=r'\\nas\share\library', hotPath=r'D:\hot',
                          mountPath=r'D:\mount')

    def test_valid(self):
        validate(self.drive)

    def test_overlap(self):
        self.drive['mountPath'] = r'D:\HOT\nested'
        with self.assertRaises(ValueError):
            validate(self.drive)

    def test_mapped_cold_rejected(self):
        self.drive['coldPath'] = r'S:\library'
        with self.assertRaises(ValueError):
            validate(self.drive)

    def test_traversal(self):
        self.drive['hotPath'] = r'D:\hot\..\other'
        with self.assertRaises(ValueError):
            validate(self.drive)

    def test_invalid_id(self):
        self.drive['id'] = '../escape'
        with self.assertRaises(ValueError):
            validate(self.drive)


if __name__ == '__main__':
    unittest.main()
