import unittest
from pathlib import Path
from unittest.mock import patch

from backend.engine import ConversionConfig, ENGINE_VERSION, PRODUCT_VERSION, cache_key_material


class BrandingV2Tests(unittest.TestCase):
    def test_public_rename_keeps_210_ocr_cache_material(self):
        cfg = ConversionConfig(Path('/tmp/source.pdf'), Path('/tmp/out.md'), Path('/tmp/work'), 300, 'por', 3, 1, '', {})
        with patch('backend.engine.model_identity', return_value={'pipeline': 'selective-v1'}):
            material = cache_key_material('source', cfg)
        self.assertEqual(PRODUCT_VERSION, '2.1.1')
        self.assertEqual(ENGINE_VERSION, 4)
        self.assertEqual(material['product_version'], '2.1.0')
        self.assertEqual(material['engine_version'], 4)
        self.assertEqual(material['models'], {'pipeline': 'selective-v1'})
        self.assertTrue(material['options']['selective_retry'])


if __name__ == '__main__':
    unittest.main()
