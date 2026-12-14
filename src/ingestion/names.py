"""Finds people's names with GLiNER, as a recognizer for Presidio.

A name filter fails in two ways: a missed name is a privacy breach, and a business word taken for a name is an answer
that nobody can find again. GLiNER finds whatever its labels describe. Asked for "person" it also hides "full-time
employees" and "safety officer", and with them who a rule is for. So the label asks for names, and the others offer it a
better choice for roles, groups, places and products. tests/privacy_report.py measures both and compares labels.
"""
import logging
import re
from collections.abc import Iterable
from typing import Any

from presidio_analyzer import EntityRecognizer, RecognizerResult

from config import Config
from src.ingestion.chunking import cut_text

logger = logging.getLogger(__name__)

# The first label is the one that gets hidden.
LABELS = ["first name or last name of a person", "job title", "group of people", "location", "organization", "product",
          "project", "software", "event", "department"]
# GLiNER reads at most 384 words and ignores the rest, so longer text is cut at sentences.
MAX_TOKENS = 250
BATCH_SIZE = 16
MAX_REMEMBERED = 50_000
_HAS_WORD = re.compile(r"[^\W\d_]{2}")


class NameRecognizer(EntityRecognizer):
    def __init__(self) -> None:
        self.found: dict[str, list[tuple[int, int, float]]] = {}
        super().__init__(supported_entities=["PERSON"], name="NameRecognizer")

    def load(self) -> None:
        """Called by Presidio. Raises when the model is not available, so no document is stored unredacted."""
        from gliner import GLiNER

        logger.info(f"Loading the name model {Config.PII_NAME_MODEL}...")
        self.model = GLiNER.from_pretrained(Config.PII_NAME_MODEL, revision=Config.PII_NAME_MODEL_REVISION)

    def prepare(self, texts: Iterable[str]) -> None:
        """Runs the model on many short texts at once and remembers the results. Much faster than one by one."""
        if len(self.found) > MAX_REMEMBERED:
            self.found.clear()
        pieces = dict.fromkeys(piece for text in texts for piece in cut_text(text, MAX_TOKENS))
        new = [piece for piece in pieces if piece not in self.found and _HAS_WORD.search(piece)]
        if new:
            # Similar lengths together: a batch is as slow as its longest text.
            new.sort(key=len)
            for piece, entities in zip(new, self.model.inference(new, LABELS, batch_size=BATCH_SIZE), strict=True):
                self.found[piece] = [(e["start"], e["end"], float(e["score"])) for e in entities
                                     if e["label"] == LABELS[0]]

    def analyze(self, text: str, entities: list[str], nlp_artifacts: Any = None) -> list[RecognizerResult]:
        self.prepare([text])
        results, offset = [], 0
        for piece in cut_text(text, MAX_TOKENS):
            results += [RecognizerResult("PERSON", offset + start, offset + end, score)
                        for start, end, score in self.found.get(piece, [])]
            offset += len(piece)
        return results
