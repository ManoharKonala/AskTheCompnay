"""The privacy report: its test words and its scoring. The models themselves run in .github/workflows/privacy.yml."""
import sys
from types import SimpleNamespace

import pytest

import src.ingestion.parsers as parsers
from config import Config
from src.ingestion import names as names_module
from tests import privacy_report as report
from tests.large_set import build
from tests.privacy_set import NAMES, WORDS, names, words


def test_the_two_halves_share_nothing_and_cover_every_kind():
    assert not {name for _, name in names(False)} & {name for _, name in names(True)}
    assert not {word for *_, word in words(False)} & {word for *_, word in words(True)}
    for held_out in (False, True):
        assert {region for region, _ in names(held_out)} == set(NAMES)
        assert {kind for kind, *_ in words(held_out)} == set(WORDS)


def test_the_large_set_stays_an_independent_check():
    text = " ".join(doc.text for doc in build().docs)

    assert [word for half in (False, True) for *_, word in words(half) if f" {word.split()[0]} " in text] == []


def test_scoring_needs_whole_names_hidden_and_words_untouched():
    rows = report.run(lambda text: text.replace("Emily", "<PERSON>"), lambda column, value: "<PERSON>", False)
    good = {(r["x"], r["place"]): r["good"] for r in rows}

    assert good["Emily Carter", "first name"] and not good["Emily Carter", "sentence"], "Carter can still be read"
    assert good["Emily Carter", "column Employee"]
    assert good["Bath", "sentence"] and not good["Bath", "its column"]


# ---- the filter with a stand-in for GLiNER ----

class FakeGLiNER:
    """Knows one person, one project, and remembers what it was asked."""

    def __init__(self):
        self.calls = []

    def inference(self, texts, labels, batch_size):
        self.calls.append(list(texts))
        known = {"Suresh Reddy": labels[0], "Jasmine": labels[0], "Cork": "location", "group: D": labels[0]}
        return [[{"start": text.index(word), "end": text.index(word) + len(word), "score": 0.9, "label": label}
                 for word, label in known.items() if word in text] for text in texts]


@pytest.fixture
def gliner(monkeypatch):
    model = FakeGLiNER()
    loader = SimpleNamespace(from_pretrained=lambda name, revision: model)
    monkeypatch.setitem(sys.modules, "gliner", SimpleNamespace(GLiNER=loader))
    monkeypatch.setattr(Config, "PII_NAME_MODEL", "some/model")
    parsers.init_presidio(force_reload=True)
    yield model
    monkeypatch.undo()
    parsers.init_presidio(force_reload=True)


def test_names_are_hidden_and_places_are_not(gliner):
    text = "Suresh Reddy works in Cork. Mail: s.reddy@example.com"

    assert parsers.redact_pii(text) == "<PERSON> works in Cork. Mail: <EMAIL_ADDRESS>"


def test_a_name_far_into_a_long_text_is_hidden(gliner):
    filler = "The line was cleaned and checked by the night shift. " * 120
    text = parsers.redact_pii(f"{filler}Suresh Reddy signed the record. {filler}")

    assert text == f"{filler}<PERSON> signed the record. {filler}"
    assert all(len(piece.split()) < 384 for call in gliner.calls for piece in call), "GLiNER ignores longer text"


def test_own_products_can_be_excluded(gliner, monkeypatch):
    assert parsers.redact_pii("Project Jasmine starts.") == "Project <PERSON> starts."

    monkeypatch.setattr(Config, "PII_NEVER_NAMES", frozenset({"jasmine"}))
    assert parsers.redact_pii("Project Jasmine starts.") == "Project Jasmine starts."


def test_a_single_letter_is_not_a_name(gliner):
    assert parsers.redact_cell("Bonus group", "D") == "D"


def test_a_table_is_checked_in_one_go(gliner, tmp_path):
    path = tmp_path / "people.csv"
    path.write_text("Employee,Site,Units\n" + "Suresh Reddy,Cork,41\n" * 50, encoding="utf-8")
    chunks = parsers.ExcelCSVParser().parse(str(path), ["HR"])
    text = "".join(chunk["text_content"] for chunk in chunks)

    assert text.count("Employee: <PERSON>; Site: Cork; Units: 41") == 50 and "Suresh" not in text
    asked = [piece for call in gliner.calls for piece in call]
    assert len(asked) == len(set(asked)) and len(gliner.calls) <= 6, "repeated values are not checked again"


def test_nothing_is_stored_when_the_name_model_cannot_load(monkeypatch):
    def missing(name, revision):
        raise OSError("no such model")

    monkeypatch.setitem(sys.modules, "gliner", SimpleNamespace(GLiNER=SimpleNamespace(from_pretrained=missing)))
    monkeypatch.setattr(Config, "PII_NAME_MODEL", "some/model")
    with pytest.raises(OSError, match="no such model"):
        parsers.init_presidio(force_reload=True)


def test_long_text_is_put_back_together_exactly():
    text = "One sentence here. " * 400

    assert "".join(names_module.cut_text(text, names_module.MAX_TOKENS)) == text


def test_the_large_set_report_counts_hidden_words_and_lost_facts(gliner, monkeypatch):
    def hide_groups(texts, labels, batch_size):
        return [[{"start": text.index(word), "end": text.index(word) + len(word), "score": 0.9, "label": "name"}
                 for word in ("Full-time employees",) if word in text] for text in texts]

    gliner.inference = hide_groups
    noted = {}
    monkeypatch.setattr(report, "annotate", lambda title, data, *_: noted.update({title: data}))
    company = build()
    few = SimpleNamespace(docs=[doc for doc in company.docs if doc.name.startswith("annual_leave")],
                          questions=[q for q in company.questions if "paid annual leave" in q.question])
    monkeypatch.setattr("tests.large_set.build", lambda: few)
    monkeypatch.setattr(names_module, "LABELS", names_module.LABELS)  # put back after the test
    report.use_labels(["name", "other"], parsers)
    report.measure_large_set("test", parsers)

    result = noted["test: large set"]
    assert result["most hidden"]["Full-time employees"] > 0
    assert "How many days of paid annual leave do employees in India get?" in result["open facts lost"]
