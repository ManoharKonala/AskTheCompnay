import os
import re
from urllib.parse import quote, urlsplit

# Disable Hugging Face symlinks on Windows to prevent WinError 1314 privilege error
import huggingface_hub.file_download
from dotenv import load_dotenv

huggingface_hub.file_download.are_symlinks_supported = lambda *args, **kwargs: False
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
load_dotenv()

def with_password(url: str, password: str) -> str:
    """Adds a password to a redis:// URL that has no credentials of its own."""
    scheme, separator, rest = url.partition("://")
    if not password or not separator or "@" in rest:
        return url
    return f"{scheme}://:{quote(password, safe='')}@{rest}"


class Config:
    APP_ENV = os.getenv("APP_ENV", "production").lower()
    BOOTSTRAP_ADMIN_USER = os.getenv("BOOTSTRAP_ADMIN_USER", "")
    BOOTSTRAP_ADMIN_PASSWORD = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
    # Demo accounts created on startup only when APP_ENV=dev, so the login page works on a fresh
    # dev database. An account without a password is skipped; nothing here is ever hardcoded.
    DEMO_USERS = (
        (os.getenv("DEMO_GUEST_USER", "guest"), os.getenv("DEMO_GUEST_PASS", ""), ("Public",)),
        (os.getenv("DEMO_HR_USER", "hr_staff"), os.getenv("DEMO_HR_PASS", ""), ("HR", "Public")),
        (os.getenv("DEMO_MANAGER_USER", "manager"), os.getenv("DEMO_MANAGER_PASS", ""), ("Management", "Public")),
        (os.getenv("DEMO_ADMIN_USER", "admin"), os.getenv("DEMO_ADMIN_PASS", ""), ("admin", "Public")),
    )
    # Workspace used when a token carries no "ws" claim (tokens issued before workspaces existed).
    DEFAULT_WORKSPACE = os.getenv("DEFAULT_WORKSPACE", "default")
    # Query audit logs older than this many days are deleted daily by Celery beat; 0 keeps them forever.
    AUDIT_RETENTION_DAYS = max(0, int(os.getenv("AUDIT_RETENTION_DAYS", "90")))
    MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_SIZE_MB", "25")) * 1024 * 1024
    EMBEDDING_BATCH_SIZE = max(1, int(os.getenv("EMBEDDING_BATCH_SIZE", "16")))
    KNOWN_ACL_GROUPS = tuple(
        g.strip()
        for g in os.getenv(
            "ALLOWED_ACL_GROUPS",
            "Public,HR,Management,Engineering,Finance,admin",
        ).split(",")
        if g.strip()
    )

    QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
    QDRANT_PORT = int(os.getenv("QDRANT_PORT", "6333"))
    # Whoever can query Qdrant directly reads every chunk, whatever its access groups say.
    QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "")
    QDRANT_HTTPS = os.getenv("QDRANT_HTTPS", "false").lower() == "true"

    POSTGRES_USER = os.getenv("POSTGRES_USER", "askthecompany")
    POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "")
    POSTGRES_DB = os.getenv("POSTGRES_DB", "askthecompany")
    POSTGRES_HOST = os.getenv("POSTGRES_HOST", "localhost")
    POSTGRES_PORT = int(os.getenv("POSTGRES_PORT", "5432"))
    DATABASE_URL = f"postgresql+pg8000://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"

    REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", "")
    REDIS_URL = with_password(os.getenv("REDIS_URL", "redis://localhost:6379"), REDIS_PASSWORD)
    # Chunk sizes, in estimated tokens: what is searched, what neighbouring chunks share, what the model reads.
    CHUNK_TOKENS = max(100, int(os.getenv("CHUNK_TOKENS", "400")))
    CHUNK_OVERLAP_TOKENS = min(CHUNK_TOKENS // 2, int(os.getenv("CHUNK_OVERLAP_TOKENS", "60")))
    SECTION_TOKENS = max(CHUNK_TOKENS, int(os.getenv("SECTION_TOKENS", "2048")))
    # Names of people are hidden in documents before they are stored. "spacy" uses the small built-in model instead.
    PII_NAME_MODEL = os.getenv("PII_NAME_MODEL", "gliner-community/gliner_medium-v2.5")
    # A fixed version of the default model, so that a change on its page cannot change what is hidden.
    PII_NAME_MODEL_REVISION = os.getenv("PII_NAME_MODEL_REVISION") or (
        "88c3b98b57ad5e7d66fb209ed61c53f4b1fd05da" if PII_NAME_MODEL == "gliner-community/gliner_medium-v2.5" else None
    )
    # Your own products and projects that look like names, such as "Jasmine,Dorvane". They are never hidden.
    PII_NEVER_NAMES = frozenset(
        " ".join(re.findall(r"[^\W_]+", word.lower()))
        for word in os.getenv("PII_NEVER_NAMES", "").split(",")
        if word.strip()
    )

    # Reranker score (raw, unbounded) below which a question is refused without calling the LLM.
    MIN_RERANK_SCORE = float(os.getenv("MIN_RERANK_SCORE", "-8.0"))
    # A cached answer is reused only for questions closer than this (cosine distance of BGE-M3 vectors).
    SEMANTIC_CACHE_MAX_DISTANCE = float(os.getenv("SEMANTIC_CACHE_MAX_DISTANCE", "0.06"))

    MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "localhost:9000")
    MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "")
    MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "")
    MINIO_SECURE = os.getenv("MINIO_SECURE", "false").lower() == "true"

    OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    # Langfuse tracing is on only when both keys are set (see src/observability.py).
    LANGFUSE_HOST = os.getenv("LANGFUSE_HOST", "http://localhost:3002")
    LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "")
    MODEL_NAME = os.getenv("MODEL_NAME", "llama3.1:8b")
    # Context window, in tokens. Sent to Ollama, whose own default (2048) silently cuts off longer
    # prompts; for vLLM it must not exceed the server's --max-model-len.
    LLM_CONTEXT_TOKENS = max(2048, int(os.getenv("LLM_CONTEXT_TOKENS", "8192")))

    # Inference Backend: "ollama" or "vllm"
    INFERENCE_BACKEND = os.getenv("INFERENCE_BACKEND", "ollama").lower()
    VLLM_API_URL = os.getenv("VLLM_API_URL", "http://localhost:8000/v1")
    VLLM_API_KEY = os.getenv("VLLM_API_KEY", "EMPTY")

    # Authentication Mode: "local" (JWT) or "oidc" (Keycloak/Okta)
    AUTH_MODE = os.getenv("AUTH_MODE", "local").lower()
    JWT_SECRET = os.getenv("JWT_SECRET", "")
    # How long a login lasts. Groups are looked up again on every request, so they never lag behind.
    SESSION_MINUTES = max(5, int(os.getenv("SESSION_MINUTES", "480")))
    AUTH_COOKIE_NAME = os.getenv("AUTH_COOKIE_NAME", "atc_access_token")
    COOKIE_SECURE = os.getenv(
        "COOKIE_SECURE", "true" if APP_ENV != "dev" else "false"
    ).lower() == "true"
    OIDC_ISSUER_URL = os.getenv("OIDC_ISSUER_URL", "http://localhost:8080/realms/askthecompany")
    OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "askthecompany-app")
    OIDC_AUDIENCE = os.getenv("OIDC_AUDIENCE", None)
    # Token claims that carry group names (dotted paths, e.g. "realm_access.roles"); nothing else is read.
    OIDC_GROUP_CLAIMS = tuple(
        c.strip() for c in (os.getenv("OIDC_GROUP_CLAIMS") or "groups").split(",") if c.strip()
    )
    # Groups an IdP may grant; anything else in the token is dropped. Defaults to the ACL groups + ingestor.
    OIDC_ALLOWED_GROUPS = tuple(
        g.strip()
        for g in (os.getenv("OIDC_ALLOWED_GROUPS") or ",".join((*KNOWN_ACL_GROUPS, "ingestor"))).split(",")
        if g.strip()
    )
    # When set, only users with a verified email in these domains may sign in at all.
    OIDC_ALLOWED_EMAIL_DOMAINS = tuple(
        d.strip().lower() for d in os.getenv("OIDC_ALLOWED_EMAIL_DOMAINS", "").split(",") if d.strip()
    )

    # CORS Origins for Next.js and Streamlit
    CORS_ORIGINS = [
        origin.strip()
        for origin in os.getenv(
            "CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8501"
        ).split(",")
        if origin.strip()
    ]

    _INSECURE_DEFAULTS = {
        "super_secret_key_change_me_in_production",
        "your_secure_password",
        "minioadmin",
        "admin",
        "admin123",
        "password",
        "changeme",
        "mysecret",
        "mysalt",
        "secret",
    }

    @classmethod
    def validate_runtime_secrets(cls) -> None:
        """Fail fast outside explicit dev mode if critical secrets are missing or insecure defaults."""
        if cls.APP_ENV == "dev":
            return

        errors = []
        if not cls.JWT_SECRET or cls.JWT_SECRET in cls._INSECURE_DEFAULTS or len(cls.JWT_SECRET) < 16:
            errors.append("JWT_SECRET")
        if not cls.POSTGRES_PASSWORD or cls.POSTGRES_PASSWORD in cls._INSECURE_DEFAULTS:
            errors.append("POSTGRES_PASSWORD")
        if not cls.MINIO_ACCESS_KEY or cls.MINIO_ACCESS_KEY in cls._INSECURE_DEFAULTS:
            errors.append("MINIO_ACCESS_KEY")
        if not cls.MINIO_SECRET_KEY or cls.MINIO_SECRET_KEY in cls._INSECURE_DEFAULTS:
            errors.append("MINIO_SECRET_KEY")
        if not cls.QDRANT_API_KEY or cls.QDRANT_API_KEY in cls._INSECURE_DEFAULTS:
            errors.append("QDRANT_API_KEY")
        if not urlsplit(cls.REDIS_URL).password or cls.REDIS_PASSWORD in cls._INSECURE_DEFAULTS:
            errors.append("REDIS_PASSWORD")
        admin_password = cls.BOOTSTRAP_ADMIN_PASSWORD
        if not cls.BOOTSTRAP_ADMIN_USER or not admin_password or admin_password in cls._INSECURE_DEFAULTS:
            errors.append("BOOTSTRAP_ADMIN_USER/BOOTSTRAP_ADMIN_PASSWORD")
        if "*" in cls.CORS_ORIGINS:
            errors.append("CORS_ORIGINS (wildcard '*' disallowed with credentials)")

        if errors:
            raise RuntimeError(
                f"Refusing to start in APP_ENV='{cls.APP_ENV}' with missing or insecure default "
                f"credentials: {', '.join(errors)}"
            )
