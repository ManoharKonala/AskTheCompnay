"""Offline checks for the live quality report (tests/quality_report.py): its scoring and its labels."""
import os

import pytest

from src.ingestion.pipeline import SEED_FILE_ACLS
from src.retrieval.llm import LOW_CONFIDENCE_ANSWER
from tests import quality_report as qr


def chunk(filename, text, groups=("Public",)):
    return {"filename": filename, "text": text, "allowed_groups": list(groups), "rerank_score": 1.0}


@pytest.mark.parametrize(
    ("answer", "facts", "expected"),
    [
        ("Between $110,000 and $160,000.", ["110000", "160000"], True),
        ("Only $110,000.", ["110000", "160000"], False),
        ("You get 120 days.", ["20"], False),
        ("In 2020 you got 20 days.", ["20"], True),
        ("We Move Fast, with Transparency.", ["move fast", "transparency"], True),
    ],
)
def test_has_facts(answer, facts, expected):
    assert qr.has_facts(answer, facts) is expected


def test_ranking_scores_count_misses():
    assert qr.ranking_scores([1, 2, None, 4]) == {"recall@1": 0.25, "recall@3": 0.5, "mrr": 0.438}


def test_relevance_needs_the_right_file_and_the_evidence():
    item = qr.case("q", ["HR"], qr.POLICY, "20 days", "20")
    chunks = [chunk("README.md", "20 days"), chunk(qr.POLICY, "10 days"), chunk(qr.POLICY, "20 days")]

    assert qr.rank_of_relevant(chunks, item) == 3
    assert qr.missing_evidence(chunks[:2], [item]) == ["sample_policy.md: '20 days'"]


def test_leaks_are_judged_by_the_chunk_acl():
    chunks = [chunk(qr.SALARY, "x", ["HR", "Finance"]), chunk(qr.SLACK, "x")]

    assert qr.leaked_sources(chunks, ["Engineering"]) == [qr.SALARY]
    assert qr.leaked_sources(chunks, ["Finance"]) == []


def test_refusals_are_recognised():
    assert qr.is_refusal(LOW_CONFIDENCE_ANSWER)
    assert qr.is_refusal("I could not find the answer in the available company documents. [Source: a.md]")
    assert not qr.is_refusal("20 days [Source: sample_policy.md]")


def test_pipeline_report_flags_forbidden_sources():
    class Search:
        def search(self, question, groups, limit):
            return [chunk(qr.SALARY, "110000", ["HR"])]

    class LLM:
        def generate_answer(self, question, chunks):
            return LOW_CONFIDENCE_ANSWER, []

    report = qr.pipeline_report(Search(), LLM(), limit=5, cases=qr.ANSWERABLE)

    assert any("engineering salary bands" in leak for leak in report["acl_leaks"])
    assert report["answers"]["wrongly_refused"] == f"{len(qr.ANSWERABLE)}/{len(qr.ANSWERABLE)}"


@pytest.mark.parametrize("item", qr.ANSWERABLE, ids=lambda c: c["question"][:40])
def test_labels_match_the_seed_files_and_acls(item, project_root):
    assert set(item["groups"]) & set(SEED_FILE_ACLS[item["source"]])
    if item["source"] != qr.HANDBOOK:  # the PDF needs a parser; the live run checks it
        folder = {qr.POLICY: "confluence", qr.SALARY: "excel", qr.SLACK: "slack"}[item["source"]]
        with open(os.path.join(project_root, "data", "seed", folder, item["source"]), encoding="utf-8") as f:
            text = f.read()
        assert qr.normalise(item["evidence"]) in qr.normalise(text)
        assert qr.has_facts(text, item["facts"])


def test_hard_documents_hold_the_labelled_facts():
    documents = qr.hard_documents()

    for item in qr.HARD:
        text = documents[item["source"]]
        assert qr.normalise(item["evidence"]) in qr.normalise(text) and qr.has_facts(text, item["facts"])
