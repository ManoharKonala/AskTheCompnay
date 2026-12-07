"""Offline checks for the RAGAS evaluation harness (tests/evaluation.py), F-025.

These run without Qdrant, Ollama or RAGAS: the search and LLM services are fakes, so CI can
verify the harness wiring even though the live evaluation needs the full stack.
"""
import csv
import os

import pytest

from tests import evaluation


class FakeSearch:
    def __init__(self, chunks_by_question):
        self.chunks_by_question = chunks_by_question
        self.calls = []

    def search(self, query_text, user_groups, limit=5):
        self.calls.append((query_text, tuple(user_groups), limit))
        return self.chunks_by_question.get(query_text, [])


class FakeLLM:
    def __init__(self):
        self.calls = []

    def generate_answer(self, query_text, retrieved_chunks):
        self.calls.append((query_text, len(retrieved_chunks)))
        return f"generated answer for: {query_text}", [c["filename"] for c in retrieved_chunks]


def chunk(filename, text="some text", groups=("Public",)):
    return {"filename": filename, "text": text, "allowed_groups": list(groups), "rerank_score": 1.0, "reranked": True}


def test_uses_search_with_limit_and_real_generated_answers():
    case = evaluation.GOLDEN_SET[0]
    search = FakeSearch({case["question"]: [chunk(case["expected_sources"][0], groups=case["groups"])]})
    llm = FakeLLM()

    rows, problems = evaluation.collect_rows(search, llm, [case], limit=3)

    assert search.calls == [(case["question"], tuple(case["groups"]), 3)]
    assert llm.calls == [(case["question"], 1)]
    assert rows[0]["answer"] == f"generated answer for: {case['question']}"
    assert rows[0]["answer"] != rows[0]["ground_truth"]
    assert rows[0]["contexts"] == ["some text"]
    assert problems == []


def test_reports_acl_leak_when_restricted_source_is_returned():
    leak_case = next(c for c in evaluation.GOLDEN_SET if c["forbidden_sources"])
    forbidden = leak_case["forbidden_sources"][0]
    search = FakeSearch({leak_case["question"]: [chunk(forbidden, groups=["HR"])]})

    _rows, problems = evaluation.collect_rows(search, FakeLLM(), [leak_case], limit=2)

    assert any("ACL leak" in p and forbidden in p for p in problems)


def test_reports_missing_expected_source():
    case = next(c for c in evaluation.GOLDEN_SET if c["expected_sources"])
    search = FakeSearch({case["question"]: [chunk("unrelated.pdf")]})

    _rows, problems = evaluation.collect_rows(search, FakeLLM(), [case], limit=2)

    assert any("expected source" in p for p in problems)


def test_salary_ground_truths_match_the_seed_csv(project_root):
    path = os.path.join(project_root, "data", "seed", "excel", "employee_salary_bands.csv")
    with open(path, newline="", encoding="utf-8") as f:
        bands = {row["Band"]: row for row in csv.DictReader(f)}

    salary_cases = [c for c in evaluation.GOLDEN_SET if "employee_salary_bands.csv" in c["expected_sources"]]
    assert salary_cases, "the golden set must cover the salary band document"
    for case in salary_cases:
        mentioned = [band for band in bands if band in case["ground_truth"]]
        assert mentioned, f"ground truth names no band from the CSV: {case['ground_truth']}"
        for band in mentioned:
            for column in ("Minimum", "Maximum"):
                assert f"{int(bands[band][column]):,}" in case["ground_truth"]


@pytest.mark.parametrize("case", evaluation.GOLDEN_SET, ids=lambda c: c["question"][:40])
def test_golden_set_groups_can_see_expected_sources(case):
    from src.ingestion.pipeline import SEED_FILE_ACLS

    for source in case["expected_sources"]:
        assert set(case["groups"]) & set(SEED_FILE_ACLS[source]), f"{case['groups']} cannot read {source}"
    for source in case["forbidden_sources"]:
        assert not set(case["groups"]) & set(SEED_FILE_ACLS[source]), f"{case['groups']} can read {source}"
