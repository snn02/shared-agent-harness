"""Extract DOCX body blocks in document order without assuming page numbers."""

import hashlib
import io
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from PIL import Image

from ingest_model import ExtractedSource, Figure, Section


def extract_docx(path: Path) -> ExtractedSource:
    document = Document(path)
    headings: list[str] = []
    sections: list[Section] = []
    figures: list[Figure] = []
    warnings: list[str] = []
    seen_images: dict[str, Figure] = {}
    lines: list[str] = []
    title = "Document"
    locator = "body"
    block_no = 0

    def flush() -> None:
        nonlocal lines
        if lines:
            sections.append(Section(f"section-{len(sections)+1:04}", title, locator,
                                    "\n\n".join(lines), "docx"))
            lines = []

    def image_link(blip, place: str) -> str:
        rel = blip.get(qn("r:embed"))
        if not rel or rel not in document.part.related_parts:
            warnings.append(f"Unresolved image at {place}")
            return ""
        data = document.part.related_parts[rel].blob
        digest = hashlib.sha256(data).hexdigest()
        if digest not in seen_images:
            try:
                buffer = io.BytesIO()
                with Image.open(io.BytesIO(data)) as image:
                    image.convert("RGB").save(buffer, format="PNG")
            except (OSError, ValueError, Image.DecompressionBombError):
                warnings.append(f"Unsupported image at {place}")
                return ""
            seen_images[digest] = Figure(f"figure-{len(figures)+1:04}", place, buffer.getvalue())
            figures.append(seen_images[digest])
        return seen_images[digest].link(place)

    def paragraph_text(element, place):
        # Visit run children in order, even when a drawing splits a single run.
        parts = []
        for node in element.iter():
            if node.tag == qn("a:blip"):
                parts.append(image_link(node, place))
            elif node.tag == qn("w:t"):
                parts.append(node.text or "")
            elif node.tag == qn("w:tab"):
                parts.append("\t")
            elif node.tag in (qn("w:br"), qn("w:cr")):
                parts.append("\n")
        return "".join(parts).strip()

    def table_rows(table, place, depth=0):
        if depth > 10:
            warnings.append(f"Nested table exceeds depth 10 at {place}")
            return
        # Physical XML cells avoid double-counting merged cells.
        for r, row in enumerate(table.findall(qn("w:tr")), 1):
            cells = []
            for c, cell in enumerate(row.findall(qn("w:tc")), 1):
                address = f"{place}, row {r}, cell {c}"
                parts = []
                for i, child in enumerate(cell, 1):
                    if child.tag == qn("w:p"):
                        parts.append(paragraph_text(child, f"{address}, item {i}"))
                    elif child.tag == qn("w:tbl"):
                        parts.extend(table_rows(child, f"{address}, table {i}", depth+1))
                cells.append(" ".join(filter(None, parts)).replace("|", "\\|"))
            yield "| " + " | ".join(cells) + " |"

    for child in document.element.body.iterchildren():
        if child.tag not in (qn("w:p"), qn("w:tbl")):
            if child.tag != qn("w:sectPr"):
                warnings.append(f"Unsupported DOCX body element: {child.tag}")
            continue
        block_no += 1
        if child.tag == qn("w:tbl"):
            lines.extend(table_rows(child, f"{locator}, table block {block_no}"))
            continue
        paragraph = Paragraph(child, document)
        style = paragraph.style.name or ""
        if style.startswith("Heading "):
            flush()
            try:
                level = int(style.split()[-1])
            except ValueError:
                level = 1
            headings = headings[:max(0, level - 1)] + [paragraph.text.strip()]
            title = paragraph.text.strip() or f"Heading at block {block_no}"
            locator = " / ".join(headings) + f" (block {block_no})"
        text = paragraph_text(child, f"{locator}, block {block_no}")
        if text:
            lines.append(("#" * min(6, len(headings)) + " " if style.startswith("Heading ") else "") + text)
        for marker in ("footnoteReference", "endnoteReference", "oMath", "object", "altChunk"):
            if any(e.tag == qn(f"w:{marker}") for e in child.iter()):
                warnings.append(f"Unsupported {marker} at block {block_no}")
    flush()
    for part in ("header", "footer"):
        if any(getattr(section, part).paragraphs for section in document.sections):
            # python-docx exposes an empty default paragraph even when no content exists.
            if any(p.text.strip() for section in document.sections for p in getattr(section, part).paragraphs):
                warnings.append(f"{part} text not extracted")
    if not sections:
        sections.append(Section("section-0001", title, locator, "", "docx"))
    return ExtractedSource(sections, figures, len(sections), warnings)
