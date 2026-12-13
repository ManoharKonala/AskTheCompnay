"""Chunking designs that tests/large_report.py compares with the app's own. Only "app" is used in production.

app       400-token chunks inside a heading's section; the model reads the section (up to 2048 tokens)
large     2048-token chunks with overlap, split at headings; the model reads the chunk
whole     2048-token chunks with overlap, filled across headings, so a short document is one chunk
semantic  like app, but text without headings is cut where its topic changes
"""

import re
from typing import Any

from src.ingestion.chunking import Section, build_chunks, count_tokens, markdown_sections
from src.ingestion.parsers import ConfluenceParser, validate_allowed_groups

LARGE = {"CHUNK_TOKENS": "2048", "CHUNK_OVERLAP_TOKENS": "300", "SECTION_TOKENS": "2048"}
# Read by config.py, so they must be set before the app is imported.
SETTINGS: dict[str, dict[str, str]] = {"app": {}, "large": LARGE, "whole": LARGE, "semantic": {}}
WINDOW = 3  # sentences compared on each side of a possible cut
MIN_TOPIC_TOKENS = 80


class WholeDocumentParser(ConfluenceParser):
    """Fills chunks across headings. The headings stay in the text."""

    def parse(
        self, filepath: str, allowed_groups: list[str] | None = None, filename: str | None = None
    ) -> list[dict[str, Any]]:
        with open(filepath, encoding="utf-8") as f:
            sections = markdown_sections(f.read(), "", self.redact_pii)
        units = [unit for s in sections for unit in (f"{s.path.removeprefix(' > ')}\n\n", *s.units)]
        return build_chunks([Section(filename or filepath, units)], validate_allowed_groups(allowed_groups))


def topic_cuts(vectors: Any, sizes: list[int], limit: int) -> list[int]:
    """Where to cut a list of sentences: the weakest links first, until every part fits."""

    def link(i: int) -> float:
        left, right = vectors[max(0, i - WINDOW) : i].mean(axis=0), vectors[i : i + WINDOW].mean(axis=0)
        return float(left @ right) / float((left @ left) ** 0.5 * (right @ right) ** 0.5)

    def split(start: int, end: int) -> list[int]:
        if sum(sizes[start:end]) <= limit:
            return []
        allowed = [i for i in range(start + 1, end) if min(sum(sizes[start:i]), sum(sizes[i:end])) >= MIN_TOPIC_TOKENS]
        if not allowed:
            return []
        cut = min(allowed, key=link)
        return [*split(start, cut), cut, *split(cut, end)]

    return split(0, len(sizes))


class SemanticParser(ConfluenceParser):
    """The app's parser, except that a document without headings is cut at changes of topic."""

    def __init__(self, model: Any) -> None:
        super().__init__()
        self.model = model

    def parse(
        self, filepath: str, allowed_groups: list[str] | None = None, filename: str | None = None
    ) -> list[dict[str, Any]]:
        from config import Config

        chunks = super().parse(filepath, allowed_groups, filename)
        with open(filepath, encoding="utf-8") as f:
            sections = markdown_sections(f.read(), filename or filepath, self.redact_pii)
        if len(sections) != 1 or " > " in sections[0].path or len(chunks) < 2:
            return chunks
        path, text = sections[0].path, "".join(sections[0].units).strip()
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s]
        vectors = self.model.encode(sentences, return_dense=True)["dense_vecs"]
        cuts = [0, *topic_cuts(vectors, [count_tokens(s) for s in sentences], Config.CHUNK_TOKENS), len(sentences)]
        parts = [" ".join(sentences[a:b]) for a, b in zip(cuts, cuts[1:], strict=False)]
        section = f"{path}\n\n{text}" if count_tokens(text) <= Config.SECTION_TOKENS else None
        return [
            {**chunks[0], "text_content": f"{path}\n\n{part}", "section_text": section, "chunk_index": i}
            for i, part in enumerate(parts)
        ]


def install(design: str, pipeline: Any) -> None:
    """Makes the pipeline use the design for Markdown. The other file types only follow the sizes."""
    if design == "whole":
        pipeline.parsers["confluence"] = WholeDocumentParser()
    elif design == "semantic":
        pipeline.parsers["confluence"] = SemanticParser(pipeline.model)
