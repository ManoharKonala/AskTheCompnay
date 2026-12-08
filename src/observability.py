"""LLM tracing through Langfuse.

Uses the Langfuse Python SDK 5 (OpenTelemetry based), which needs a Langfuse server >= 4.59
(docker-compose.yml runs v4). Traces are sent only when LANGFUSE_PUBLIC_KEY and
LANGFUSE_SECRET_KEY are both set; otherwise the decorated functions still run normally and
nothing leaves the process.
"""
from langfuse import Langfuse, observe
from langfuse._client.resource_manager import LangfuseResourceManager

from config import Config

__all__ = ["configure_tracing", "flush_tracing", "observe", "tracing_client", "tracing_enabled"]

_client: Langfuse | None = None


def tracing_enabled() -> bool:
    return bool(Config.LANGFUSE_PUBLIC_KEY and Config.LANGFUSE_SECRET_KEY)


def configure_tracing(span_exporter: object | None = None) -> Langfuse:
    """(Re)creates the process-wide Langfuse client that @observe reports to.

    `span_exporter` is an OpenTelemetry SpanExporter to use instead of the Langfuse server
    (tests pass an in-memory one).

    Earlier clients are shut down first: with more than one registered client the SDK refuses
    to trace calls that name no key, to avoid sending data to the wrong project.
    """
    global _client
    LangfuseResourceManager.reset()
    if tracing_enabled():
        _client = Langfuse(
            public_key=Config.LANGFUSE_PUBLIC_KEY,
            secret_key=Config.LANGFUSE_SECRET_KEY,
            base_url=Config.LANGFUSE_HOST,
            tracing_enabled=True,
            span_exporter=span_exporter,
        )
    else:
        _client = Langfuse(public_key="disabled", secret_key="disabled", tracing_enabled=False)
    return _client


def tracing_client() -> Langfuse:
    """The client used to annotate the current observation (model, input, output)."""
    return _client if _client is not None else configure_tracing()


def flush_tracing() -> None:
    """Sends buffered traces; call before a process exits."""
    if _client is not None and tracing_enabled():
        _client.flush()


configure_tracing()
