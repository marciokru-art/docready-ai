"""Synthetic, offline tests for the pinned build input verification."""
import hashlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pinned_build', ROOT / 'build/fetch-runtimes-pinned.py')
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class PinnedBuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='docready-pinned-test-')
        self.cache = Path(self.temp.name)
        self.override = patch.object(build, 'CACHE', self.cache)
        self.override.start()
        self.bytes = b'synthetic-upstream-bytes'
        self.record = {'filename': 'synthetic.zip', 'size': len(self.bytes),
                       'sha256': hashlib.sha256(self.bytes).hexdigest(),
                       'url': 'https://example.invalid/synthetic.zip'}

    def tearDown(self):
        self.override.stop()
        self.temp.cleanup()

    def test_verified_cache_does_not_download(self):
        path = self.cache / self.record['filename']
        path.write_bytes(self.bytes)
        with patch.object(build.urllib.request, 'urlopen', side_effect=AssertionError('unexpected network')):
            self.assertEqual(build.obtain(self.record), path)

    def test_cache_hash_mismatch_fails_without_fallback(self):
        (self.cache / self.record['filename']).write_bytes(b'x' * len(self.bytes))
        with self.assertRaises(RuntimeError):
            build.obtain(self.record)

    def test_offline_missing_input_fails(self):
        with self.assertRaises(RuntimeError):
            build.obtain(self.record, offline=True)

    def test_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            build.obtain({**self.record, 'filename': '../escape.zip'})

    def test_non_https_source_is_rejected(self):
        with self.assertRaises(ValueError):
            build.obtain({**self.record, 'url': 'http://example.invalid/synthetic.zip'})

    def test_downloaded_hash_mismatch_removes_partial_file(self):
        with patch.object(build.urllib.request, 'urlopen', return_value=io.BytesIO(b'x' * len(self.bytes))):
            with self.assertRaises(RuntimeError):
                build.obtain(self.record)
        self.assertFalse((self.cache / 'synthetic.zip.part').exists())
        self.assertFalse((self.cache / 'synthetic.zip').exists())

    def test_oversize_download_fails_closed(self):
        with patch.object(build.urllib.request, 'urlopen', return_value=io.BytesIO(self.bytes + b'extra')):
            with self.assertRaises(RuntimeError):
                build.obtain(self.record)
        self.assertFalse((self.cache / 'synthetic.zip.part').exists())

    def test_verified_download_is_committed_to_cache(self):
        with patch.object(build.urllib.request, 'urlopen', return_value=io.BytesIO(self.bytes)):
            self.assertEqual(build.obtain(self.record).read_bytes(), self.bytes)


if __name__ == '__main__':
    unittest.main()
