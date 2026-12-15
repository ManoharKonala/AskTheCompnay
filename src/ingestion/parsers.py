import csv
import io
import json
import logging
import os
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import pandas as pd
import spacy
from presidio_analyzer import AnalyzerEngine
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import RecognizerResult as AnonymizerSpan
from unstructured.partition.auto import partition

from config import Config
from src.ingestion.chunking import Section, build_chunks, count_tokens, markdown_sections, split_units
from src.ingestion.names import NameRecognizer

logger = logging.getLogger(__name__)


class DocumentConflictError(ValueError):
    """The file would replace one of the same name that other groups can read."""


def validate_allowed_groups(groups: list[str] | None) -> list[str]:
    """Validate explicit ACL groups against Config.KNOWN_ACL_GROUPS. Never defaults to Public."""
    if not groups:
        raise ValueError("allowed_groups is required and must contain at least one valid group.")

    cleaned: list[str] = []
    for item in groups:
        if not isinstance(item, str):
            raise ValueError("allowed_groups entries must be strings.")
        for part in item.split(","):
            name = part.strip()
            if name:
                cleaned.append(name)

    if not cleaned:
        raise ValueError("allowed_groups is required and must contain at least one valid group.")

    known = set(Config.KNOWN_ACL_GROUPS)
    unknown = sorted(set(cleaned) - known)
    if unknown:
        raise ValueError(f"Unknown ACL group(s): {', '.join(unknown)}. Known groups: {sorted(known)}")

    # Preserve deterministic order while deduplicating
    seen = set()
    result = []
    for g in cleaned:
        if g not in seen:
            seen.add(g)
            result.append(g)
    return result

DEFAULT_SPACY_MODEL = os.getenv("PRESIDIO_SPACY_MODEL", "en_core_web_sm")

_analyzer: AnalyzerEngine | None = None
_anonymizer: AnonymizerEngine | None = None
_loaded_model: str | None = None
_names: NameRecognizer | None = None


def init_presidio(
    model_name: str = DEFAULT_SPACY_MODEL, force_reload: bool = False
) -> tuple[AnalyzerEngine, AnonymizerEngine]:
    """Starts Presidio, or raises: without redaction nothing may be stored.

    Presidio needs a spaCy model to split text into words. Names are found by Config.PII_NAME_MODEL, which is much
    better at it; "spacy" leaves them to the spaCy model (the tests do, to run without a download).
    """
    global _analyzer, _anonymizer, _loaded_model, _names
    if not force_reload and _analyzer is not None and _anonymizer is not None and _loaded_model == model_name:
        return _analyzer, _anonymizer

    if not spacy.util.is_package(model_name):
        raise RuntimeError(
            f"Required spaCy model '{model_name}' is not installed; refusing to run without PII redaction."
        )

    provider = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": model_name}],
        }
    )
    nlp_engine = provider.create_engine()
    analyzer = AnalyzerEngine(nlp_engine=nlp_engine, supported_languages=["en"])
    anonymizer = AnonymizerEngine()
    names = None
    if Config.PII_NAME_MODEL != "spacy":
        names = NameRecognizer()
        analyzer.registry.remove_recognizer("SpacyRecognizer")
        analyzer.registry.add_recognizer(names)

    _names = names
    _analyzer = analyzer
    _anonymizer = anonymizer
    _loaded_model = model_name
    return _analyzer, _anonymizer


# The small spaCy model takes title-case phrases such as "Sick Leave" for people. A phrase made only of these
# words is not a person. Words that are also names (Grant, Mark, Bill, May, Grace) must never be added.
BUSINESS_WORDS = frozenset("""
    a access allowance and annual approval architecture audit balance band batch benefit benefits bonus budget business
    calendar calls carryover change checklist claims code company compliance conduct contact control core customer data
    day days design doc document documents draft dress duty emergency employee employees enterprise equipment exit
    expense expenses for getting gift grievance guide handbook health holiday holidays hours hr in incident insurance
    interview joining key leave limits list management manager maternity meal medical minimum maximum midpoint notice
    of office onboarding order orders overtime overview part password paternity pay payroll performance period plan
    policies policy privacy probation procedure procedures process products project purchase quality quarterly quick
    rag rate rates records redressal register release remote report reports request requests restricted retention
    review risk role rules safety salary security service shift sick special standard start started steps summary
    support system target team tech the time training travel type unpaid update updates values vendor version visitor
    warehouse weekly work working
""".split())

PII_ENTITIES = ["EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON", "CREDIT_CARD", "US_SSN"]


def prepare_names(texts: Iterable[str]) -> None:
    """Optional, for speed: call it with many texts that are about to be redacted one by one."""
    init_presidio()
    if _names is not None:
        _names.prepare(texts)


def redact_pii(text: str) -> str:
    """Replaces PII with entity placeholders such as <EMAIL_ADDRESS>; fails closed without Presidio."""
    if not text:
        return text
    return _mask(text, _find_pii(text))


def _find_pii(text: str) -> list[AnonymizerSpan]:
    """PII spans in the text. Codes, amounts (M1, 140000) and known business words are not part of a PERSON."""
    analyzer, _ = init_presidio()
    spans = []
    for found in analyzer.analyze(text=text, entities=PII_ENTITIES, language="en"):
        if found.entity_type != "PERSON":
            spans.append(AnonymizerSpan(found.entity_type, found.start, found.end, found.score))
            continue
        for part in re.finditer(r"[^\s,;|]+(?:\s+[^\s,;|]+)*", _blank_codes(text[found.start:found.end])):
            if _may_be_name(part.group()):
                start = found.start + part.start()
                spans.append(AnonymizerSpan("PERSON", start, start + len(part.group()), found.score))
    return spans


def _may_be_name(text: str) -> bool:
    """No for a single letter ("Bonus group: D"), for known business words and for the customer's own words."""
    words = re.findall(r"[^\W_]+", text.lower())
    return (any(len(word) > 1 for word in words) and not set(words) <= BUSINESS_WORDS
            and " ".join(words) not in Config.PII_NEVER_NAMES)


def _blank_codes(text: str) -> str:
    """Overwrites codes and amounts with commas, keeping every offset. Longer words (jsmith42) may be names."""
    def blank(match: re.Match[str]) -> str:
        word = match.group()
        is_code = any(ch.isdigit() for ch in word) and sum(ch.isalpha() for ch in word) < 3
        return "," * len(word) if is_code else word

    return re.sub(r"\w+", blank, text)


def _mask(text: str, spans: list[AnonymizerSpan]) -> str:
    _, anonymizer = init_presidio()
    return anonymizer.anonymize(text=text, analyzer_results=spans).text


def redact_cell(header: str, value: str) -> str:
    """Redacts one table cell. It is checked alone and behind its column name, which helps with short names."""
    prefix = f"{header}: "
    spans = _find_pii(value)
    for span in _find_pii(prefix + value):
        start, end = max(span.start - len(prefix), 0), span.end - len(prefix)
        # A name may have been found across the column name and the value: then only this part of it counts.
        if end > start and (span.entity_type != "PERSON" or _may_be_name(value[start:end])):
            spans.append(AnonymizerSpan(span.entity_type, start, end, span.score))
    return _mask(value, spans)


class BaseParser:
    def __init__(self):
        self.analyzer, self.anonymizer = init_presidio()

    def redact_pii(self, text: str) -> str:
        if self.analyzer is None or self.anonymizer is None:
            raise RuntimeError("Presidio PII redaction engine is not initialized.")
        return redact_pii(text)

    def parse(
        self, filepath: str, allowed_groups: list[str] | None = None, filename: str | None = None
    ) -> list[dict[str, Any]]:
        """Chunks of a file. `filename` is the document's own name when `filepath` is a temporary copy."""
        raise NotImplementedError


class ConfluenceParser(BaseParser):
    """Markdown, split at its headings."""

    def parse(
        self, filepath: str, allowed_groups: list[str] | None = None, filename: str | None = None
    ) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        with open(filepath, encoding="utf-8") as f:
            content = f.read()
        # Allowed Groups lines inside the file are ignored: the form field is the only source of truth.
        title = filename or os.path.basename(filepath)
        return build_chunks(markdown_sections(content, title, self.redact_pii), validated_groups)


SLACK_GAP_SECONDS = 600


class SlackParser(BaseParser):
    """One section per Slack thread. Messages outside threads form a conversation until a 10-minute gap."""

    def parse(
        self, filepath: str, allowed_groups: list[str] | None = None, filename: str | None = None
    ) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        with open(filepath, encoding="utf-8") as f:
            messages = json.load(f)
        if not isinstance(messages, list):
            return []

        # A message that starts a thread carries its own timestamp as thread_ts, like its replies.
        conversations: dict[str, list[dict[str, Any]]] = {}
        loose_key, last_ts = "", 0.0
        for message in sorted(messages, key=lambda m: float(m.get("ts", 0))):
            if not message.get("text"):
                continue
            key = message.get("thread_ts")
            if not key:
                ts = float(message.get("ts", 0))
                if not loose_key or ts - last_ts >= SLACK_GAP_SECONDS:
                    loose_key = f"loose-{message.get('ts', 0)}"
                key, last_ts = loose_key, ts
            conversations.setdefault(key, []).append(message)

        sections = []
        for index, thread in enumerate(conversations.values()):
            started = float(thread[0].get("ts", 0))
            day = f", {datetime.fromtimestamp(started, UTC):%Y-%m-%d}" if started else ""
            lines = [f"User {m.get('user', 'Unknown')}: {m['text']}" for m in thread]
            prepare_names(lines)
            units = [self.redact_pii(line) + "\n" for line in lines]
            sections.append(Section(f"[Slack Conversation {index}{day}]", units))
        return build_chunks(sections, validated_groups)


def read_tables(filepath: str) -> dict[str, pd.DataFrame]:
    """Sheets of a workbook, or the single table of a CSV file, with every cell as text."""
    if filepath.lower().endswith(".xlsx"):
        return pd.read_excel(filepath, sheet_name=None, dtype=str, keep_default_na=False, engine="openpyxl")
    with open(filepath, "rb") as f:
        raw = f.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    try:
        separator = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
    except csv.Error:  # a single column has no separator to find
        separator = ","
    return {"": pd.read_csv(io.StringIO(text), sep=separator, dtype=str, keep_default_na=False)}


class ExcelCSVParser(BaseParser):
    """One line per row, each value behind its column name, so a chunk makes sense on its own."""

    def parse(
        self, filepath: str, allowed_groups: list[str] | None = None, filename: str | None = None
    ) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        try:
            tables = read_tables(filepath)
        except Exception as e:
            logger.error(f"Table parsing failed for {filepath}: {e}")
            raise

        chunks: list[dict[str, Any]] = []
        for sheet, table in tables.items():
            title = f"Table: {filename or os.path.basename(filepath)}"
            title += f" - Sheet: {self.redact_pii(sheet)}" if sheet else ""
            # A file without a header row has data in its first line, so column names are redacted too.
            names = [self.redact_pii(str(column)) for column in table.columns]
            cells_in_context = {f"{name}: {str(value).strip()}" for index, name in enumerate(names)
                                for value in table.iloc[:, index].unique()}
            prepare_names([*cells_in_context, *(cell.partition(": ")[2] for cell in cells_in_context)])
            lines: list[str] = []
            for row in table.itertuples(index=False):
                cells = [
                    f"{name}: {redact_cell(name, str(value).strip())}"
                    for name, value in zip(names, row, strict=True)
                    if str(value).strip()
                ]
                if cells:
                    lines.extend(self._row_lines(cells))
            # Rows are complete on their own: no overlap, and no section, which would only add other rows' figures.
            for part in split_units(lines, Config.CHUNK_TOKENS, 0):
                text = f"{title} - Chunk {len(chunks)}\n\n" + "".join(part).strip()
                chunks.append({"text_content": text, "section_text": None, "chunk_index": len(chunks),
                               "allowed_groups": list(validated_groups)})
        return chunks

    @staticmethod
    def _row_lines(cells: list[str]) -> list[str]:
        """The row as one line. A row too long for a chunk continues on lines that repeat its first cell."""
        line = "; ".join(cells) + "\n"
        if len(cells) == 1 or count_tokens(line) <= Config.CHUNK_TOKENS:
            return [line]
        first = cells[0] if count_tokens(cells[0]) <= Config.CHUNK_TOKENS // 4 else cells[0][:100]
        room = Config.CHUNK_TOKENS - count_tokens(first) - 1
        parts = split_units([f"{cell}; " for cell in cells[1:]], room, 0)
        return [f"{first}; {''.join(part).strip().removesuffix(';')}\n" for part in parts]


# PDF titles are guessed from the layout, so a short "section" is joined with the next one.
PDF_MIN_SECTION_TOKENS = 100
PDF_SKIPPED = {"Header", "Footer", "PageBreak", "PageNumber"}


class PDFParser(BaseParser):
    """Text under the titles that the layout model finds, with the page on which each section starts."""

    def parse(
        self, filepath: str, allowed_groups: list[str] | None = None, filename: str | None = None
    ) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        try:
            # Scanned pages go through Tesseract OCR.
            elements = partition(filename=filepath, strategy="hi_res")
        except Exception as e:
            logger.error(f"PDF parsing failed for {filepath}: {e}")
            raise
        return build_chunks(self._sections(elements, filename or os.path.basename(filepath)), validated_groups)

    def _sections(self, elements: list[Any], title: str) -> list[Section]:
        sections: list[Section] = []
        name, page, size = "", None, 0
        units: list[str] = []

        def close() -> None:
            if units:
                where = f"Document: {title}" + (f", page {page}" if page else "")
                sections.append(Section(f"{where} > {name}" if name else where, list(units)))
                units.clear()

        for element in elements:
            text = self.redact_pii(str(element).strip())
            if not text or element.category in PDF_SKIPPED:
                continue
            is_title = element.category == "Title"
            if is_title and size >= PDF_MIN_SECTION_TOKENS:
                close()
                size = 0
            if not units:
                name, page = text[:120] if is_title else "", element.metadata.page_number
            units.append(text + "\n\n")
            size += count_tokens(text)
        close()
        return sections
