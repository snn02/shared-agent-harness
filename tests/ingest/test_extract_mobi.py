import sys
import tempfile
import types
import unittest
import io
from pathlib import Path
from unittest.mock import patch
from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[2] / "distribution/windows/payload/skills/document-ingest/scripts"
sys.path.insert(0, str(SCRIPTS))
SCRATCH = Path(__file__).resolve().parents[2] / "dist" / "test-scratch"
SCRATCH.mkdir(parents=True, exist_ok=True)


class MobiTests(unittest.TestCase):
    def test_legacy_html_and_companion_image_keep_source_context(self):
        from extract_mobi import extract_mobi
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            source = Path(root) / "example.mobi"
            source.write_bytes(b"mock-format-boundary")
            unpacked = Path(root) / "unpacked"
            (unpacked / "mobi7" / "images").mkdir(parents=True)
            picture = io.BytesIO()
            Image.new("RGB", (3, 3), "blue").save(picture, "PNG")
            (unpacked / "mobi7" / "images" / "pic.png").write_bytes(picture.getvalue())
            cover = io.BytesIO()
            Image.new("RGB", (3, 3), "green").save(cover, "PNG")
            (unpacked / "mobi7" / "images" / "cover.png").write_bytes(cover.getvalue())
            html = unpacked / "mobi7" / "book.html"
            html.write_text('<html><head><title>Legacy</title></head><body><h1 id="ch1">Chapter one</h1><p>Legacy text.</p><img src="images/pic.png" alt="Blue square"/><h1 id="ch2">Chapter two</h1><p>Second text.</p></body></html>', encoding="utf-8")
            with patch.dict(sys.modules, {"mobi": types.SimpleNamespace(extract=lambda _: (str(unpacked), str(html)))}):
                result = extract_mobi(source)
            self.assertIn("Legacy text", result.sections[0].markdown)
            self.assertIn("mobi7/book.html", result.sections[0].locator)
            self.assertEqual(len(result.sections), 2)
            self.assertTrue(result.sections[0].locator.endswith("#ch1"))
            self.assertTrue(result.sections[1].locator.endswith("#ch2"))
            self.assertIn("Second text", result.sections[1].markdown)
            self.assertEqual(result.metadata["title"], ["Legacy"])
            self.assertEqual(len(result.figures), 2)
            self.assertEqual(result.figures[0].caption, "Blue square")
            self.assertIn("../images/figure-0001.png)", result.sections[0].markdown)
            self.assertNotIn("../images/figure-0002.png)", result.sections[0].markdown)

    def test_encrypted_mobi_has_clear_error(self):
        from extract_mobi import extract_mobi
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            source = Path(root) / "encrypted.mobi"
            source.write_bytes(b"mock-format-boundary")
            def encrypted(_):
                raise RuntimeError("Book is encrypted")
            with patch.dict(sys.modules, {"mobi": types.SimpleNamespace(extract=encrypted)}):
                with self.assertRaisesRegex(ValueError, "encrypted"):
                    extract_mobi(source)


if __name__ == "__main__":
    unittest.main()
