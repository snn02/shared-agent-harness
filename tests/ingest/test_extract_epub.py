import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[2] / "distribution/windows/payload/skills/document-ingest/scripts"
sys.path.insert(0, str(SCRIPTS))

SCRATCH = Path(__file__).resolve().parents[2] / "dist" / "test-scratch"
SCRATCH.mkdir(parents=True, exist_ok=True)


def make_epub(path: Path, *, missing_chapter=False, encrypted=False, missing_image=False, direct_text=False):
    picture = io.BytesIO()
    Image.new("RGB", (3, 3), "red").save(picture, "PNG")
    container = b'''<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
      <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'''
    opf = b'''<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Demo source</dc:title>
      <dc:creator>Example Author</dc:creator><dc:language>en</dc:language><dc:identifier>demo-1</dc:identifier></metadata>
      <manifest><item id="one" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
      <item id="two" href="chapter2.xhtml" media-type="application/xhtml+xml"/>
      <item id="pic" href="images/pic.png" media-type="image/png"/></manifest>
      <spine><itemref idref="two"/><itemref idref="one"/></spine></package>'''
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", opf)
        archive.writestr("OEBPS/chapter2.xhtml", '''<html xmlns="http://www.w3.org/1999/xhtml"><body>
          <h1 id="second">Second</h1><p>Second chapter text.</p><table><tr><td>A</td><td>B</td></tr></table>
          <img src="images/pic.png" alt="Red square"/></body></html>''')
        if not missing_chapter:
            start = "Opening text. " if direct_text else ""
            archive.writestr("OEBPS/chapter1.xhtml", f'<html><body>{start}<h1>First</h1><p>First chapter text.</p></body></html>')
        if not missing_image:
            archive.writestr("OEBPS/images/pic.png", picture.getvalue())
        if encrypted:
            archive.writestr("META-INF/encryption.xml", '''<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <EncryptedData><CipherData><CipherReference URI="OEBPS/chapter1.xhtml"/></CipherData></EncryptedData></encryption>''')


class EpubTests(unittest.TestCase):
    def test_inline_repeat_caption_and_svg_raster(self):
        from extract_epub import parse_html
        from ingest_model import Figure
        fig = Figure("figure-0001", "chapter", b"x")
        warnings = []
        _, text = parse_html(
            b'<body><p>start<img src="one" alt="alt"/>end</p><figure><img src="two"/>'
            b'<figcaption>Plate one</figcaption></figure><svg><image xlink:href="three"/></svg></body>',
            "chapter", warnings, lambda href, alt: (fig, href))
        self.assertIn('start<a id="figure-0001-ref-0001"', text)
        self.assertIn('.png.md)end', text)
        self.assertEqual(text.count(".png.md)"), 3)
        self.assertEqual([r["source"] for r in fig.references], ["one", "two", "three"])
        self.assertEqual(fig.references[0]["alt"], "alt")
        self.assertEqual(fig.references[1]["caption"], "Plate one")
        self.assertTrue(any("svg" in w.lower() for w in warnings))

    def test_spine_order_metadata_image_and_source_locations(self):
        from extract_epub import extract_epub
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            source = Path(root) / "demo.epub"
            make_epub(source)
            result = extract_epub(source)
            self.assertEqual(len(result.sections), 2)
            self.assertIn("Second chapter text", result.sections[0].markdown)
            self.assertIn("A | B", result.sections[0].markdown)
            self.assertIn("chapter2.xhtml", result.sections[0].locator)
            self.assertIn("chapter1.xhtml", result.sections[1].locator)
            self.assertEqual(result.metadata["title"], ["Demo source"])
            self.assertEqual(result.metadata["creator"], ["Example Author"])
            self.assertEqual(len(result.figures), 1)
            self.assertIn("chapter2.xhtml", result.figures[0].locator)
            self.assertEqual(result.figures[0].caption, "Red square")
            self.assertIn("../images/figure-0001.png)", result.sections[0].markdown)
            self.assertEqual(result.warnings, [])

    def test_missing_spine_resource_is_an_error(self):
        from extract_epub import extract_epub
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            source = Path(root) / "broken.epub"
            make_epub(source, missing_chapter=True)
            with self.assertRaisesRegex(ValueError, "chapter1.xhtml"):
                extract_epub(source)

    def test_missing_image_is_partial_and_encrypted_text_rejected(self):
        from extract_epub import extract_epub
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            source = Path(root) / "partial.epub"
            make_epub(source, missing_image=True)
            result = extract_epub(source)
            self.assertTrue(any("pic.png" in warning for warning in result.warnings))
            make_epub(source, encrypted=True)
            with self.assertRaisesRegex(ValueError, "Encrypted"):
                extract_epub(source)

    def test_direct_body_text_is_not_lost(self):
        from extract_epub import extract_epub
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            source = Path(root) / "direct.epub"
            make_epub(source, direct_text=True)
            result = extract_epub(source)
            self.assertIn("Opening text.", result.sections[1].markdown)

    def test_corrupt_archive_has_actionable_error(self):
        from extract_epub import extract_epub
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            source = Path(root) / "bad.epub"
            source.write_bytes(b"not a zip")
            with self.assertRaisesRegex(ValueError, "Invalid EPUB archive"):
                extract_epub(source)


if __name__ == "__main__":
    unittest.main()
