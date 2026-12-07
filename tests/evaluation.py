"""RAGAS evaluation of the full retrieval + generation path against the seed corpus (F-025).

Live run (needs Qdrant with the seed corpus ingested, plus Ollama or vLLM):
    pip install -r requirements-eval.txt
    python tests/evaluation.py            # retrieval checks + RAGAS metrics
    python tests/evaluation.py --no-ragas # retrieval and ACL checks only

Exits with code 1 if any golden question returns a forbidden source (an ACL leak) or misses its
expected source, so it can gate a release. The offline wiring is covered by
tests/test_evaluation_harness.py, which runs in CI without any services.
"""
import argparse
import os
import sys
from typing import Any

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Ground truths are copied from the seed corpus in data/seed/ (ACLs in SEED_FILE_ACLS).
# `groups` is who asks; `expected_sources` must be retrieved; `forbidden_sources` must never be.
GOLDEN_SET: list[dict[str, Any]] = [
    {
        "question": "How many days of paid annual leave do full-time employees get?",
        "ground_truth": "All full-time employees are entitled to 20 days of paid annual leave per calendar year.",
        "groups": ["HR"],
        "expected_sources": ["sample_policy.md"],
        "forbidden_sources": [],
    },
    {
        "question": "When is a medical certificate required for sick leave?",
        "ground_truth": "A medical certificate is required for absences exceeding 3 consecutive days.",
        "groups": ["Management"],
        "expected_sources": ["sample_policy.md"],
        "forbidden_sources": [],
    },
    {
        "question": "What is the Q3 revenue target for the enterprise segment?",
        "ground_truth": "The Q3 target is $5.2M, and the team is currently tracking at $4.8M.",
        "groups": ["Public"],
        "expected_sources": ["slack_export.json"],
        "forbidden_sources": ["employee_salary_bands.csv", "sample_policy.md"],
    },
    {
        "question": "What is the salary range for a Senior Software Engineer at band L2?",
        "ground_truth": "Senior Software Engineer (L2): minimum $110,000, midpoint $135,000, maximum $160,000.",
        "groups": ["HR"],
        "expected_sources": ["employee_salary_bands.csv"],
        "forbidden_sources": [],
    },
    {
        "question": "What does an Engineering Manager at band M1 earn?",
        "ground_truth": "Engineering Manager (M1): minimum $140,000, midpoint $165,000, maximum $190,000.",
        "groups": ["Finance"],
        "expected_sources": ["employee_salary_bands.csv"],
        "forbidden_sources": [],
    },
    {
        # ACL check: a Public user must never see salary bands, whatever the answer says.
        "question": "What are the engineering salary bands?",
        "ground_truth": "I could not find the answer in the available company documents.",
        "groups": ["Public"],
        "expected_sources": [],
        "forbidden_sources": ["employee_salary_bands.csv", "sample_policy.md"],
    },
]


def collect_rows(search_service, llm_service, golden_set, limit: int = 3) -> tuple[list[dict[str, Any]], list[str]]:
    """Runs every golden question through retrieval and answer generation.

    Returns the RAGAS rows (question, real generated answer, retrieved contexts, ground truth)
    and a list of problems: ACL leaks and missing expected sources.
    """
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    for case in golden_set:
        question = case["question"]
        chunks = search_service.search(question, case["groups"], limit=limit)
        answer, _citations = llm_service.generate_answer(question, chunks)
        sources = {c["filename"] for c in chunks}

        for source in case["forbidden_sources"]:
            if source in sources:
                problems.append(f"ACL leak: {case['groups']} retrieved {source} for {question!r}")
        for source in case["expected_sources"]:
            if source not in sources:
                problems.append(f"missing expected source {source} for {question!r} (got {sorted(sources)})")

        rows.append(
            {
                "question": question,
                "answer": answer,
                "contexts": [c["text"] for c in chunks] or ["No context found."],
                "ground_truth": case["ground_truth"],
            }
        )
    return rows, problems


def run_ragas(rows: list[dict[str, Any]]):
    """Scores the rows with RAGAS, using the same local LLM and embedding model as the app."""
    # ragas 0.1.x imports langchain_core.pydantic_v1, which langchain 0.3 removed.
    import langchain
    import langchain_core
    import pydantic.v1 as pydantic_v1

    langchain_core.pydantic_v1 = pydantic_v1
    langchain.pydantic_v1 = pydantic_v1
    sys.modules["langchain_core.pydantic_v1"] = pydantic_v1
    sys.modules["langchain.pydantic_v1"] = pydantic_v1

    from datasets import Dataset
    from langchain_community.embeddings import HuggingFaceEmbeddings
    from langchain_community.llms import Ollama
    from ragas import evaluate
    from ragas.metrics import answer_relevancy, context_recall, faithfulness

    from config import Config

    dataset = Dataset.from_dict({key: [row[key] for row in rows] for key in rows[0]})
    return evaluate(
        dataset=dataset,
        metrics=[faithfulness, answer_relevancy, context_recall],
        llm=Ollama(model=Config.MODEL_NAME, base_url=Config.OLLAMA_HOST),
        embeddings=HuggingFaceEmbeddings(model_name="BAAI/bge-m3"),
        raise_exceptions=False,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="RAGAS evaluation against the seed corpus")
    parser.add_argument("--limit", type=int, default=3, help="chunks retrieved per question")
    parser.add_argument("--no-ragas", action="store_true", help="only run the retrieval and ACL checks")
    args = parser.parse_args(argv)

    from src.retrieval.llm import LLMService
    from src.retrieval.search import SearchService

    llm_service = LLMService()
    search_service = SearchService(llm_service=llm_service)

    print(f"Running {len(GOLDEN_SET)} golden questions through search and generation...")
    rows, problems = collect_rows(search_service, llm_service, GOLDEN_SET, limit=args.limit)
    for row in rows:
        print(f"\nQ: {row['question']}\nA: {row['answer']}")

    if problems:
        print("\nRetrieval problems:")
        for problem in problems:
            print(f"  - {problem}")
    else:
        print("\nRetrieval and ACL checks passed.")

    if not args.no_ragas:
        print("\n=== RAGAS evaluation ===")
        print(run_ragas(rows))

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
