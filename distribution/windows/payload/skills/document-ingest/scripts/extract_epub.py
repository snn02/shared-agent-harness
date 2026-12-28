"""Extract EPUB reading order, source-addressed text, metadata and images."""

import hashlib
import io
import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from defusedxml import ElementTree as ET
from lxml import html
from PIL import Image

from ingest_model import ExtractedSource, Figure, Section


MAX_ARCHIVE = 500 * 1024 * 1024
MAX_RESOURCE = 50 * 1024 * 1024
MAX_IMAGE = 25 * 1024 * 1024
CONTENT_TYPES = {"application/xhtml+xml", "text/html"}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}


def _name(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _path(base: str, href: str) -> str | None:
    url = urlsplit(href)
    if url.scheme or url.netloc or href.startswith("/"):
        return None
    result = posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(url.path)))
    if result in ("", ".", "..") or result.startswith("../") or "\\" in result:
        raise ValueError(f"Unsafe EPUB resource path: {href}")
    return result


def _xml(data: bytes, label: str):
    try:
        return ET.fromstring(data)
    except Exception as exc:
        raise ValueError(f"Invalid EPUB XML: {label}: {exc}") from exc


def _metadata(opf) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for group in opf:
        if _name(group.tag) != "metadata":
            continue
        for item in group:
            if item.tag.startswith("{http://purl.org/dc/elements/1.1/}"):
                value = " ".join("".join(item.itertext()).split())
                if value:
                    result.setdefault(_name(item.tag), []).append(value)
    return result


def _plain(node) -> str:
    return " ".join("".join(node.itertext()).split())


def _render(node, lines: list[str], warnings: list[str], locator: str) -> None:
    tag = _name(node.tag).lower()
    if tag in ("head", "script", "style"):
        return
    if tag in ("math", "svg", "audio", "video", "iframe", "object"):
        if tag != "svg":
            warnings.append(f"Unsupported {tag} at {locator}")
        if tag in ("math", "svg") and _plain(node):
            lines.append(_plain(node))
        return
    value = _plain(node)
    if re.fullmatch(r"h[1-6]", tag):
        if value:
            lines.append("#" * int(tag[1]) + " " + value)
        return
    if tag in ("p", "blockquote", "pre", "dt", "dd", "figcaption"):
        if value:
            lines.append(value)
        return
    if tag == "li":
        if value:
            lines.append("- " + value)
        return
    if tag == "table":
        for row in node.iter():
            if _name(row.tag).lower() == "tr":
                cells = [_plain(cell).replace("|", "\\|") for cell in row
                         if _name(cell.tag).lower() in ("td", "th")]
                if cells:
                    lines.append("| " + " | ".join(cells) + " |")
        return
    if tag == "img":
        if node.text:
            lines.append(node.text)
        return
    if node.text and node.text.strip():
        lines.append(" ".join(node.text.split()))
    for child in node:
        _render(child, lines, warnings, locator)
        if child.tail and child.tail.strip():
            lines.append(" ".join(child.tail.split()))


def parse_html(data: bytes, locator: str, warnings: list[str], resolve_image) -> tuple[str, str]:
    try:
        parser = html.HTMLParser(encoding="utf-8", no_network=True, recover=True)
        root = html.fromstring(data, parser=parser)
    except Exception as exc:
        raise ValueError(f"Invalid HTML at {locator}: {exc}") from exc
    bodies = root.xpath("//body")
    body = bodies[0] if bodies else root
    headings = [e for e in body.iter() if _name(e.tag).lower() in ("h1", "h2", "h3") and _plain(e)]
    titles = root.xpath("//head/title")
    title = _plain(headings[0]) if headings else (_plain(titles[0]) if titles else locator)
    # Insert into the DOM before flattening paragraphs, headings and cells.
    for _ in body.iter("svg"):
        warnings.append(f"Unsupported svg at {locator}")
    for node in body.iter("img", "image"):
        svg_image = node.tag == "image"
        if svg_image and next(node.iterancestors("svg"), None) is None:
            continue
        if any(_name(parent.tag) in ("script", "style", "object", "iframe", "audio", "video")
               for parent in node.iterancestors()):
            continue
        alt = node.get("alt", "").strip()
        frame = next(node.iterancestors("figure"), None)
        caption = frame.find("figcaption") if frame is not None else None
        label = _plain(caption) if caption is not None else ""
        href = (node.get("xlink:href") or node.get("href", "")) if svg_image else node.get("src", "")
        figure, address = resolve_image(href, alt)
        node.text = figure.link(address, alt=alt, caption=label) if figure else alt
    lines: list[str] = []
    _render(body, lines, warnings, locator)
    return title, "\n\n".join(lines)


def _read_image(raw: bytes, locator: str, caption: str, figures: list[Figure],
                seen: dict[str, Figure], warnings: list[str]) -> Figure | None:
    if len(raw) > MAX_IMAGE:
        warnings.append(f"Image exceeds size limit at {locator}")
        return
    digest = hashlib.sha256(raw).hexdigest()
    if digest in seen:
        return seen[digest]
    try:
        buffer = io.BytesIO()
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > 40_000_000:
                raise ValueError("Image has too many pixels")
            image.convert("RGB").save(buffer, "PNG")
        seen[digest] = Figure(f"figure-{len(figures)+1:04}", locator, buffer.getvalue(), caption)
        figures.append(seen[digest])
        return seen[digest]
    except (OSError, ValueError, Image.DecompressionBombError):
        warnings.append(f"Unsupported image at {locator}")


def _extract_epub(path: Path) -> ExtractedSource:
    path = Path(path)
    warnings: list[str] = []
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if len(infos) > 10_000:
            raise ValueError("EPUB has too many resources")
        names = [item.filename for item in infos if not item.is_dir()]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate EPUB resource names")
        if sum(item.file_size for item in infos) > MAX_ARCHIVE:
            raise ValueError("EPUB exceeds uncompressed size limit")
        for item in infos:
            if item.flag_bits & 1:
                raise ValueError("Encrypted ZIP entries are unsupported")
            if item.file_size > MAX_RESOURCE:
                raise ValueError(f"EPUB resource exceeds size limit: {item.filename}")
            if item.filename.startswith("/") or "\\" in item.filename or any(
                part in (".", "..") for part in item.filename.split("/")
            ):
                raise ValueError(f"Unsafe EPUB resource path: {item.filename}")
        if "META-INF/container.xml" not in names:
            raise ValueError("EPUB container.xml is missing")
        container = _xml(archive.read("META-INF/container.xml"), "container.xml")
        rootfiles = [e for e in container.iter() if _name(e.tag) == "rootfile"]
        if not rootfiles:
            raise ValueError("EPUB package path is missing")
        opf_path = rootfiles[0].get("full-path", "")
        if _path("", opf_path) != opf_path or opf_path not in names:
            raise ValueError("EPUB package file is missing or unsafe")
        opf = _xml(archive.read(opf_path), opf_path)
        metadata = _metadata(opf)
        encrypted = set()
        if "META-INF/rights.xml" in names:
            warnings.append("EPUB rights.xml requires manual rights/DRM review")
        if "META-INF/encryption.xml" in names:
            encryption = _xml(archive.read("META-INF/encryption.xml"), "encryption.xml")
            encrypted = {e.get("URI", "") for e in encryption.iter() if _name(e.tag) == "CipherReference"}
        manifest: dict[str, tuple[str, str, str]] = {}
        for group in opf:
            if _name(group.tag) == "manifest":
                for item in group:
                    if _name(item.tag) != "item":
                        continue
                    identifier = item.get("id", "")
                    resolved = _path(opf_path, item.get("href", ""))
                    if not identifier or not resolved or identifier in manifest:
                        raise ValueError("Invalid EPUB manifest item")
                    manifest[identifier] = (resolved, item.get("media-type", ""), item.get("properties", ""))
        if not manifest:
            raise ValueError("EPUB manifest is empty")
        reading_order: list[str] = []
        for group in opf:
            if _name(group.tag) == "spine":
                reading_order = [e.get("idref", "") for e in group if _name(e.tag) == "itemref"]
        if not reading_order:
            raise ValueError("EPUB spine is empty")
        sections: list[Section] = []
        figures: list[Figure] = []
        seen_images: dict[str, Figure] = {}
        used = set()
        def add_content(identifier: str, extra: bool = False) -> None:
            if identifier not in manifest:
                raise ValueError(f"Missing EPUB spine item: {identifier}")
            resource, media, props = manifest[identifier]
            if media not in CONTENT_TYPES:
                raise ValueError(f"Unsupported EPUB spine type at {resource}: {media}")
            if resource in encrypted:
                raise ValueError(f"Encrypted EPUB text is unsupported: {resource}")
            if resource not in names:
                raise ValueError(f"Missing EPUB chapter: {resource}")
            if extra:
                warnings.append(f"Content outside EPUB spine: {resource}")
            raw = archive.read(resource)
            if b"\xef\xbf\xbd" in raw:
                warnings.append(f"Possible replacement characters at {resource}")
            def resolve_image(href, alt):
                target = _path(resource, href)
                if target is None or target not in names:
                    warnings.append(f"Unresolved image at {resource}: {href}")
                    return None, ""
                if target in encrypted:
                    raise ValueError(f"Encrypted EPUB image is unsupported: {target}")
                address = f"{resource} -> {target}"
                return _read_image(archive.read(target), address, alt, figures, seen_images, warnings), address

            title, markdown = parse_html(raw, resource, warnings, resolve_image)
            sections.append(Section(f"section-{len(sections)+1:04}", title, resource,
                                    markdown, "epub"))
            used.add(identifier)
        for identifier in reading_order:
            add_content(identifier)
        for identifier, (_, media, props) in manifest.items():
            if identifier not in used and media in CONTENT_TYPES and "nav" not in props.split():
                add_content(identifier, extra=True)
        for resource, media, props in manifest.values():
            if not media.startswith("image/"):
                continue
            if resource in encrypted:
                raise ValueError(f"Encrypted EPUB image is unsupported: {resource}")
            if resource not in names:
                warnings.append(f"Missing EPUB image: {resource}")
            elif media not in IMAGE_TYPES:
                warnings.append(f"Unsupported EPUB image type at {resource}: {media}")
            else:
                _read_image(archive.read(resource), resource, "cover" if "cover-image" in props.split() else "",
                            figures, seen_images, warnings)
        if not sections:
            warnings.append("No EPUB content documents extracted")
        return ExtractedSource(sections, figures, len(reading_order), warnings, metadata)


def extract_epub(path: Path) -> ExtractedSource:
    try:
        return _extract_epub(path)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid EPUB archive: {exc}") from exc
