"""Regressions for the defects found by the live quality report (F-034 to F-037)."""
import os
import sys

import pandas as pd
import pytest

from config import Config
from src.ingestion.parsers import ExcelCSVParser, redact_pii
from src.retrieval.llm import LOW_CONFIDENCE_ANSWER, NOT_FOUND_ANSWER, UNVERIFIED_CITATIONS_ANSWER, LLMService
from src.retrieval.search import can_reuse_answer


def seed_csv(project_root):
    return os.path.join(project_root, "data", "seed", "excel", "employee_salary_bands.csv")


@pytest.mark.skipif(sys.platform == "win32", reason="unstructured[pdf] needs a package not offered for Windows on 3.11")
def test_f034_pdf_parser_dependencies_are_installed(project_root):
    from unstructured.partition.auto import partition

    # strategy="fast" needs no layout model, but fails in the same way when the pdf extra is missing.
    pdf = os.path.join(project_root, "data", "seed", "pdfs", "employee_handbook.pdf")
    assert "Transparency" in " ".join(str(e) for e in partition(filename=pdf, strategy="fast"))


def test_f034_xlsx_parses_like_the_csv(tmp_path, project_root):
    path = tmp_path / "bands.xlsx"
    with pd.ExcelWriter(path) as writer:
        table = pd.read_csv(seed_csv(project_root))
        table.to_excel(writer, sheet_name="2026", index=False)
        table.to_excel(writer, sheet_name="2027", index=False)

    chunks = ExcelCSVParser().parse(str(path), allowed_groups=["HR"])

    assert [c["chunk_index"] for c in chunks] == [0, 1]
    assert "Sheet: 2026" in chunks[0]["text_content"] and "Sheet: 2027" in chunks[1]["text_content"]
    assert "Role: Engineering Manager; Band: M1; Minimum: 140000" in chunks[1]["text_content"]


def test_f035_salary_table_keeps_every_heading_and_value(project_root):
    text = ExcelCSVParser().parse(seed_csv(project_root), allowed_groups=["HR"])[0]["text_content"]

    assert "Role: Software Engineer; Band: L1; Minimum: 80000; Midpoint: 100000; Maximum: 120000" in text
    assert "Role: Engineering Manager; Band: M1; Minimum: 140000; Midpoint: 165000; Maximum: 190000" in text
    assert "<PERSON>" not in text


def test_f035_tables_are_still_redacted(tmp_path):
    path = tmp_path / "staff.csv"
    path.write_text(
        "Name;Email;Phone;Salary\nJohn Smith;john@example.com;555-123-4567;90000\n"
        "Priya Sharma;priya@example.com;;85000\n",
        encoding="utf-8",
    )

    text = ExcelCSVParser().parse(str(path), allowed_groups=["HR"])[0]["text_content"]

    for secret in ("John", "Smith", "Priya", "Sharma", "@example.com", "555-123-4567"):
        assert secret not in text
    assert "Salary: 90000" in text and "Salary: 85000" in text


def test_f035_names_in_a_file_without_headings_are_redacted(tmp_path):
    path = tmp_path / "staff.csv"
    path.write_text("John Smith,90000\nPriya Sharma,85000\n", encoding="utf-8")

    text = ExcelCSVParser().parse(str(path), allowed_groups=["HR"])[0]["text_content"]

    assert "Smith" not in text and "Sharma" not in text


def test_f035_long_tables_are_split_and_each_row_keeps_its_headings(tmp_path):
    path = tmp_path / "stock.csv"
    path.write_text("Item,Count\n" + "".join(f"widget,{i}\n" for i in range(200)), encoding="utf-8")

    chunks = ExcelCSVParser().parse(str(path), allowed_groups=["HR"])

    rows = [line for c in chunks for line in c["text_content"].split("\n\n", 1)[1].splitlines()]
    assert len(chunks) > 1
    assert rows == [f"Item: widget; Count: {i}" for i in range(200)]


def test_f035_codes_next_to_a_name_survive_redaction():
    redacted = redact_pii("John Smith M1 140000 and Priya Sharma L2")

    assert "Smith" not in redacted and "Sharma" not in redacted
    assert "M1 140000" in redacted and "L2" in redacted


def test_f036_ollama_gets_the_configured_context_window(monkeypatch):
    monkeypatch.setattr(Config, "INFERENCE_BACKEND", "ollama")
    _url, payload, _headers = LLMService()._request("prompt", "system")

    assert payload["options"]["num_ctx"] == Config.LLM_CONTEXT_TOKENS > 2048


def test_f036_prompt_that_is_too_long_drops_the_weakest_chunks(monkeypatch):
    monkeypatch.setattr(Config, "LLM_CONTEXT_TOKENS", 2048)
    chunks = [{"filename": f"{i}.md", "text": f"chunk{i} " + "x" * 2000} for i in range(5)]

    prompt, _system, citable = LLMService._answer_prompts("question", chunks)

    assert "chunk0" in prompt and "chunk4" not in prompt
    assert citable == {"0.md", "1.md"}
    assert len(prompt) < 2048 * 3


@pytest.mark.parametrize(
    ("question", "cached", "distance", "expected"),
    [
        ("what's the Q3 revenue target", "What is our Q3 revenue target?", 0.02, True),
        ("What is the Q3 revenue target?", "What is the Q3 revenue target?", 0.07, False),
        ("Can a manager approve paid leave?", "Can a manager approve unpaid leave?", 0.031, False),
        ("Can a manager review a director?", "Can a director review a manager?", 0.02, False),
        ("What was the Q3 target?", "What is the Q3 target?", 0.01, False),
        ("What is the Q4 target?", "What is the Q3 target?", 0.01, False),
        ("Salary range at band L2?", "Salary range at band L1?", 0.01, False),
        ("What is the maximum salary?", "What is the minimum salary?", 0.1, False),
    ],
)
def test_f037_cache_never_mixes_up_similar_questions(question, cached, distance, expected):
    assert can_reuse_answer(question, cached, distance) is expected


CHUNK = {"filename": "policy.md", "text": "A medical certificate is required after 3 days.", "rerank_score": -6.53}


def test_f038_weakly_scored_chunk_still_reaches_the_llm(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service, "generate", lambda *_: "After 3 days. [Source: policy.md]")

    assert service.generate_answer("When do I need a doctor's note?", [CHUNK])[1] == ["policy.md"]
    refused, citations = service.generate_answer("Who won the cup?", [{**CHUNK, "rerank_score": -9.6}])
    assert refused == LOW_CONFIDENCE_ANSWER and citations == []


def test_f038_not_found_is_reported_as_not_found_without_the_uncited_rest():
    reply = f"{NOT_FOUND_ANSWER} However, the target is 9M."

    assert LLMService._validate_citations(reply, {"policy.md"}) == (NOT_FOUND_ANSWER, [])
    assert LLMService._validate_citations("The target is 9M.", {"policy.md"}) == (UNVERIFIED_CITATIONS_ANSWER, [])
