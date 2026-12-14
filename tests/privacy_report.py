"""How many names the privacy filter catches, and how many business words it hides by mistake.

    python -m tests.privacy_report                             # the filter as configured
    python -m tests.privacy_report --finder en_core_web_lg dslim/bert-base-NER gliner:urchade/gliner_multi_pii-v1
    python -m tests.privacy_report --labels titles --large-set

--large-set also parses tests/large_set.py, which names nobody: everything hidden there is a mistake. --labels tries
other labels for the GLiNER model of the app. A finder is an installed spaCy model, a token classification model from
Hugging Face, or a GLiNER model. "a+b" hides what either of the two takes for a person.

Both numbers matter: a missed name is a privacy breach, and a hidden word is an answer that nobody can find again.
Held-out names and words are only reported as totals.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from tests.privacy_set import LABELS, NAME_COLUMNS, NAME_TEXTS, PEOPLE, WORD_TEXTS, names, words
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
            if (place == "labelled" and kind not in LABELS) or (place == "rule" and kind not in PEOPLE):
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


THINGS = ["location", "organization", "product", "project", "software", "event", "department"]
# The first label is the one that gets hidden. The others are there to take what is not a name.
LABEL_SETS = {
    "titles": ["person", "job title", *THINGS],
    "groups": ["person", "job title", "group of people", *THINGS],
    "name": ["person name", *THINGS],
    "name-groups": ["person name", "job title", "group of people", *THINGS],
    "full": ["first name or last name of a person", "job title", "group of people", *THINGS],
}


def use_labels(labels: list[str], parsers: Any) -> None:
    """Asks the app's own recognizer for other labels."""
    from src.ingestion import names as names_module

    parsers.init_presidio(force_reload=True)
    model, names_module.LABELS = parsers._names.model, labels
    inference = model.inference

    def renamed(texts: list[str], wanted: list[str], **options: Any) -> list[list[dict[str, Any]]]:
        return [[{**e, "label": "person" if e["label"] == labels[0] else "other"} for e in found]
                for found in inference(texts, wanted, **options)]

    model.inference = renamed


def measure_large_set(title: str, parsers: Any) -> None:
    """What the filter hides in documents that name nobody, and which facts that costs."""
    from tests.large_report import worst_rank
    from tests.large_set import build

    company = build()
    hidden: Counter[str] = Counter()
    mask = parsers._mask

    def remember(text: str, spans: list[Any]) -> str:
        hidden.update(text[span.start:span.end] for span in spans)
        return mask(text, spans)

    for_held_out = {source for q in company.questions if q.held_out for source, _ in q.evidence}
    types = {"confluence": parsers.ConfluenceParser(), "slack": parsers.SlackParser(),
             "excel": parsers.ExcelCSVParser()}
    chunks, mistakes = [], {"open": Counter[str](), "held-out": Counter[str]()}
    parsers._mask = remember
    try:
        with tempfile.TemporaryDirectory() as scratch:
            for doc in company.docs:
                path = os.path.join(scratch, doc.name)
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(doc.text)
                hidden.clear()
                parts = types[doc.source_type].parse(path, allowed_groups=doc.groups, filename=doc.name)
                chunks += [{"filename": doc.name, "text": part["text_content"]} for part in parts]
                mistakes["held-out" if doc.name in for_held_out else "open"].update(hidden)
    finally:
        parsers._mask = mask
    lost = [q for q in company.questions if q.evidence and any(
        worst_rank(chunks, q._replace(evidence=[e])) is None for e in q.evidence)]
    annotate(f"{title}: large set", {
        **{f"hidden in {part} documents": sum(found.values()) for part, found in mistakes.items()},
        "open facts lost": [q.question for q in lost if not q.held_out],
        "held-out facts lost": sum(q.held_out for q in lost),
        "most hidden": dict(mistakes["open"].most_common(40)),
    })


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
    parser.add_argument("--labels", nargs="+", choices=sorted(LABEL_SETS), help="labels to try with the app's model")
    parser.add_argument("--large-set", action="store_true", help="also count what is hidden in tests/large_set.py")
    parser.add_argument("--json", help="write every row to this file")
    args = parser.parse_args(argv)

    from src.ingestion import parsers

    report = {}
    for name in args.finder or args.labels or ["configured"]:
        if args.finder:
            use_finder(make_finder(name), parsers)
        elif args.labels:
            use_labels(LABEL_SETS[name], parsers)
        report[name] = measure(name, parsers)
        if args.large_set:
            measure_large_set(name, parsers)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
