"""LLM tracing goes through the real Langfuse SDK 2.x decorators, not a silent no-op fallback."""
from langfuse.decorators import langfuse_context as real_context
from langfuse.decorators import observe as real_observe


def test_llm_service_uses_the_real_langfuse_decorators():
    from src import observability
    from src.retrieval import llm

    assert observability.observe is real_observe
    assert observability.langfuse_context is real_context
    assert llm.observe is real_observe
    assert llm.langfuse_context is real_context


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
