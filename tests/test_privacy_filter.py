"""The privacy report: its test words and its scoring. The models themselves run in .github/workflows/privacy.yml."""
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
