"""Neutral extraction model shared by format readers and the document store."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    locator: str
    markdown: str
    method: str


@dataclass(frozen=True)
class Figure:
    id: str
    locator: str
    png: bytes
    caption: str = ""
    references: list[dict] = field(default_factory=list)

    def link(self, source: str, *, alt="", caption="", **details) -> str:
        """One stored PNG can have many independent placements."""
        anchor = f"{self.id}-ref-{len(self.references)+1:04}"
        self.references.append(dict(anchor=anchor, source=source, alt=alt, caption=caption, **details))
        path = f"../images/{self.id}.png"
        return f'<a id="{anchor}"></a>![{self.id}]({path}) [Описание]({path}.md)'


@dataclass
class ExtractedSource:
    sections: list[Section]
    figures: list[Figure]
    total_units: int
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, list[str]] = field(default_factory=dict)


def validate_coverage(extracted: ExtractedSource) -> list[str]:
    gaps = list(extracted.warnings)
    if extracted.total_units < 1:
        gaps.append("No source units were found")
    if len(extracted.sections) < extracted.total_units:
        gaps.append(f"Only {len(extracted.sections)} of {extracted.total_units} source units have sections")
    for section in extracted.sections:
        if not section.markdown.strip():
            gaps.append(f"Empty section: {section.locator}")
    return gaps
