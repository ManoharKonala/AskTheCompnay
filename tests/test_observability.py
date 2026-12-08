"""LLM tracing goes through the Langfuse SDK 5 (OpenTelemetry) API, which the Langfuse v4 server accepts."""
import secrets
from unittest.mock import MagicMock

import pytest
from langfuse import observe as real_observe
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def test_llm_and_search_use_the_real_langfuse_observe():
    from src import observability
    from src.retrieval import llm, search

    assert observability.observe is real_observe
    assert llm.observe is real_observe
    assert search.observe is real_observe


def test_tracing_is_disabled_without_keys(monkeypatch):
    from config import Config
    from src import observability

    monkeypatch.setattr(Config, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(Config, "LANGFUSE_SECRET_KEY", "")
    assert observability.tracing_enabled() is False


def test_tracing_is_enabled_with_both_keys(monkeypatch):
    from config import Config
    from src import observability

    monkeypatch.setattr(Config, "LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setattr(Config, "LANGFUSE_SECRET_KEY", "sk-lf-test")
    assert observability.tracing_enabled() is True


def test_decorated_generation_runs_when_tracing_is_off(mocker):
    from src.retrieval.llm import LLMService

    mocker.patch("src.retrieval.llm.LLMService.generate", return_value="hypothetical answer")
    assert LLMService().generate_hyde("what is the leave policy?") == "hypothetical answer"


@pytest.fixture()
def exported_spans(monkeypatch):
    """Configures a real Langfuse client whose spans land in memory instead of on a server."""
    from config import Config
    from src import observability

    monkeypatch.setattr(Config, "LANGFUSE_PUBLIC_KEY", f"pk-lf-{secrets.token_hex(6)}")
    monkeypatch.setattr(Config, "LANGFUSE_SECRET_KEY", f"sk-lf-{secrets.token_hex(6)}")
    monkeypatch.setattr(Config, "LANGFUSE_HOST", "http://langfuse.invalid:3000")
    exporter = InMemorySpanExporter()
    client = observability.configure_tracing(span_exporter=exporter)
    yield client, exporter
    monkeypatch.undo()
    observability.configure_tracing()


def test_llm_call_is_exported_as_a_generation_with_model_and_output(exported_spans, mocker, monkeypatch):
    from config import Config
    from src import observability
    from src.retrieval.llm import LLMService

    client, exporter = exported_spans
    response = MagicMock()
    response.json.return_value = {"response": "20 days"}
    mocker.patch("src.retrieval.llm.httpx.Client.post", return_value=response)
    monkeypatch.setattr(Config, "INFERENCE_BACKEND", "ollama")

    assert LLMService().generate_hyde("How much leave?") == "20 days"
    observability.flush_tracing()

    spans = {span.name: span for span in exporter.get_finished_spans()}
    call = spans["generate"]
    assert call.attributes["langfuse.observation.type"] == "generation"
    assert call.attributes["langfuse.observation.model.name"] == Config.MODEL_NAME
    assert "20 days" in call.attributes["langfuse.observation.output"]
    assert "generate_hyde" in spans
    assert client is observability.tracing_client()
