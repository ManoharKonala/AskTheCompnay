import json
import logging
import os
import re
from typing import Any

import spacy
from presidio_analyzer import AnalyzerEngine
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_anonymizer import AnonymizerEngine
from unstructured.chunking.title import chunk_by_title
from unstructured.partition.auto import partition

from config import Config

logger = logging.getLogger(__name__)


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


def init_presidio(
    model_name: str = DEFAULT_SPACY_MODEL, force_reload: bool = False
) -> tuple[AnalyzerEngine, AnonymizerEngine]:
    """Initialize Presidio AnalyzerEngine/AnonymizerEngine fail-closed using a baked-in spaCy model."""
    global _analyzer, _anonymizer, _loaded_model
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

    _analyzer = analyzer
    _anonymizer = anonymizer
    _loaded_model = model_name
    return _analyzer, _anonymizer


PII_ENTITIES = ["EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON", "CREDIT_CARD", "US_SSN"]


def redact_pii(text: str) -> str:
    """Replaces PII with entity placeholders such as <EMAIL_ADDRESS>; fails closed without Presidio."""
    if not text:
        return text
    analyzer, anonymizer = init_presidio()
    results: list[Any] = analyzer.analyze(text=text, entities=PII_ENTITIES, language="en")
    return anonymizer.anonymize(text=text, analyzer_results=results).text


class BaseParser:
    def __init__(self):
        self.analyzer, self.anonymizer = init_presidio()

    def redact_pii(self, text: str) -> str:
        if self.analyzer is None or self.anonymizer is None:
            raise RuntimeError("Presidio PII redaction engine is not initialized.")
        return redact_pii(text)

    def parse(self, filepath: str, allowed_groups: list[str] | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError


class ConfluenceParser(BaseParser):
    def parse(self, filepath: str, allowed_groups: list[str] | None = None) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        with open(filepath, encoding="utf-8") as f:
            content = f.read()

        pattern = r"(?=(?:^|\n)#+\s+)"
        sections = re.split(pattern, content)

        chunks = []
        chunk_idx = 0

        for section in sections:
            section = section.strip()
            if not section:
                continue

            # Redact PII; in-file Allowed Groups headers are ignored (form field is the only source of truth)
            redacted_section = self.redact_pii(section)

            chunks.append({
                "text_content": redacted_section,
                "chunk_index": chunk_idx,
                "allowed_groups": list(validated_groups),
            })
            chunk_idx += 1

        return chunks


class SlackParser(BaseParser):
    def parse(self, filepath: str, allowed_groups: list[str] | None = None) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        with open(filepath, encoding="utf-8") as f:
            messages = json.load(f)

        if not isinstance(messages, list):
            return []

        messages.sort(key=lambda x: float(x.get("ts", 0)))

        threads = []
        current_thread: list[tuple[Any, Any]] = []
        last_ts = 0.0

        for msg in messages:
            user = msg.get("user", "Unknown")
            text = msg.get("text", "")
            ts_str = msg.get("ts", "0")
            ts = float(ts_str)

            if not current_thread:
                current_thread.append((user, text))
            else:
                if ts - last_ts < 600:
                    current_thread.append((user, text))
                else:
                    threads.append(current_thread)
                    current_thread = [(user, text)]
            last_ts = ts

        if current_thread:
            threads.append(current_thread)

        chunks = []
        for idx, thread in enumerate(threads):
            thread_text = []
            for user, text in thread:
                thread_text.append(f"User {user}: {text}")
            full_thread_content = "\n".join(thread_text)

            redacted_content = self.redact_pii(full_thread_content)

            chunks.append({
                "text_content": f"[Slack Conversation {idx}]\n" + redacted_content,
                "chunk_index": idx,
                "allowed_groups": list(validated_groups),
            })

        return chunks


class ExcelCSVParser(BaseParser):
    def parse(self, filepath: str, allowed_groups: list[str] | None = None) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        try:
            elements = partition(filename=filepath)
            chunks_elements = chunk_by_title(elements)
        except Exception as e:
            logger.error(f"Unstructured parsing failed for {filepath}: {e}")
            raise

        chunks = []
        for idx, chunk in enumerate(chunks_elements):
            text = str(chunk)
            redacted_text = self.redact_pii(text)
            chunks.append({
                "text_content": f"Table: {os.path.basename(filepath)} - Chunk {idx}\n\n{redacted_text}",
                "chunk_index": idx,
                "allowed_groups": list(validated_groups),
            })

        return chunks


class PDFParser(BaseParser):
    def parse(self, filepath: str, allowed_groups: list[str] | None = None) -> list[dict[str, Any]]:
        validated_groups = validate_allowed_groups(allowed_groups)
        try:
            # Unstructured handles OCR automatically via Tesseract/Paddle if installed
            elements = partition(filename=filepath, strategy="hi_res")
            chunks_elements = chunk_by_title(elements)
        except Exception as e:
            logger.error(f"Unstructured parsing failed for {filepath}: {e}")
            raise

        chunks = []
        for idx, chunk in enumerate(chunks_elements):
            text = str(chunk)
            if not text.strip():
                continue
            redacted_text = self.redact_pii(text)
            chunks.append({
                "text_content": f"Document: {os.path.basename(filepath)} - Part {idx+1}\n\n{redacted_text}",
                "chunk_index": idx,
                "allowed_groups": list(validated_groups),
            })

        return chunks

