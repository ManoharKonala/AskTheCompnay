"""How many names the privacy filter catches, and how many business words it hides by mistake.

    python -m tests.privacy_report                             # the filter as configured
    python -m tests.privacy_report --finder en_core_web_lg dslim/bert-base-NER gliner:urchade/gliner_multi_pii-v1

A finder is an installed spaCy model, a token classification model from Hugging Face, or a GLiNER model. "a+b" hides
what either of the two takes for a person.

Both numbers matter: a missed name is a privacy breach, and a hidden word is an answer that nobody can find again.
Held-out names and words are only reported as totals.
"""
import argparse
import json
import sys
import time
from collections.abc import Callable
from typing import Any

from tests.privacy_set import LABELS, NAME_COLUMNS, NAME_TEXTS, WORD_TEXTS, names, words
from tests.quality_report import annotate


def shown_parts(name: str, text: str) -> list[str]:
    """The parts of a name that can still be read."""
    return [part for part in name.split() if len(part) > 2 and part in text]


def run(redact: Callable[[str], str], redact_cell: Callable[[str, str], str], held_out: bool) -> list[dict[str, Any]]:
    """One row per name or word and place. `good` means: no part of a name is left, or the word is untouched."""
    rows = []
    for region, name in names(held_out):
        first = name.split()[0]
        for place, template in NAME_TEXTS.items():
            text = redact(template.format(x=name, first=first))
            shown = shown_parts(first if place == "first name" else name, text)
            rows.append({"what": "name", "kind": region, "place": place, "x": name, "good": not shown, "text": text})
        for column in NAME_COLUMNS:
            text = redact_cell(column, name)
            rows.append({"what": "name", "kind": region, "place": f"column {column}", "x": name,
                         "good": not shown_parts(name, text), "text": text})
    for kind, column, word in words(held_out):
        for place, template in WORD_TEXTS.items():
            if place == "labelled" and kind not in LABELS:
                continue
            text = redact(template.format(x=word, kind=LABELS.get(kind)))
            good = word in text
            rows.append({"what": "word", "kind": kind, "place": place, "x": word, "good": good, "text": text})
        # A table names the thing above the column, so this is the easiest case for the filter.
        text = redact_cell(column, word)
        rows.append({"what": "word", "kind": kind, "place": "its column", "x": word,
                     "good": word in text, "text": text})
    return rows


def share(rows: list[dict[str, Any]]) -> str:
    return f"{sum(r['good'] for r in rows)}/{len(rows)}"


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    titles = {"name": "names hidden", "word": "words kept"}
    for what, title in titles.items():
        part = [r for r in rows if r["what"] == what]
        result[title] = share(part)
        for key in ("kind", "place"):
            values = dict.fromkeys(r[key] for r in part)
            result[f"{title} by {key}"] = {v: share([r for r in part if r[key] == v]) for v in values}
    return result


Finder = Callable[[str], list[tuple[int, int, float]]]


def make_finder(name: str) -> Finder:
    """(start, end, score) of everything the model takes for a person."""
    if "+" in name:
        both = [make_finder(part) for part in name.split("+")]
        return lambda text: [span for find in both for span in find(text)]
    if name.startswith("gliner:"):
        from gliner import GLiNER

        labels = ["person", "location", "organization", "product", "project", "software", "event", "department"]
        gliner = GLiNER.from_pretrained(name.removeprefix("gliner:"))
        return lambda text: [(e["start"], e["end"], e["score"]) for e in gliner.predict_entities(text, labels)
                             if e["label"] == "person"]
    if "/" in name:
        from transformers import pipeline

        tag = pipeline("token-classification", model=name, aggregation_strategy="first")
        return lambda text: [(e["start"], e["end"], float(e["score"])) for e in tag(text)
                             if e["entity_group"] in ("PER", "PERSON")]
    import spacy

    nlp = spacy.load(name)
    return lambda text: [(e.start_char, e.end_char, 0.85) for e in nlp(text).ents if e.label_ == "PERSON"]


def use_finder(find: Finder, parsers: Any) -> None:
    """Puts the finder in the place of the spaCy model in the filter. The patterns for phones and so on stay."""
    from presidio_analyzer import EntityRecognizer, RecognizerResult

    class NameFinder(EntityRecognizer):
        def load(self) -> None:
            pass

        def analyze(self, text: str, entities: list[str], nlp_artifacts: Any = None) -> list[RecognizerResult]:
            return [RecognizerResult("PERSON", start, end, score) for start, end, score in find(text)]

    analyzer, _ = parsers.init_presidio(force_reload=True)
    for current in analyzer.registry.get_recognizers(language="en", entities=["PERSON"]):
        analyzer.registry.remove_recognizer(current.name)
    analyzer.registry.add_recognizer(NameFinder(supported_entities=["PERSON"], name="NameFinder"))


def measure(title: str, parsers: Any) -> list[dict[str, Any]]:
    started = time.monotonic()
    opened, held = (run(parsers.redact_pii, parsers.redact_cell, held_out) for held_out in (False, True))
    seconds = round(time.monotonic() - started)
    totals = {f"{part} {k}": v for part, rows in (("open", opened), ("held-out", held))
              for k, v in summary(rows).items() if " by " not in k}
    annotate(f"{title}: totals", {**totals, "texts": len(opened) + len(held), "seconds": seconds})
    bad = [f"{r['what']} | {r['place']} | {r['x']} | {r['text']!r}" for r in opened if not r["good"]]
    detail = {k: v for k, v in summary(opened).items() if " by " in k}
    annotate(f"{title}: open ones", json.dumps(detail, ensure_ascii=False) + "\n" + "\n".join(bad)[:2600])
    return opened + held


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Names caught and business words hidden by the privacy filter")
    parser.add_argument("--finder", nargs="+", help="models to compare; default: the filter as configured")
    parser.add_argument("--json", help="write every row to this file")
    args = parser.parse_args(argv)

    from src.ingestion import parsers

    report = {}
    for name in args.finder or ["configured"]:
        if name != "configured":
            use_finder(make_finder(name), parsers)
        report[name] = measure(name, parsers)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
