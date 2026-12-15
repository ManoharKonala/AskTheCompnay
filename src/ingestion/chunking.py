"""Splits text into small chunks to search and larger sections to read.

A search vector blurs when a chunk covers many topics, while the model needs the surrounding text to answer.
So every chunk is small, starts with the path of headings above it, and, when its section was split, also
carries that section for the model to read.
"""
import re
from collections.abc import Callable, Iterable
from itertools import chain
from math import ceil
from typing import Any, NamedTuple

from config import Config

_WORD = re.compile(r"\w+|[^\w\s]")
# Where to cut text that is too long, best first: paragraph, line, sentence, word.
_BREAKS = [re.compile(p) for p in (r"\n[ \t]*\n\s*", r"\n", r"(?<=[.!?。।])\s+", r"\s+")]
_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_MAX_HEADING_CHARS = 120
# Headings written without #, as in text from Word: an underlined line, a numbered clause title, a bold line, capitals.
_UNDERLINE = re.compile(r" {0,3}(={3,}|-{3,})[ \t]*$")
_NUMBERED = re.compile(r"(?:(clause|section|article|part)[ \t]+)?(\d{1,3}(?:\.\d{1,3})*)\.?[ \t]+(\S.*)", re.I)
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_CODE_WORD = re.compile(r"[A-Z]+-\d")
_MAX_HEADING_WORDS = 10


class Section(NamedTuple):
    """Units of text that belong together. A unit (paragraph, code block, message) is only cut when too long."""
    path: str
    units: list[str]


def count_tokens(text: str) -> int:
    """Cautious estimate of BGE-M3 tokens, so that splitting does not need the tokenizer.

    English words average about 1.3 tokens. Other scripts use more per letter and are counted per letter.
    """
    return sum(ceil(len(word) / 5) if word.isascii() else len(word) for word in _WORD.findall(text))


def cut_text(text: str, limit: int) -> list[str]:
    """Pieces of at most `limit` tokens that join back to exactly `text`."""
    if count_tokens(text) <= limit:
        return [text]
    for pattern in _BREAKS:
        cuts = [0, *(m.end() for m in pattern.finditer(text) if 0 < m.end() < len(text)), len(text)]
        if len(cuts) > 2:
            # Join neighbours again while they fit, so that a long text is not cut into single sentences.
            return [
                piece
                for part in _merge([text[a:b] for a, b in zip(cuts, cuts[1:], strict=False)], limit)
                for piece in cut_text(part, limit)
            ]
    return [text[i:i + limit] for i in range(0, len(text), limit)]


def _merge(parts: Iterable[str], limit: int) -> list[str]:
    merged: list[str] = []
    size = 0
    for part in parts:
        tokens = count_tokens(part)
        if merged and size + tokens <= limit:
            merged[-1] += part
            size += tokens
        else:
            merged.append(part)
            size = tokens
    return merged


def _is_code(unit: str) -> bool:
    return _FENCE.match(unit) is not None


def _is_table(unit: str) -> bool:
    lines = unit.splitlines()
    return len(lines) > 2 and "|" in lines[0] and "-" in lines[1] and set(lines[1].strip()) <= set("|-: \t")


def _fit(unit: str, limit: int) -> list[str]:
    """Cuts one unit that is too long. Parts of a table repeat its heading; parts of a code block are fenced."""
    if count_tokens(unit) <= limit:
        return [unit]
    lines = unit.rstrip().splitlines(keepends=True)
    if _is_table(unit):
        head, rows = "".join(lines[:2]), lines[2:]
        room = limit - count_tokens(head)
        if room > limit // 4:
            return [head + part for part in _merge((p for row in rows for p in cut_text(row, room)), room)]
    if _is_code(unit) and len(lines) > 2:
        fence = lines[0].strip()[:3]
        room = limit - count_tokens(lines[0]) - 2 * len(fence)
        if room > limit // 4:
            body = "".join(lines[1:-1] if _FENCE.match(lines[-1]) else lines[1:])
            return [f"{lines[0]}{part.rstrip()}\n{fence}\n" for part in cut_text(body, room)]
    return cut_text(unit, limit)


def _tail(unit: str, limit: int) -> str:
    """The last sentences of a unit, at most `limit` tokens. Code and tables are never repeated in part."""
    if _is_code(unit) or _is_table(unit):
        return unit if count_tokens(unit) <= limit else ""
    starts = [0, *(m.end() for pattern in _BREAKS[:3] for m in pattern.finditer(unit))]
    return next((unit[s:] for s in sorted(starts) if count_tokens(unit[s:]) <= limit), "")


def split_units(units: Iterable[str], limit: int, overlap: int) -> list[list[str]]:
    """Packs units into groups of at most `limit` tokens; each group repeats the end of the one before."""
    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for unit in chain.from_iterable(_fit(whole, limit - overlap) for whole in units):
        tokens = count_tokens(unit)
        if current and size + tokens > limit:
            groups.append(current)
            tail = _tail(current[-1], overlap)
            current, size = ([tail], count_tokens(tail)) if tail.strip() else ([], 0)
        current.append(unit)
        size += tokens
    if current:
        groups.append(current)
    return groups


def build_chunks(sections: Iterable[Section], groups: list[str], overlap: int | None = None) -> list[dict[str, Any]]:
    """Chunks to search, in document order. `section_text` is set when the section has more than one chunk."""
    overlap = Config.CHUNK_OVERLAP_TOKENS if overlap is None else overlap
    chunks: list[dict[str, Any]] = []
    for section in sections:
        for part in split_units(section.units, Config.SECTION_TOKENS, overlap):
            pieces = split_units(part, Config.CHUNK_TOKENS, overlap)
            for piece in pieces:
                chunks.append({
                    "text_content": f"{section.path}\n\n{''.join(piece).strip()}".strip(),
                    "section_text": f"{section.path}\n\n{''.join(part).strip()}".strip() if len(pieces) > 1 else None,
                    "chunk_index": len(chunks),
                    "allowed_groups": list(groups),
                })
    return chunks


def _short_title(text: str) -> bool:
    """Few words, some letters, and no punctuation that would end a sentence or introduce a list."""
    return (
        len(text.split()) <= _MAX_HEADING_WORDS
        and any(ch.isalpha() for ch in text)
        and not text.rstrip().endswith((".", ",", ";", ":", "!", "?"))
    )


def _implicit_heading(lines: list[str], index: int) -> tuple[str, int, str] | None:
    """(style, depth, name) when a line is a heading written without #.

    Only a short line at the start of a paragraph counts. Numbered steps ("1. Open the valve"), labels such as
    "**Note:**", table rows and codes such as "SOP-1001" are not headings.
    """
    line = lines[index].strip()
    if not line or (index and lines[index - 1].strip()) or "|" in line or len(line) > _MAX_HEADING_CHARS:
        return None
    below = lines[index + 1] if index + 1 < len(lines) else ""
    underline = _UNDERLINE.match(below.rstrip())
    is_item = line.startswith(("-", "*", "+", ">")) or _NUMBERED.fullmatch(line)
    if underline and not is_item and not _FENCE.match(line):
        return "#", 1 if underline[1][0] == "=" else 2, line
    bold = _BOLD.fullmatch(line)
    if bold:
        return ("bold", 1, bold[2].strip()) if _short_title(bold[2]) else None
    numbered = _NUMBERED.fullmatch(line)
    if numbered:
        number, name = numbered[2], numbered[3]
        following = next((text.strip() for text in lines[index + 1:] if text.strip()), "")
        named = bool(numbered[1]) or name.isupper() or all(w[0].isupper() for w in name.split() if len(w) > 3)
        if _short_title(name) and (named or following.startswith(f"{number}.1")):
            return "numbered", number.count(".") + 1, line
        return None
    letters = [ch for ch in line if ch.isalpha()]
    if len(letters) >= 4 and line.isupper() and _short_title(line) and not _CODE_WORD.search(line):
        return "capitals", 1, line
    return None


def markdown_sections(text: str, title: str, redact: Callable[[str], str] = str) -> list[Section]:
    """One section per heading, with the headings above it in the path. `#` inside a code block is not a heading.

    Headings written without # count too (see `_implicit_heading`). The style seen first is the outermost. A bold or
    capital first line is the title of the document, above all other headings.
    """
    sections: list[Section] = []
    path: list[tuple[int, str]] = []
    blocks: list[str] = []
    fence = ""

    def close(next_level: int) -> None:
        # A heading followed by a deeper one has no text of its own; the deeper sections name it in their path.
        if any(block.strip() for block in blocks) or (path and next_level <= path[-1][0]):
            names = (name for _, name in path if name)
            sections.append(Section(" > ".join([title, *names]), [redact(block) for block in blocks]))
        blocks.clear()

    def redact_heading(name: str, below: str) -> str:
        # Names are recognised better in context, so the heading is checked together with the line below it.
        checked, separator, _ = redact(f"{name}\n\n{below.strip()}").partition("\n\n")
        return checked if separator else redact(name)

    def start(level: int, name: str, index: int) -> None:
        close(level)
        while path and path[-1][0] >= level:
            path.pop()
        below = next((text for text in lines[index:index + 3] if text.strip()), "")
        path.append((level, redact_heading(name, below)))

    open_block = False
    lines = text.splitlines(keepends=True)
    styles: list[str] = []  # styles of headings written without #, outermost first
    skip = -1  # the line under an underlined heading
    for index, line in enumerate(lines):
        if index == skip:
            continue
        marker = _FENCE.match(line)
        if fence:
            blocks[-1] += line
            if marker and marker[1].startswith(fence) and not line.strip().strip(fence[0]):
                fence, open_block = "", False
            continue
        if marker:
            fence = marker[1]
            blocks.append(line)
            continue
        heading = _HEADING.match(line.rstrip())
        if heading:
            name = (heading[2] or "").strip()
            if name.rstrip("#").endswith(" "):  # "## Leave ##", but not "C#"
                name = name.rstrip("#").rstrip()
            long = len(name) > _MAX_HEADING_CHARS
            start(len(heading[1]), name[:_MAX_HEADING_CHARS], index + 1)
            if long:  # a paragraph styled as a heading: keep all of it as text
                blocks.append(name + "\n")
            open_block = False
            continue
        implicit = None if open_block else _implicit_heading(lines, index)
        if implicit:
            style, depth, name = implicit
            if style == "#":
                level, skip = depth, index + 1
            elif style != "numbered" and not path and not sections and not any(block.strip() for block in blocks):
                level = 0  # the title of the document
            else:
                if style not in styles:
                    styles.append(style)
                level = 7 + 10 * styles.index(style) + depth - 1
            start(level, name, index + 1 + (style == "#"))
            open_block = False
            continue
        if open_block or (blocks and not line.strip()):
            blocks[-1] += line
        else:
            blocks.append(line)
        open_block = bool(line.strip())
    close(0)
    return sections
