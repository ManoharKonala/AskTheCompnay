import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import spacy
from presidio_analyzer import AnalyzerEngine
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_anonymizer import AnonymizerEngine
from unstructured.chunking.title import chunk_by_title
from unstructured.partition.auto import partition

logger = logging.getLogger(__name__)

DEFAULT_SPACY_MODEL = os.getenv("PRESIDIO_SPACY_MODEL", "en_core_web_sm")

_analyzer: Optional[AnalyzerEngine] = None
_anonymizer: Optional[AnonymizerEngine] = None
_loaded_model: Optional[str] = None


def init_presidio(
    model_name: str = DEFAULT_SPACY_MODEL, force_reload: bool = False
) -> Tuple[AnalyzerEngine, AnonymizerEngine]:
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


class BaseParser:
    def __init__(self):
        self.analyzer, self.anonymizer = init_presidio()

    def redact_pii(self, text: str) -> str:
        if not text:
            return text
        if self.analyzer is None or self.anonymizer is None:
            raise RuntimeError("Presidio PII redaction engine is not initialized.")
        results = self.analyzer.analyze(
            text=text,
            entities=["EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON", "CREDIT_CARD", "US_SSN"],
            language="en",
        )
        anonymized = self.anonymizer.anonymize(text=text, analyzer_results=results)
        return anonymized.text

    def parse(self, filepath: str) -> List[Dict[str, Any]]:
        raise NotImplementedError

class ConfluenceParser(BaseParser):
    def parse(self, filepath: str) -> List[Dict[str, Any]]:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
            
        pattern = r"(?=(?:^|\n)#+\s+)"
        sections = re.split(pattern, content)
        
        chunks = []
        chunk_idx = 0
        doc_allowed_groups = ["Public"]
        
        for section in sections:
            section = section.strip()
            if not section:
                continue
                
            acl_match = re.search(r">\s*\*\*Allowed Groups:\*\*\s*([^\n]+)", section, re.IGNORECASE)
            if acl_match:
                groups = [g.strip() for g in acl_match.group(1).split(",") if g.strip()]
                allowed_groups = groups
            else:
                allowed_groups = doc_allowed_groups
                
            # Redact PII
            redacted_section = self.redact_pii(section)
                
            chunks.append({
                "text_content": redacted_section,
                "chunk_index": chunk_idx,
                "allowed_groups": allowed_groups
            })
            chunk_idx += 1
            
        return chunks

class SlackParser(BaseParser):
    def parse(self, filepath: str) -> List[Dict[str, Any]]:
        with open(filepath, "r", encoding="utf-8") as f:
            messages = json.load(f)
            
        if not isinstance(messages, list):
            return []
            
        messages.sort(key=lambda x: float(x.get("ts", 0)))
        
        threads = []
        current_thread = []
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
                "allowed_groups": ["Public"]
            })
            
        return chunks

class ExcelCSVParser(BaseParser):
    def parse(self, filepath: str) -> List[Dict[str, Any]]:
        try:
            elements = partition(filename=filepath)
            chunks_elements = chunk_by_title(elements)
        except Exception as e:
            logger.error(f"Unstructured parsing failed for {filepath}: {e}")
            return []
            
        chunks = []
        filename_lower = os.path.basename(filepath).lower()
        allowed_groups = ["Public"]
        if "salary" in filename_lower or "payroll" in filename_lower or "financial" in filename_lower:
            allowed_groups = ["HR", "Management", "Finance"]
            logger.info(f"Assigned restricted ACLs {allowed_groups} to {filepath} based on filename heuristics.")
        else:
            logger.warning(f"File {filepath} did not match any restricted keyword heuristics. Defaulting to Public ACL.")
            
        for idx, chunk in enumerate(chunks_elements):
            text = str(chunk)
            redacted_text = self.redact_pii(text)
            chunks.append({
                "text_content": f"Table: {os.path.basename(filepath)} - Chunk {idx}\n\n{redacted_text}",
                "chunk_index": idx,
                "allowed_groups": allowed_groups
            })
            
        return chunks

class PDFParser(BaseParser):
    def parse(self, filepath: str) -> List[Dict[str, Any]]:
        try:
            # Unstructured handles OCR automatically via Tesseract/Paddle if installed
            elements = partition(filename=filepath, strategy="hi_res")
            chunks_elements = chunk_by_title(elements)
        except Exception as e:
            logger.error(f"Unstructured parsing failed for {filepath}: {e}")
            return []
            
        chunks = []
        for idx, chunk in enumerate(chunks_elements):
            text = str(chunk)
            if not text.strip():
                continue
            redacted_text = self.redact_pii(text)
            chunks.append({
                "text_content": f"Document: {os.path.basename(filepath)} - Part {idx+1}\n\n{redacted_text}",
                "chunk_index": idx,
                "allowed_groups": ["Public"]
            })
            
        return chunks

