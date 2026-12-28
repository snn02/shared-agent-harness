import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf

SCRIPTS = Path(__file__).resolve().parents[2] / "distribution/windows/payload/skills/document-ingest/scripts"
sys.path.insert(0, str(SCRIPTS))
from extract_pdf import extract_pdf

SCRATCH = Path(__file__).resolve().parents[2] / "dist" / "test-scratch"
SCRATCH.mkdir(parents=True, exist_ok=True)


class PdfTests(unittest.TestCase):
    def test_two_rasters_are_anchored_between_text_lines(self):
        import io
        from PIL import Image
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            path = Path(root) / "images.pdf"
            doc = pymupdf.open()
            page = doc.new_page()
            for y, color in [(110, "red"), (290, "blue")]:
                picture = io.BytesIO()
                Image.new("RGB", (30, 30), color).save(picture, "PNG")
                page.insert_image((72, y, 132, y + 60), stream=picture.getvalue())
            for y, word in [(70, "Before"), (220, "Middle"), (400, "After")]:
                page.insert_text((72, y), word)
            page.set_cropbox(pymupdf.Rect(40, 30, 500, 600))
            doc.save(path)
            doc.close()
            result = extract_pdf(path)
            self.assertEqual(len(result.figures), 3)
            text = result.sections[0].markdown
            positions = [text.index(t) for t in ("Before", "image-0001.png)", "Middle", "image-0002.png)", "After")]
            self.assertEqual(positions, sorted(positions))
            for figure, rgb in zip(result.figures[1:], [(255, 0, 0), (0, 0, 255)]):
                with Image.open(io.BytesIO(figure.png)) as crop:
                    self.assertEqual(crop.getpixel((8, 8)), rgb)
                self.assertEqual(figure.references[0]["placement"], "geometry")

    def test_page_locators_and_vector_warning(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            path = Path(root) / "sample.pdf"
            doc = pymupdf.open()
            first = doc.new_page()
            first.insert_text((72, 72), "First page text")
            second = doc.new_page()
            second.insert_text((72, 72), "Second page text")
            second.draw_rect(pymupdf.Rect(80, 100, 160, 140), color=(0, 0, 0))
            doc.save(path)
            doc.close()
            result = extract_pdf(path)
            self.assertEqual([s.locator for s in result.sections], ["page 1", "page 2"])
            self.assertIn("First page text", result.sections[0].markdown)
            self.assertTrue(any("page 2" in w for w in result.warnings))

    def test_two_columns_require_reading_order_review(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
            path = Path(root) / "columns.pdf"
            doc = pymupdf.open()
            page = doc.new_page()
            for i in range(3):
                page.insert_text((60, 80 + 25*i), f"Left passage {i}")
                page.insert_text((330, 80 + 25*i), f"Right passage {i}")
            doc.save(path)
            doc.close()
            result = extract_pdf(path)
            self.assertTrue(any("reading order" in warning for warning in result.warnings))


if __name__ == "__main__":
    unittest.main()
