"""F-020: one embedding model per process, and an async LLM call on the /query path."""
import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

CHUNKS = [
    {"id": 1, "filename": "p.md", "source_type": "confluence", "text": "Leave is 20 days.",
     "allowed_groups": ["Public"], "rerank_score": 2.0}
]


def test_ingestion_pipelines_share_one_embedding_model(monkeypatch):
    from src.ingestion import pipeline

    loads = MagicMock(side_effect=lambda *a, **kw: object())
    monkeypatch.setattr(pipeline, "BGEM3FlagModel", loads)
    monkeypatch.setattr(pipeline, "init_presidio", lambda: None)
    pipeline.get_embedding_model.cache_clear()
    try:
        first, second = pipeline.IngestionPipeline(), pipeline.IngestionPipeline()
        assert first.model is second.model
        assert loads.call_count == 1
    finally:
        pipeline.get_embedding_model.cache_clear()


def test_api_does_not_define_a_second_pipeline_loader():
    from src import main

    assert not hasattr(main, "get_pipeline")


def _route_async_client(monkeypatch, handler):
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "src.retrieval.llm.httpx.AsyncClient",
        lambda **kw: real_async_client(transport=httpx.MockTransport(handler), **kw),
    )


@pytest.mark.asyncio
async def test_async_answer_calls_ollama_over_httpx(monkeypatch):
    from config import Config
    from src.retrieval.llm import LLMService

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"response": "You get 20 days [Source: p.md]"})

    monkeypatch.setattr(Config, "INFERENCE_BACKEND", "ollama")
    _route_async_client(monkeypatch, handler)

    answer, citations = await LLMService().agenerate_answer("How much leave?", CHUNKS)

    assert answer == "You get 20 days [Source: p.md]"
    assert citations == ["p.md"]
    assert seen["url"].endswith("/api/generate")
    assert seen["body"]["model"] == Config.MODEL_NAME


@pytest.mark.asyncio
async def test_async_answer_raises_typed_error_on_outage(monkeypatch):
    from config import Config
    from src.retrieval.llm import LLMService, LLMServiceError

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _route_async_client(monkeypatch, handler)
    for backend in ("ollama", "vllm"):
        monkeypatch.setattr(Config, "INFERENCE_BACKEND", backend)
        with pytest.raises(LLMServiceError):
            await LLMService().agenerate("hello", "sys")


def test_query_endpoint_awaits_the_async_answer(client):
    from src.main import app, get_llm_service, get_search_service
    from tests.test_tenancy_audit import _admin

    search = MagicMock()
    search.semantic_cache_lookup.return_value = None
    search.search.return_value = CHUNKS
    llm = MagicMock()
    llm.agenerate_answer = AsyncMock(return_value=("Leave is 20 days [Source: p.md]", ["p.md"]))
    app.dependency_overrides[get_search_service] = lambda: search
    app.dependency_overrides[get_llm_service] = lambda: llm
    try:
        res = client.post("/query", json={"query": "How much leave?"}, headers=_admin(client))
    finally:
        app.dependency_overrides.pop(get_search_service, None)
        app.dependency_overrides.pop(get_llm_service, None)

    assert res.status_code == 200, res.text
    assert llm.agenerate_answer.await_count == 1
    assert llm.generate_answer.call_count == 0
