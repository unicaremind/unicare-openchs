import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from pdf_source_inventory import inventory


class PDFSourceInventoryTests(unittest.TestCase):
    def test_inventory_decodes_compressed_cmaps_without_claiming_text(self):
        import zlib
        body = b'/Type /Page /Type /Page\n/CIDInit begincmap 1 beginbfchar endcmap'
        pdf = b'%PDF-1.7\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n' + zlib.compress(body) + b'\nendstream\n'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source.pdf'; path.write_bytes(pdf)
            result = inventory(path)
        self.assertEqual(result['decoded_streams'], 1)
        self.assertEqual(result['page_markers_in_decoded_streams'], 2)
        self.assertEqual(result['cmap_count'], 1)
        self.assertIn('not emitted', result['text_extraction'])


if __name__ == '__main__':
    unittest.main()
