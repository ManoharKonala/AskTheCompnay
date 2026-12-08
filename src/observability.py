"""LLM tracing through Langfuse.

Uses the Langfuse Python SDK 2.x decorator API, which matches the Langfuse 2.x server in
docker-compose.yml (the SDK 3.x line needs a Langfuse 3 server). Traces are sent only when
LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are both set; otherwise the decorated functions
still run normally and nothing leaves the process.
"""
from langfuse.decorators import langfuse_context, observe

from config import Config

__all__ = ["configure_tracing", "flush_tracing", "langfuse_context", "observe", "tracing_enabled"]


def tracing_enabled() -> bool:
    return bool(Config.LANGFUSE_PUBLIC_KEY and Config.LANGFUSE_SECRET_KEY)


def configure_tracing() -> None:
    """Points the decorators at the configured Langfuse server, or disables them."""
    if tracing_enabled():
        langfuse_context.configure(
            public_key=Config.LANGFUSE_PUBLIC_KEY,
            secret_key=Config.LANGFUSE_SECRET_KEY,
            host=Config.LANGFUSE_HOST,
            enabled=True,
        )
    else:
        langfuse_context.configure(enabled=False)


def flush_tracing() -> None:
    """Sends buffered traces; call before a process exits."""
    if tracing_enabled():
        langfuse_context.flush()


configure_tracing()
