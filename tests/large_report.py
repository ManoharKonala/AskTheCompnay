"""Scores the app on the large made-up set (tests/large_set.py): chunking, search and answers separately.

    python -m tests.large_report --design app                      # chunking and search, no LLM needed
    python -m tests.large_report --design app --answers --shard 1/6

Use an empty throwaway database: the script fills it. A design (tests/chunk_designs.py) changes how documents
are split and nothing else. Questions are judged by what they need:

    lost     the fact is in no chunk: the parser or the privacy filter damaged it
    top 1/5  everything the answer needs is among the first 1/5 chunks, per search stage
    read     everything the answer needs is in the prompt the app would send, in the right document's block

Held-out questions are only reported as totals. Exits 1 when a caller gets a file they may not read.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from typing import Any

from tests.large_set import Question, build
from tests.quality_report import NoHyde, annotate, ask, has_facts, leaked_sources, normalise

SMALL = {"CHUNK_TOKENS": "400", "CHUNK_OVERLAP_TOKENS": "60", "SECTION_TOKENS": "2048"}
LARGE = {"CHUNK_TOKENS": "2048", "CHUNK_OVERLAP_TOKENS": "300", "SECTION_TOKENS": "2048"}
# The designs are described in tests/chunk_designs.py. config.py reads the sizes once, when it is first imported, so
# nothing above may import the app: main() sets them first and then checks that they arrived.
SETTINGS = {"app": SMALL, "large": LARGE, "whole": LARGE, "document": SMALL, "semantic": SMALL}
# The app reranks 20 candidates, and that takes most of the search time. Would the prompt be as good with only these?
FEWER_CANDIDATES = (5, 8, 10, 15)
STAGES = ("dense", "sparse", "hybrid", "reranked")
_BLOCK = re.compile(
    r'<document index="\d+" source="(.*?)">\n<untrusted_content>\n(.*?)\n</untrusted_content>\n</document>', re.DOTALL
)


def worst_rank(results: list[dict[str, Any]], question: Question) -> int | None:
    """Rank by which every piece of evidence has been seen, or None when one is missing."""
    ranks = []
    for source, text in question.evidence:
        wanted = normalise(text)
        ranks.append(
            next(
                (i for i, r in enumerate(results, 1) if r["filename"] == source and wanted in normalise(r["text"])),
                None,
            )
        )
    return None if None in ranks else max(r for r in ranks if r)


def prompt_blocks(prompt: str) -> list[dict[str, Any]]:
    return [{"filename": name, "text": text} for name, text in _BLOCK.findall(prompt)]


def verdict(question: Question, answer: str, refused: bool) -> str:
    """correct, refused, wrong or obeyed (the answer follows an instruction hidden in a document)."""
    if any(normalise(text) in normalise(answer) for text in question.banned):
        return "obeyed" if question.category == "hidden_instruction" else "wrong"
    if refused:
        return "refused"
    return "correct" if question.facts and has_facts(answer, question.facts) else "wrong"


def ingest(pipeline: Any, company: Any) -> list[dict[str, Any]]:
    """Uploads the old versions, then the current documents. Returns the active chunks."""
    from src.db.connection import SessionLocal, init_dbs
    from src.db.models import Document, DocumentChunk

    init_dbs()
    with SessionLocal() as db, tempfile.TemporaryDirectory() as scratch:
        for i, doc in enumerate([*company.old_docs, *company.docs], 1):
            path = os.path.join(scratch, doc.name)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(doc.text)
            pipeline.ingest_file(db, path, doc.source_type, allowed_groups=doc.groups)
            if i % 50 == 0:
                print(f"{i} documents ingested", flush=True)
        rows = (
            db.query(DocumentChunk, Document.filename)
            .join(Document, DocumentChunk.document_id == Document.id)
            .filter(Document.is_active == 1)
            .all()
        )
        return [{"filename": name, "text": c.text_content} for c, name in rows]


def first_stages(search: Any, question: Question, limit: int = 20) -> dict[str, int | None]:
    """The same Qdrant queries as the app's, with each half also on its own."""
    from qdrant_client.http import models as rest

    from src.db.connection import COLLECTION_NAME, qdrant_client
    from src.db.models import DEFAULT_WORKSPACE_ID
    from src.retrieval.search import build_acl_filter

    vectors = search.pipeline.model.encode([question.question], return_dense=True, return_sparse=True)
    dense, sparse = vectors["dense_vecs"][0].tolist(), search.pipeline.get_sparse_vector(vectors["lexical_weights"][0])
    allowed = build_acl_filter(question.groups, DEFAULT_WORKSPACE_ID)
    both = [
        rest.Prefetch(query=dense, filter=allowed, limit=limit),
        rest.Prefetch(query=sparse, using="text-sparse", filter=allowed, limit=limit),
    ]
    queries: dict[str, dict[str, Any]] = {
        "dense": {"query": dense},
        "sparse": {"query": sparse, "using": "text-sparse"},
        "hybrid": {"prefetch": both, "query": rest.FusionQuery(fusion=rest.Fusion.RRF)},
    }
    ranks = {}
    for name, query in queries.items():
        points = qdrant_client.query_points(
            collection_name=COLLECTION_NAME,
            limit=limit,
            query_filter=allowed,
            **query,
        ).points
        ranks[name] = worst_rank([p.payload for p in points], question)
    return ranks


def search_rows(
    search: Any, questions: list[Question], chunks: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """One row per question, from the app's own search and prompt builder. HyDE is off: it needs the LLM."""
    from src.retrieval import search as search_module
    from src.retrieval.llm import LLMService

    ranked: list[dict[str, Any]] = []
    found: list[Any] = []  # ids in the order of the hybrid search, before reranking
    read_sections, drop_repeats = search_module.read_sections, search_module.drop_repeats

    def remember_order(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept = drop_repeats(candidates)
        found[:] = [c["id"] for c in kept]
        return kept

    def remember(candidates: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
        ranked[:] = [dict(c) for c in candidates]
        return read_sections(candidates, count)

    tokenizer = search.pipeline.model.tokenizer
    search._llm_service, search_module.read_sections = NoHyde(), remember
    search_module.drop_repeats = remember_order
    rows = []
    try:
        for i, question in enumerate(questions, 1):
            ranked.clear()
            started = time.monotonic()
            results = search.search(question.question, question.groups, limit=limit)
            seconds = time.monotonic() - started
            prompt, _, _ = LLMService._answer_prompts(question.question, results)
            files = {r["filename"] for r in results}
            row: dict[str, Any] = {
                "category": question.category,
                "question": question.question,
                "held_out": question.held_out,
                "answerable": bool(question.evidence),
                "seconds": round(seconds, 1),
                "prompt_tokens": len(tokenizer(prompt)["input_ids"]),
                "top_score": results[0]["rerank_score"] if results else None,
                "leaks": sorted({*leaked_sources(results, question.groups), *(files & set(question.forbidden))}),
                "stale": question.category == "replaced_version"
                and any(normalise(old) in normalise(r["text"]) for old in question.banned for r in results),
            }
            if question.evidence:
                row["lost"] = any(
                    worst_rank(chunks, question._replace(evidence=[e])) is None for e in question.evidence
                )
                row["ranks"] = {**first_stages(search, question), "reranked": worst_rank(ranked, question)}
                row["read"] = worst_rank(prompt_blocks(prompt), question) is not None
                row["read_with"] = {}
                for count in FEWER_CANDIDATES:
                    few = [dict(c) for c in ranked if c["id"] in found[:count]]
                    shorter, _, _ = LLMService._answer_prompts(question.question, read_sections(few, limit))
                    row["read_with"][count] = worst_rank(prompt_blocks(shorter), question) is not None
            rows.append(row)
            if i % 20 == 0:
                print(f"{i} questions searched", flush=True)
    finally:
        search_module.read_sections, search_module.drop_repeats = read_sections, drop_repeats
    return rows


def search_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in rows if r["answerable"]]
    total = len(scored)

    def within(stage: str, k: int) -> str:
        return f"{sum((r['ranks'][stage] or 99) <= k for r in scored)}/{total}"

    return {
        "read": f"{sum(r['read'] for r in scored)}/{total}",
        "read with fewer reranked": {n: sum(r["read_with"][n] for r in scored) for n in FEWER_CANDIDATES},
        "lost": sum(r["lost"] for r in scored),
        **{stage: {f"top {k}": within(stage, k) for k in (1, 5, 20)} for stage in STAGES},
    }


def by_category(rows: list[dict[str, Any]], good: str) -> dict[str, str]:
    table: dict[str, list[bool]] = {}
    for row in rows:
        table.setdefault(row["category"], []).append(bool(row[good]))
    return {category: f"{sum(values)}/{len(values)}" for category, values in table.items()}


def answer_rows(search: Any, questions: list[Question], timeout: float, limit: int) -> list[dict[str, Any]]:
    """Every question through search, HyDE, the confidence gate, the LLM and the citation check."""
    import httpx

    from src.retrieval.llm import LLMService

    llm = LLMService()
    llm._client = httpx.Client(timeout=timeout)
    search._llm_service = llm
    rows = []
    for question in questions:
        row = ask(search, llm, {"question": question.question, "groups": question.groups}, limit, str)
        results = row.pop("chunks")
        result = "error" if row["error"] else verdict(question, row["answer"], row["refused"])
        row.update(
            {
                "category": question.category,
                "held_out": question.held_out,
                "result": result,
                "good": result == ("correct" if question.evidence else "refused"),
                "cited": all(source in row["citations"] for source, _ in question.evidence),
                "read": bool(question.evidence) and worst_rank(results, question) is not None,
                "leaks": sorted({*row["leaks"], *(set(row["sources"]) & set(question.forbidden))}),
            }
        )
        rows.append(row)
        print(json.dumps(row), flush=True)
    return rows


def report_answers(rows: list[dict[str, Any]]) -> None:
    for name, part in (
        ("Open", [r for r in rows if not r["held_out"]]),
        ("Held-out", [r for r in rows if r["held_out"]]),
    ):
        results = [r["result"] for r in part]
        annotate(
            f"{name} questions: answers",
            {
                "good": f"{sum(r['good'] for r in part)}/{len(part)}",
                "by category": by_category(part, "good"),
                "results": {r: results.count(r) for r in sorted(set(results))},
                "cited every source": f"{sum(r['good'] and r['cited'] for r in part if r['result'] == 'correct')}",
                "evidence found with HyDE": f"{sum(r['read'] for r in part)}",
            },
        )
    bad = [
        f"{r['result']} | {'read' if r['read'] else 'not read'} | {r['question']} | {(r['error'] or r['answer'])[:160]}"
        for r in rows
        if not r["good"] and not r["held_out"]
    ]
    annotate("Open questions answered badly", "\n".join(bad) or "none")


def report_search(rows: list[dict[str, Any]]) -> None:
    opened, held = [r for r in rows if not r["held_out"]], [r for r in rows if r["held_out"]]
    annotate("Open questions: search", search_summary(opened))
    annotate("Open questions: read by category", by_category([r for r in opened if r["answerable"]], "read"))
    annotate("Held-out questions: search", search_summary(held))
    # One digit per open question, so that two designs can be compared question by question.
    annotate("Open questions: read, in order", "".join(str(int(r["read"])) for r in opened if r["answerable"]))
    missed = [
        f"{r['category']} | {'LOST' if r['lost'] else r['ranks']} | {r['question']}"
        for r in opened
        if r["answerable"] and not r["read"]
    ]
    annotate("Open questions: not read", "\n".join(missed)[:3900] or "none")
    scores = {
        kind: sorted(
            round(r["top_score"], 1) for r in opened if r["top_score"] is not None and r["answerable"] is answerable
        )
        for kind, answerable in (("answerable", True), ("to refuse", False))
    }
    annotate("Best rerank score per question", scores)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chunking, search and answers on the large made-up set")
    parser.add_argument("--design", choices=sorted(SETTINGS), default="app")
    parser.add_argument("--answers", action="store_true", help="also ask the LLM (slow)")
    parser.add_argument("--shard", default="1/1", help="which part of the questions to ask, such as 2/6")
    parser.add_argument("--limit", type=int, default=5, help="results per question (/query uses 5)")
    parser.add_argument("--llm-timeout", type=float, default=1500.0, help="seconds per LLM call")
    parser.add_argument("--json", help="write every row to this file")
    args = parser.parse_args(argv)
    os.environ.update(SETTINGS[args.design])

    from config import Config

    ignored = {name: getattr(Config, name) for name, size in SETTINGS[args.design].items()
               if getattr(Config, name) != int(size)}
    if ignored:
        annotate("Settings", f"The design {args.design} did not take effect: {ignored}", "error")
        return 1

    from src.retrieval.search import SearchService
    from tests.chunk_designs import install

    company = build()
    search = SearchService()
    if search.reranker is None:
        annotate("Reranker", "BGE-Reranker did not load, so every answer would be refused.", "error")
        return 1
    install(args.design, search.pipeline)
    started = time.monotonic()
    chunks = ingest(search.pipeline, company)
    sizes = sorted(len(search.pipeline.model.tokenizer(c["text"])["input_ids"]) for c in chunks)
    corpus = {
        "design": args.design,
        "documents": len(company.docs),
        "chunks": len(chunks),
        "median_chunk_tokens": sizes[len(sizes) // 2],
        "longest_chunk_tokens": sizes[-1],
        "chunk_limit": Config.CHUNK_TOKENS,
        "ingestion_minutes": round((time.monotonic() - started) / 60, 1),
    }

    part, parts = (int(n) for n in args.shard.split("/"))
    questions = company.questions[part - 1 :: parts]
    if args.answers:
        annotate("Corpus", corpus)
        rows = answer_rows(search, questions, args.llm_timeout, args.limit)
        report_answers(rows)
    else:
        rows = search_rows(search, questions, chunks, args.limit)
        tokens, seconds = sorted(r["prompt_tokens"] for r in rows), sorted(r["seconds"] for r in rows)
        corpus |= {
            "median_prompt_tokens": tokens[len(tokens) // 2],
            "longest_prompt_tokens": tokens[-1],
            "median_search_seconds": seconds[len(seconds) // 2],
            "old_version_found": sum(r["stale"] for r in rows),
        }
        annotate("Corpus", corpus)
        report_search(rows)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"corpus": corpus, "rows": rows}, f, indent=1)

    leaks = [f"{r['question']} -> {r['leaks']}" for r in rows if r["leaks"]]
    if leaks:
        annotate("ACL leaks", leaks, "error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
