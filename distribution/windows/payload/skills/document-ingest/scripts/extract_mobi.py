"""Read non-DRM MOBI through the separately installed KindleUnpack-based package."""

import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import unquote, urlsplit

from defusedxml import ElementTree as ET
from lxml import html

from extract_epub import _metadata, _read_image, extract_epub, parse_html
from ingest_model import ExtractedSource, Section


MAX_UNPACKED = 500 * 1024 * 1024


def _legacy_html(path: Path, unpacked: Path) -> ExtractedSource:
    warnings: list[str] = []
    relative = path.relative_to(unpacked).as_posix()
    locator = f"mobi:generated/{relative}"
    raw = path.read_bytes()
    html_root = html.fromstring(raw, parser=html.HTMLParser(encoding="utf-8", no_network=True))
    figures = []
    seen = {}

    def resolve_image(href, alt):
        url = urlsplit(href)
        if url.scheme or url.netloc or href.startswith("/"):
            warnings.append(f"Remote MOBI image is not stored: {href}")
            return None, ""
        image = (path.parent / unquote(url.path)).resolve()
        if not image.is_relative_to(unpacked.resolve()) or not image.is_file() or image.is_symlink():
            warnings.append(f"Unresolved MOBI image at {relative}: {href}")
            return None, ""
        address = f"{locator} -> {image.relative_to(unpacked).as_posix()}"
        return _read_image(image.read_bytes(), address, alt, figures, seen, warnings), address

    title, markdown = parse_html(raw, locator, warnings, resolve_image)
    html_titles = [" ".join("".join(node.itertext()).split()) for node in html_root.xpath("//head/title")]
    metadata = {"title": html_titles[:1] or [title]} if title else {}
    for opf in path.parent.glob("*.opf"):
        try:
            parsed = _metadata(ET.parse(opf).getroot())
            if parsed:
                metadata = parsed
            break
        except Exception:
            warnings.append(f"Invalid MOBI metadata: {opf.name}")
    for image in path.parent.rglob("*"):
        if not image.is_file() or image.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
            continue
        _read_image(image.read_bytes(), f"mobi:generated/{image.relative_to(unpacked).as_posix()}",
                    "", figures, seen, warnings)
    headings = html_root.xpath("//body//h1|//body//h2")
    markers = list(re.finditer(r"(?m)^#{1,2} ", markdown))
    sections = []
    if headings and len(headings) == len(markers):
        introduction = markdown[:markers[0].start()].strip()
        if introduction:
            sections.append(Section("section-0001", "Introduction", locator, introduction, "mobi-html"))
        for number, (heading, marker) in enumerate(zip(headings, markers), 1):
            end = markers[number].start() if number < len(markers) else len(markdown)
            identifier = heading.get("id", "").strip()
            address = locator + ("#" + identifier if identifier else f" (heading {number})")
            if not identifier:
                warnings.append(f"MOBI heading has no source anchor: {number}")
            sections.append(Section(f"section-{len(sections)+1:04}",
                                    " ".join("".join(heading.itertext()).split()), address,
                                    markdown[marker.start():end].strip(), "mobi-html"))
    else:
        if headings:
            warnings.append("MOBI headings could not be separated reliably")
        sections = [Section("section-0001", title, locator, markdown, "mobi-html")]
    return ExtractedSource(sections, figures, len(sections), warnings, metadata)


def extract_mobi(path: Path, tesseract: str | None = None, ocr_langs: str = "rus+eng") -> ExtractedSource:
    if Path(path).stat().st_size > MAX_UNPACKED:
        raise ValueError("MOBI exceeds size limit")
    try:
        import mobi
    except ImportError as exc:
        raise ValueError("MOBI requires the pinned mobi package; run setup-runtime.ps1") from exc
    try:
        tempdir, processed = mobi.extract(str(path))
    except Exception as exc:
        if "encrypt" in str(exc).lower() or "drm" in str(exc).lower():
            raise ValueError("encrypted/DRM MOBI is unsupported") from exc
        raise ValueError(f"MOBI unpack failed: {exc}") from exc
    unpacked = Path(tempdir).resolve()
    intermediate = Path(processed).resolve()
    try:
        if not intermediate.is_relative_to(unpacked) or not intermediate.is_file():
            raise ValueError("MOBI unpacker returned an unsafe path")
        files = [item for item in unpacked.rglob("*") if item.is_file()]
        if any(item.is_symlink() for item in unpacked.rglob("*")):
            raise ValueError("MOBI unpacker created a link")
        if sum(item.stat().st_size for item in files) > MAX_UNPACKED:
            raise ValueError("MOBI unpacked data exceeds size limit")
        suffix = intermediate.suffix.lower()
        if suffix == ".epub":
            result = extract_epub(intermediate)
            result.sections = [replace(section, locator="mobi:generated/" + section.locator,
                                       method="mobi-epub") for section in result.sections]
            result.figures = [replace(figure, locator="mobi:generated/" + figure.locator)
                              for figure in result.figures]
        elif suffix in (".html", ".htm"):
            result = _legacy_html(intermediate, unpacked)
        elif suffix == ".pdf":
            from extract_pdf import extract_pdf
            result = extract_pdf(intermediate, tesseract, ocr_langs)
            result.sections = [replace(section, locator="mobi:generated/" + section.locator,
                                       method="mobi-pdf") for section in result.sections]
            result.figures = [replace(figure, locator="mobi:generated/" + figure.locator)
                              for figure in result.figures]
        else:
            raise ValueError(f"Unsupported MOBI output format: {suffix}")
        result.warnings.append("MOBI addresses refer to reconstructed content, not original byte offsets; verify against the original")
        return result
    finally:
        # mobi.extract creates its own temporary directory. Never remove an arbitrary returned path.
        temp_root = Path(tempfile.gettempdir()).resolve()
        if unpacked.parent == temp_root and unpacked.name.startswith("mobiex"):
            shutil.rmtree(unpacked)
