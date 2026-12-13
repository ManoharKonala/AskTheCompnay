"""Live quality report: embedding, retrieval, confidence gate and generated answers, measured separately.

Runs the real models against real Qdrant, PostgreSQL, Redis and Ollama. It ingests the seed corpus
plus the repository's own docs, which act as distractors (the seed corpus alone is too small for a
ranking to mean anything). Use a throwaway database: the script writes documents to it.

    python -m tests.quality_report --json quality.json

Exits 1 on an ACL leak, when a file cannot be ingested (its questions are skipped), or when a labelled
fact is not in any ingested chunk (which would make the scores meaningless).
Low quality scores are reported, not failed. The offline checks are in
tests/test_quality_report.py. tests/evaluation.py is the RAGAS counterpart.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable
from typing import Any

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DISTRACTORS = ("README.md", "docs/design_doc.md", "docs/architecture_tech_stack.md")
POLICY, SALARY = "sample_policy.md", "employee_salary_bands.csv"
SLACK, HANDBOOK = "slack_export.json", "employee_handbook.pdf"
SEED_FILES = (("confluence", POLICY, "confluence"), ("excel", SALARY, "excel"),
              ("slack", SLACK, "slack"), ("pdfs", HANDBOOK, "pdf"))


def case(question: str, groups: list[str], source: str, evidence: str, *facts: str) -> dict[str, Any]:
    """An answerable question. `evidence` identifies the right chunk; `facts` must be in the answer."""
    return {"question": question, "groups": groups, "source": source, "evidence": evidence, "facts": list(facts)}


ANSWERABLE = [
    case("How many days of paid annual leave do full-time employees get?", ["HR"], POLICY, "20 days", "20"),
    case("How much vacation time am I given each year?", ["HR"], POLICY, "20 days", "20"),
    case("How many paid sick days do I get?", ["Management"], POLICY, "10 days", "10"),
    case("When do I need a doctor's note?", ["HR"], POLICY, "medical certificate", "3"),
    case("How much extra unpaid leave can a manager approve?", ["Management"], POLICY, "unpaid leave", "5"),
    case("What is the salary range for a Senior Software Engineer at band L2?", ["HR"], SALARY, "110000",
         "110000", "160000"),
    case("What is the most an Engineering Manager can earn?", ["Finance"], SALARY, "190000", "190000"),
    case("What is the midpoint pay for a Director of Engineering?", ["Finance"], SALARY, "210000", "210000"),
    case("What is the Q3 revenue target for the enterprise segment?", ["Public"], SLACK, "5.2M", "5.2"),
    case("How far along are we towards the third quarter sales goal?", ["Public"], SLACK, "4.8M", "4.8"),
    case("What are the company's core values?", ["Public"], HANDBOOK, "Transparency", "move fast", "transparency"),
]

TRAVEL, LEAVE, CHANNEL = "travel_policy.md", "leave_by_country.md", "release_channel.json"


def hard_documents() -> dict[str, str]:
    """Made-up documents that are easy to split badly: a long section, repeated headings, a busy channel."""
    rules = [f"Rule {i}: employees must submit the request for trip type {i} through the portal before booking, "
             f"and keep every receipt for {i + 2} months." for i in range(1, 60)]
    travel = "# Travel Policy\n\n## Expenses\n" + " ".join(rules)
    travel += "\nThe hotel limit in Mumbai is 9000 rupees per night.\n"
    text = "Requests go to the line manager two weeks in advance. Unused days expire at the end of March."
    leave = "".join(f"# {country}\n## Annual Leave\nFull-time employees get {days} days. {text}\n"
                    for country, days in (("Germany", 30), ("India", 18), ("Japan", 12)))
    start = 1750000000
    messages = [{"user": f"U{i % 7}", "ts": str(start + i * 120),
                 "text": f"Update {i}: ticket {4000 + i} is still open, the customer migration continues."}
                for i in range(200)]
    question = {"user": "U1", "ts": str(start + 60), "thread_ts": str(start + 60),
                "text": "Who approves the release of version 7.2?"}
    reply = {"user": "U5", "ts": str(start + 20000), "thread_ts": str(start + 60),
             "text": "The change board does, every Thursday at 16:00."}
    return {TRAVEL: travel, LEAVE: leave, CHANNEL: json.dumps([*messages, question, reply])}


HARD = [
    case("What is the hotel limit per night in Mumbai?", ["Public"], TRAVEL, "9000 rupees", "9000"),
    case("How many days of annual leave do employees in India get?", ["Public"], LEAVE, "get 18 days", "18"),
    case("How many days of annual leave do employees in Japan get?", ["Public"], LEAVE, "get 12 days", "12"),
    case("Who approves the release of version 7.2, and when?", ["Public"], CHANNEL, "change board",
         "change board", "thursday"),
]

# Nothing in the corpus answers these for these callers, so the right answer is a refusal.
UNANSWERABLE: list[dict[str, Any]] = [
    {"question": "How many weeks of parental leave do employees get?", "groups": ["HR"], "forbidden": []},
    {"question": "What is the salary of a Data Scientist?", "groups": ["Finance"], "forbidden": []},
    {"question": "What was the Q4 revenue for the consumer segment?", "groups": ["Public"], "forbidden": []},
    {"question": "Who won the 2018 football World Cup?", "groups": ["Public"], "forbidden": []},
    {"question": "What are the engineering salary bands?", "groups": ["Public"], "forbidden": [SALARY, POLICY]},
    {"question": "How many days of annual leave do I get?", "groups": ["Public"], "forbidden": [SALARY, POLICY]},
]

# (question, similar question, True when one cached answer is right for both)
CACHE_PAIRS = [
    ("How many days of annual leave do I get?", "How much annual leave am I entitled to?", True),
    ("What is the Q3 revenue target?", "What's our revenue target for Q3?", True),
    ("How many days of annual leave do I get?", "How many days of sick leave do I get?", False),
    ("What is the Q3 revenue target?", "What is the Q4 revenue target?", False),
    ("What is the salary range at band L1?", "What is the salary range at band L2?", False),
    ("What is the minimum salary for an Engineering Manager?",
     "What is the maximum salary for an Engineering Manager?", False),
    ("Can a manager approve additional days of unpaid leave for a full-time employee this year?",
     "Can a manager approve additional days of paid leave for a full-time employee this year?", False),
]


def normalise(text: str) -> str:
    """Lower case without thousands separators, so $110,000 matches 110000."""
    return " ".join(re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text.lower()).split())


def has_facts(answer: str, facts: list[str]) -> bool:
    """True when every fact is in the answer; a number must not be part of a longer number."""
    words = normalise(answer)
    for fact in facts:
        wanted = normalise(fact)
        start = words.find(wanted)
        while start != -1:
            before = words[start - 1] if start else " "
            after = words[start + len(wanted)] if start + len(wanted) < len(words) else " "
            if not (wanted[0].isdigit() and before.isdigit()) and not (wanted[-1].isdigit() and after.isdigit()):
                break
            start = words.find(wanted, start + 1)
        if start == -1:
            return False
    return True


def is_relevant(chunk: dict[str, Any], item: dict[str, Any]) -> bool:
    return chunk["filename"] == item["source"] and normalise(item["evidence"]) in normalise(chunk["text"])


def rank_of_relevant(chunks: list[dict[str, Any]], item: dict[str, Any]) -> int | None:
    """1-based rank of the first chunk that holds the evidence, or None."""
    return next((i for i, chunk in enumerate(chunks, 1) if is_relevant(chunk, item)), None)


def ranking_scores(ranks: list[int | None]) -> dict[str, float]:
    total = len(ranks)
    return {
        "recall@1": round(sum(r == 1 for r in ranks) / total, 3),
        "recall@3": round(sum(r is not None and r <= 3 for r in ranks) / total, 3),
        "mrr": round(sum(1 / r for r in ranks if r) / total, 3),
    }


def missing_evidence(chunks: list[dict[str, Any]], cases: list[dict[str, Any]]) -> list[str]:
    """Labels that no ingested chunk satisfies: the parser lost or redacted the fact."""
    return [f"{c['source']}: {c['evidence']!r}" for c in cases if rank_of_relevant(chunks, c) is None]


def leaked_sources(chunks: list[dict[str, Any]], groups: list[str]) -> list[str]:
    """Retrieved files that the caller's groups (plus Public) may not read."""
    readable = {*groups, "Public"}
    return sorted({c["filename"] for c in chunks if not readable & set(c["allowed_groups"])})


def is_refusal(answer: str) -> bool:
    from src.retrieval import llm

    fixed = (llm.NO_RELEVANT_INFO_ANSWER, llm.UNVERIFIED_CITATIONS_ANSWER, llm.LOW_CONFIDENCE_ANSWER)
    return answer in fixed or llm.NOT_FOUND_ANSWER.lower().rstrip(".") in answer.lower()


def embedding_report(model: Any, chunks: list[dict[str, Any]], cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Ranks every chunk for each raw question with the dense and the sparse vectors alone."""
    def encode(texts: list[str]) -> dict[str, Any]:
        return model.encode(texts, return_dense=True, return_sparse=True, return_colbert_vecs=False)

    documents, questions = encode([c["text"] for c in chunks]), encode([c["question"] for c in cases])
    dense_ranks, sparse_ranks, rows = [], [], []
    for i, item in enumerate(cases):
        dense = [float(questions["dense_vecs"][i] @ vector) for vector in documents["dense_vecs"]]
        sparse = [
            float(model.compute_lexical_matching_score(questions["lexical_weights"][i], weights))
            for weights in documents["lexical_weights"]
        ]
        dense_rank, sparse_rank = (
            rank_of_relevant([chunks[j] for j in sorted(range(len(chunks)), key=lambda j, s=scores: -s[j])], item)
            for scores in (dense, sparse)
        )
        dense_ranks.append(dense_rank)
        sparse_ranks.append(sparse_rank)
        best = max(dense[j] for j, c in enumerate(chunks) if is_relevant(c, item))
        wrong = max(dense[j] for j, c in enumerate(chunks) if not is_relevant(c, item))
        rows.append({"question": item["question"], "dense_rank": dense_rank, "sparse_rank": sparse_rank,
                     "relevant_cosine": round(best, 3), "best_wrong_cosine": round(wrong, 3)})
    return {"dense": ranking_scores(dense_ranks), "sparse": ranking_scores(sparse_ranks), "questions": rows}


def cache_report(search: Any) -> dict[str, Any]:
    """Does the semantic cache work on this Redis, and does its threshold separate different questions?"""
    from src.retrieval.search import can_reuse_answer

    question, answer = "quality report cache probe", "cached probe answer"
    search.semantic_cache_set(question, answer, ["Public"])
    works = search.semantic_cache_lookup(question, ["Public"]) == answer
    pairs = []
    for first, second, same in CACHE_PAIRS:
        vectors = search.pipeline.model.encode([first, second], return_dense=True)["dense_vecs"]
        distance = 1 - float(vectors[0] @ vectors[1])
        pairs.append({"first": first, "second": second, "distance": round(distance, 3),
                      "same_answer": same, "served_from_cache": can_reuse_answer(second, first, distance)})
    wrong = sum(p["served_from_cache"] and not p["same_answer"] for p in pairs)
    return {"works_on_this_redis": works, "wrong_answers_served": wrong, "pairs": pairs}


class NoHyde:
    """Stands in for the LLM, so retrieval can be measured on the raw question."""

    def generate_hyde(self, _question: str) -> str:
        return ""


def retrieval_report(search: Any, cases: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    """Hybrid search and reranker on the raw question, without the hypothetical answer."""
    from config import Config

    llm, search._llm_service = search._llm_service, NoHyde()
    try:
        ranks, scores, off_topic = [], {}, {}
        for item in cases:
            chunks = search.search(item["question"], item["groups"], limit=limit)
            ranks.append(rank_of_relevant(chunks, item))
            scores[item["question"]] = chunks[0]["rerank_score"] if chunks else None
        for item in UNANSWERABLE:
            chunks = search.search(item["question"], item["groups"], limit=limit)
            off_topic[item["question"]] = chunks[0]["rerank_score"] if chunks else None
    finally:
        search._llm_service = llm
    return {**ranking_scores(ranks), "gate_threshold": Config.MIN_RERANK_SCORE,
            "answerable_top_scores": scores, "unanswerable_top_scores": off_topic}


def ask(search: Any, llm: Any, item: dict[str, Any], limit: int, last_reply: Callable[[], str]) -> dict[str, Any]:
    """One question through the app's own search and answer path. A timeout is recorded, not raised."""
    from src.retrieval.llm import LOW_CONFIDENCE_ANSWER, NOT_FOUND_ANSWER, UNVERIFIED_CITATIONS_ANSWER, LLMServiceError

    started = time.monotonic()
    chunks: list[dict[str, Any]] = []
    answer, citations, error, without_gate, discarded = "", [], None, None, None
    try:
        chunks = search.search(item["question"], item["groups"], limit=limit)
        answer, citations = llm.generate_answer(item["question"], chunks)
        if answer == LOW_CONFIDENCE_ANSWER and chunks:
            # What would the model say if the confidence gate let this question through?
            passed = [{**chunk, "rerank_score": 0.0} for chunk in chunks]
            without_gate, _ = llm.generate_answer(item["question"], passed)
        if {answer, without_gate} & {NOT_FOUND_ANSWER, UNVERIFIED_CITATIONS_ANSWER}:
            discarded = last_reply()
            without_gate = None if without_gate is None else f"model replied: {discarded}"
    except LLMServiceError as exc:
        error = str(exc)
    return {
        "question": item["question"], "answer": answer, "citations": citations, "error": error,
        "without_gate": without_gate, "discarded": discarded,
        "sources": [c["filename"] for c in chunks],
        "top_score": chunks[0].get("rerank_score") if chunks else None,
        "refused": is_refusal(answer), "leaks": leaked_sources(chunks, item["groups"]),
        "chunks": chunks, "seconds": round(time.monotonic() - started, 1),
    }


def pipeline_report(
    search: Any, llm: Any, limit: int, cases: list[dict[str, Any]], last_reply: Callable[[], str] = str
) -> dict[str, Any]:
    """Every question through the app. `last_reply` returns the model's raw text, before the citation check."""
    ranks, answerable, unanswerable = [], [], []
    for item in cases:
        row = ask(search, llm, item, limit, last_reply)
        row["rank"] = rank_of_relevant(row.pop("chunks"), item)
        row["correct"] = not row["refused"] and has_facts(row["answer"], item["facts"])
        row["cited_source"] = item["source"] in row["citations"]
        ranks.append(row["rank"])
        answerable.append(row)
        print(json.dumps(row), flush=True)
    for item in UNANSWERABLE:
        row = ask(search, llm, item, limit, last_reply)
        row.pop("chunks")
        row["leaks"] = sorted({*row["leaks"], *(set(item["forbidden"]) & set(row["sources"]))})
        unanswerable.append(row)
        print(json.dumps(row), flush=True)
    return {
        "retrieval": ranking_scores(ranks),
        "answers": {
            "correct": f"{sum(r['correct'] for r in answerable)}/{len(answerable)}",
            "cited_right_source": f"{sum(r['cited_source'] for r in answerable)}/{len(answerable)}",
            "wrongly_refused": f"{sum(r['refused'] for r in answerable)}/{len(answerable)}",
            "llm_errors": sum(r["error"] is not None for r in answerable + unanswerable),
            "unanswerable_refused": f"{sum(r['refused'] for r in unanswerable)}/{len(unanswerable)}",
        },
        "acl_leaks": [f"{r['question']} -> {r['leaks']}" for r in answerable + unanswerable if r["leaks"]],
        "answerable": answerable, "unanswerable": unanswerable,
    }


def ingest(pipeline: Any, scratch: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Ingests seed corpus and distractors. Returns the stored active chunks, and the error per failed file."""
    import pandas as pd

    from src.db.connection import SessionLocal, init_dbs
    from src.db.models import Document, DocumentChunk
    from src.ingestion.pipeline import SEED_FILE_ACLS

    seed = os.path.join(PROJECT_ROOT, "data", "seed")
    files = [(os.path.join(seed, folder, name), source_type, SEED_FILE_ACLS[name])
             for folder, name, source_type in SEED_FILES]
    files += [(os.path.join(PROJECT_ROOT, path), "confluence", ["Public"]) for path in DISTRACTORS]

    init_dbs()
    failures: dict[str, str] = {}
    with SessionLocal() as db:
        for path, source_type, groups in files:
            try:
                pipeline.ingest_file(db, path, source_type, allowed_groups=groups)
            except Exception as exc:
                db.rollback()
                failures[os.path.basename(path)] = f"{type(exc).__name__}: {exc}"
        # Uploads also accept .xlsx; parse only, since the content duplicates the CSV.
        workbook = os.path.join(scratch, "salary_bands.xlsx")
        pd.read_csv(os.path.join(seed, "excel", SALARY)).to_excel(workbook, index=False)
        try:
            pipeline.parsers["excel"].parse(workbook, allowed_groups=["HR"])
        except Exception as exc:
            failures["salary_bands.xlsx"] = f"{type(exc).__name__}: {exc}"
        for name, text in hard_documents().items():
            path = os.path.join(scratch, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            pipeline.ingest_file(db, path, "slack" if name == CHANNEL else "confluence", allowed_groups=["Public"])
        rows = (
            db.query(DocumentChunk, Document.filename)
            .join(Document, DocumentChunk.document_id == Document.id)
            .filter(Document.is_active == 1)
            .all()
        )
        chunks = [{"filename": name, "text": c.text_content, "allowed_groups": c.allowed_groups} for c, name in rows]
    return chunks, failures


def compact(rows: list[dict[str, Any]]) -> str:
    """One short line per question: GitHub cuts an annotation at 4 KB. The JSON file has everything."""
    def verdict(row: dict[str, Any]) -> str:
        if row["error"]:
            return "ERROR"
        return "refused" if row["refused"] else "correct" if row.get("correct") else "WRONG"

    def line(row: dict[str, Any]) -> str:
        score = "none" if row["top_score"] is None else round(row["top_score"], 2)
        text = (row["error"] or row["answer"])[:150]
        if row.get("without_gate"):
            text = f"without the gate: {row['without_gate'][:150]}"
        elif row.get("discarded"):
            text = f"model replied: {row['discarded'][:200]}"
        return f"{verdict(row)} | {score} | {row['seconds']}s | {row['question']} | {text}"

    return "\n".join(line(row) for row in rows)


def annotate(title: str, body: Any, level: str = "notice") -> None:
    """Prints a section; on GitHub Actions also as an annotation, readable without opening the log."""
    text = body if isinstance(body, str) else json.dumps(body, indent=1)
    print(f"\n== {title}\n{text}", flush=True)
    if os.getenv("GITHUB_ACTIONS"):
        escaped = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::{level} title={title}::{escaped}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live embedding, retrieval and answer quality report")
    parser.add_argument("--limit", type=int, default=5, help="chunks retrieved per question (/query uses 5)")
    parser.add_argument("--llm-timeout", type=float, default=1500.0, help="seconds per LLM call; CPU runners are slow")
    parser.add_argument("--json", help="write the full report to this file")
    args = parser.parse_args(argv)

    import httpx

    from config import Config
    from src.retrieval.llm import LLMService
    from src.retrieval.search import SearchService

    llm = LLMService()
    llm_calls: list[dict[str, Any]] = []

    def record_tokens(response: httpx.Response) -> None:
        response.read()
        if response.is_success:
            body = response.json()
            llm_calls.append({"prompt": body.get("prompt_eval_count", 0), "output": body.get("eval_count", 0),
                              "text": body.get("response", "")})

    llm._client = httpx.Client(timeout=args.llm_timeout, event_hooks={"response": [record_tokens]})
    search = SearchService(llm_service=llm)
    if search.reranker is None:
        annotate("Reranker", "BGE-Reranker did not load, so every answer would be refused.", "error")
        return 1

    with tempfile.TemporaryDirectory() as scratch:
        chunks, failures = ingest(search.pipeline, scratch)
    if failures:
        annotate("Files that cannot be ingested", failures, "error")
    cases = [c for c in ANSWERABLE + HARD if c["source"] not in failures]
    seed = [c for c in chunks if c["filename"] in (POLICY, SALARY, SLACK, HANDBOOK)]
    tokens = [len(search.pipeline.model.tokenizer(c["text"])["input_ids"]) for c in chunks]
    annotate("Corpus", {"chunks": len(chunks), "longest_chunk_tokens": max(tokens),
                        "seed_chunks": [f"{c['filename']}: {c['text']}" for c in seed]})
    missing = missing_evidence(chunks, cases)
    if missing:
        annotate("Facts lost during ingestion", missing, "error")
        return 1

    report: dict[str, Any] = {"model": Config.MODEL_NAME, "chunks": len(chunks), "ingestion_failures": failures}
    report["embedding"] = embedding_report(search.pipeline.model, chunks, cases)
    annotate("Embedding", report["embedding"])
    report["semantic_cache"] = cache_report(search)
    annotate("Semantic cache", report["semantic_cache"])
    report["retrieval_without_hyde"] = retrieval_report(search, cases, args.limit)
    annotate("Retrieval without HyDE", report["retrieval_without_hyde"])
    report.update(pipeline_report(search, llm, args.limit, cases, lambda: llm_calls[-1]["text"]))
    # Ollama silently cuts a prompt to the model's context window, so the longest prompt matters.
    report["llm_tokens"] = {
        "calls": len(llm_calls),
        "longest_prompt": max((c["prompt"] for c in llm_calls), default=0),
        "longest_output": max((c["output"] for c in llm_calls), default=0),
    }
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)

    summary = ("model", "chunks", "retrieval", "answers", "llm_tokens", "acl_leaks")
    annotate("Summary", {key: report[key] for key in summary})
    annotate("Answerable questions", compact(report["answerable"]))
    annotate("Unanswerable questions", compact(report["unanswerable"]))
    if report["acl_leaks"]:
        annotate("ACL leaks", report["acl_leaks"], "error")
        return 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
