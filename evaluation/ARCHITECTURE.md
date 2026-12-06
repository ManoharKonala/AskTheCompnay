# AskTheCompany — Architecture Overview (As Implemented)

> **Audit Baseline:** Git commit `e15fa3d50fc6a34f713a11bee1ed5428a51b408d` (`main`).  
> This document describes the **actual implemented system** verified directly from the source code, highlighting where it diverges from the repository's design documents (`README.md`, `docs/design_doc.md`, `docs/architecture_tech_stack.md`).

---

## 1. Purpose and Core Features

**AskTheCompany** is a self-hosted Retrieval-Augmented Generation (RAG) platform intended for querying internal corporate documents (Markdown/Confluence exports, Slack JSON exports, CSV/Excel spreadsheets, and PDFs) with group-based Access Control Lists (ACLs), PII redaction, hybrid dense+sparse vector search, cross-encoder reranking, semantic caching, and local LLM synthesis.

In the current codebase (`e15fa3d`), the implemented capabilities are:
- **User Authentication & RBAC Metadata:** Local username/password registration and JWT issuance (`HS256`) via FastAPI (`src/main.py:207-251`, `src/auth/jwt.py`), plus an optional OIDC verification path (`src/auth/oidc.py`).
- **Asynchronous Document Ingestion:** Batch seed-folder ingestion (`POST /ingest`) and single-file upload (`POST /ingest/file`) backed by MinIO object storage and Celery/Redis workers (`src/main.py:314-401`, `src/celery_app.py`), with a PostgreSQL-backed Dead Letter Queue (`failed_ingestions`) and retry endpoint (`POST /admin/dlq/{dlq_id}/retry`).
- **PII Redaction & Deduplication:** Format-specific parsers (`src/ingestion/parsers.py`) invoking Microsoft Presidio (`AnalyzerEngine` / `AnonymizerEngine`), followed by Redis-backed MinHash LSH chunk deduplication (`src/ingestion/pipeline.py:122-145`).
- **Hybrid Retrieval & Reranking:** Unified dense (1024-dim) and sparse (`text-sparse`) vectors via `BAAI/bge-m3` stored in Qdrant with `allowed_groups` payload filtering, RRF fusion, and `BAAI/bge-reranker-v2-m3` cross-encoder reranking (`src/retrieval/search.py:152-256`).
- **Semantic Caching & Synthesis:** RedisVL flat vector cache lookup (`src/retrieval/search.py:79-116`), HyDE query expansion (`src/retrieval/llm.py:96-99`), confidence gating and regex citation validation (`src/retrieval/llm.py:101-173`), and local inference via Ollama or vLLM (`src/retrieval/llm.py:34-94`).
- **Dual UIs & Admin Views:** A Next.js 14 App Router UI (`frontend/src/app/`) and a legacy Streamlit UI (`src/app.py`), both exposing search, role switching, ingestion triggers, and admin audit logs (Next.js also exposes DLQ retry).

---

## 2. System Architecture

The system runs as a FastAPI API process, Celery worker(s), two optional frontend UIs (Streamlit in Compose, Next.js standalone), and supporting stateful infrastructure (PostgreSQL, Qdrant, Redis, MinIO, Ollama/vLLM, plus optional Keycloak, Langfuse, Prometheus, and Grafana).

```mermaid
graph TD
    subgraph Clients["Client Layer"]
        NX["Next.js 14 UI (frontend/)<br/>Not in docker-compose.yml"]
        ST["Streamlit UI (src/app.py)<br/>Hardcoded localhost:8000"]
    end

    subgraph API["FastAPI Gateway (src/main.py)"]
        AUTH["Auth Layer<br/>src/auth/jwt.py | src/auth/oidc.py"]
        QRY["POST /query<br/>Rate limited (slowapi in-memory)"]
        ING["POST /ingest & /ingest/file<br/>No admin role check"]
        ADM["GET /admin/logs, /admin/dlq<br/>POST /admin/dlq/{id}/retry<br/>PUT /admin/users/{u}/groups"]
        SRCH["SearchService (in-process)<br/>BGE-M3 + BGE-Reranker-v2-m3"]
        LLM["LLMService<br/>HyDE + Synthesis + Citation Regex"]
    end

    subgraph Workers["Async Workers (src/celery_app.py)"]
        CEL["Celery Worker<br/>ingest_file_task (max_retries=3)"]
        PIPE["IngestionPipeline<br/>Presidio + MinHashLSH + BGE-M3"]
    end

    subgraph Data["Stateful Infrastructure"]
        PG[("PostgreSQL<br/>users, documents, document_chunks,<br/>audit_logs, failed_ingestions")]
        QD[("Qdrant<br/>Collection: ask_the_company<br/>dense (1024) + text-sparse")]
        RD[("Redis<br/>Celery Broker/Backend +<br/>MinHashLSH + RedisVL Cache")]
        MN[("MinIO<br/>Bucket: documents")]
    end

    subgraph External["Inference, Auth & Observability"]
        OL["Ollama (/api/generate)<br/>or vLLM (/v1/chat/completions)"]
        KC["Keycloak / OIDC IdP<br/>(Optional, docker-compose)"]
        LF["Langfuse<br/>(@observe decorators)"]
        PR["Prometheus / Grafana<br/>(Scrapes host.docker.internal:8000)"]
    end

    NX -->|HTTP + Bearer JWT| API
    ST -->|HTTP + Bearer JWT| API
    AUTH -->|OIDC JWKS (falls back unverified!)| KC
    AUTH -->|Local users| PG

    ING -->|fput_object| MN
    ING -->|delay task| RD
    RD -->|consume task| CEL
    CEL --> PIPE
    PIPE -->|fget_object minio://| MN
    PIPE -->|LSH query/insert| RD
    PIPE -->|INSERT docs/chunks| PG
    PIPE -->|upsert vectors + ACLs| QD
    CEL -->|on final exception| PG

    QRY --> SRCH
    SRCH -->|RedisVL lookup/hset| RD
    SRCH -->|HyDE| LLM
    SRCH -->|query_points + RRF + ACL filter| QD
    QRY --> LLM
    LLM -->|POST| OL
    LLM -.->|traces| LF
    QRY -->|AuditLog INSERT| PG
    ADM --> PG
    ADM -->|re-dispatch| RD
    PR -.->|GET /metrics| API
```

---

## 3. Tech Stack & Architectural Assessment

| Layer | Implemented Technology | Where Used | Notes / Reality Check |
| :--- | :--- | :--- | :--- |
| **API Gateway** | FastAPI `0.111.0`, Uvicorn `0.24.0`, SlowAPI | `src/main.py` | Single-worker Uvicorn; in-memory `slowapi` rate limiter does not share state across replicas. |
| **Frontend (Primary)** | Next.js `14.2.4`, React `18.3.1`, Tailwind CSS | `frontend/` | Builds cleanly, but omitted from `docker-compose.yml` and CI; `next@14.2.4` has critical CVEs; stores JWT in `localStorage`. |
| **Frontend (Legacy)** | Streamlit `>=1.30.0` | `src/app.py` | Deployed in `docker-compose.yml`, but `API_URL` is hardcoded to `http://localhost:8000` (`src/app.py:19`), breaking Docker networking. |
| **Relational DB** | PostgreSQL 15 + SQLAlchemy `2.0.23` (`pg8000`) | `src/db/connection.py`, `src/db/models.py` | Uses `Base.metadata.create_all()` at startup; no Alembic migrations; SQLite fallback in `connection.py:14-18` is dead code. |
| **Vector DB** | Qdrant (`qdrant-client==1.15.0`) | `src/db/connection.py`, `src/ingestion/pipeline.py`, `src/retrieval/search.py` | Stores unnamed 1024-dim cosine dense vector and `text-sparse` sparse vector; no `is_active` tombstone payload or filter implemented. |
| **Embeddings & Reranker** | `FlagEmbedding==1.2.0` (`BAAI/bge-m3`, `BAAI/bge-reranker-v2-m3`) | `src/ingestion/pipeline.py:42`, `src/retrieval/search.py:33` | Loaded into **both** API process and Celery worker (~3.5+ GB RAM); pins `transformers==4.33.0` -> `tokenizers==0.13.3` (breaks on Python 3.13 without Rust). |
| **LLM Inference** | Ollama (`/api/generate`) or vLLM (`/v1/chat/completions`) | `src/retrieval/llm.py:35-94` | Synchronous `requests.post(..., timeout=60)`. No circuit breaker or fallback chain despite doc claims. |
| **Parsing & OCR** | `unstructured`, `paddleocr`, `paddlepaddle`, `pypdf`, `pypdfium2` | `src/ingestion/parsers.py` | `ConfluenceParser` uses regex; `SlackParser` uses `json.load`; `ExcelCSVParser` & `PDFParser` call `unstructured.partition` (`strategy="hi_res"` for PDFs). `pypdf`/`pypdfium2`/`llama-index` are unused in `src/`. |
| **PII Redaction** | Microsoft Presidio (`presidio-analyzer`, `presidio-anonymizer`) | `src/ingestion/parsers.py:6-39` | `AnalyzerEngine()` defaults to `en_core_web_lg` (not installed by `Dockerfile` which runs `spacy download en_core_web_sm \|\| true`), causing silent fallback to `analyzer = None` (zero redaction). |
| **Deduplication** | `datasketch` (`MinHash`, `MinHashLSH` on Redis) | `src/ingestion/pipeline.py:15-34, 123-145` | Parses `REDIS_URL` naively (`port` hardcoded to `6379`); permanently blocks re-ingestion of similar chunks. |
| **Semantic Cache** | `redisvl` (`SearchIndex`, `VectorQuery`) + `redis==5.0.1` | `src/retrieval/search.py:42-150` | Cosine distance `< 0.15`, TTL `3600s`. Broken ACL check leaks restricted multi-chunk answers; no invalidation on doc updates. |
| **Task Queue & Storage** | Celery `5.4.0` + Redis + MinIO `7.2.7` | `src/celery_app.py`, `src/main.py`, `src/ingestion/pipeline.py` | Exponential backoff + Postgres DLQ (`failed_ingestions`), but parser exceptions are caught and swallowed in `pipeline.py:110-114`, bypassing DLQ. |
| **Observability** | `prometheus-fastapi-instrumentator`, `langfuse` | `src/main.py:118-122`, `src/retrieval/llm.py:7-95` | `prometheus.yml` targets `host.docker.internal:8000`; `structlog` in `requirements.txt` is unused; Langfuse lacks env config in `.env.example`/`docker-compose.yml`. |

---

## 4. Key Modules and Important Files

| Path | Responsibility | Key Symbols |
| :--- | :--- | :--- |
| `config.py` | Loads `.env` and defines `Config` class; monkey-patches `huggingface_hub` symlinks at import time | `Config` |
| `src/main.py` | FastAPI app, lifespan DB init, MinIO init, CORS, request-ID middleware, Prometheus `/metrics`, SlowAPI rate limiter, all API routes | `lifespan`, `get_current_user_payload`, `register`, `login`, `trigger_ingestion`, `upload_and_ingest`, `query_rag`, `get_audit_logs`, `get_dlq_records`, `retry_dlq_record` |
| `src/auth/jwt.py` | `bcrypt` password hashing and `HS256` JWT creation/decoding via `python-jose` | `verify_password`, `get_password_hash`, `create_access_token`, `decode_access_token` |
| `src/auth/oidc.py` | OIDC JWT verification via `PyJWKClient` (with unsafe unverified fallback) and claim-to-group extraction | `get_jwks_client`, `verify_oidc_token` |
| `src/db/models.py` | SQLAlchemy ORM models (`User`, `Document`, `DocumentChunk`, `AuditLog`, `FailedIngestion`) | `Base`, `User`, `Document`, `DocumentChunk`, `AuditLog`, `FailedIngestion` |
| `src/db/connection.py` | SQLAlchemy engine/session setup, `get_db` dependency, Qdrant client & collection creation (`ask_the_company`) | `engine`, `SessionLocal`, `get_db`, `qdrant_client`, `init_qdrant`, `init_dbs` |
| `src/celery_app.py` | Celery app initialization, `worker_init` signal loading `IngestionPipeline`, `ingest_file_task` with retry/DLQ | `celery_app`, `init_worker_pipeline`, `ingest_file_task` |
| `src/ingestion/parsers.py` | Global Presidio initialization and 4 document parsers (`ConfluenceParser`, `SlackParser`, `ExcelCSVParser`, `PDFParser`) | `BaseParser.redact_pii`, `ConfluenceParser`, `SlackParser`, `ExcelCSVParser`, `PDFParser` |
| `src/ingestion/pipeline.py` | Redis MinHashLSH init, `IngestionPipeline` (BGE-M3 encoding, MinIO download, dedup, Postgres versioning, Qdrant upsert) | `IngestionPipeline`, `hash_token`, `get_sparse_vector`, `ingest_file`, `run_ingestion` |
| `src/retrieval/search.py` | `SearchService` (BGE-M3 + BGE-Reranker-v2-m3 + RedisVL index), semantic cache, HyDE + Qdrant hybrid ACL search + reranking | `SearchService`, `semantic_cache_lookup`, `semantic_cache_set`, `search` |
| `src/retrieval/llm.py` | `LLMService` (Ollama/vLLM clients, Langfuse `@observe`, HyDE generation, confidence gate, regex citation validator) | `LLMService`, `call_vllm`, `call_ollama`, `generate`, `generate_hyde`, `generate_answer` |
| `src/app.py` | Legacy Streamlit UI (auto-registers demo users on load, role switcher, query tab, admin tab) | `setup_demo_users` |
| `frontend/src/lib/api.ts` | Browser API client + `localStorage` JWT/user session helpers | `loginUser`, `queryRAG`, `triggerSeedIngest`, `uploadAndIngest`, `fetchAuditLogs`, `fetchDLQRecords`, `retryDLQTask` |
| `frontend/src/app/*.tsx` | Next.js App Router pages: Search (`page.tsx`), Login/Role Switcher (`login/page.tsx`), Admin/DLQ/Logs (`admin/page.tsx`) | `SearchPage`, `LoginPage`, `AdminPage` |

---

## 5. End-to-End Request Flow Trace

### Flow A: Real-Time Query (`POST /query`)

Tracing a `POST /query` request through the live code (`src/main.py:406-488`):

1. **HTTP & Middleware (`src/main.py:105-115, 407`)**:
   - `add_correlation_id_and_timing` assigns `X-Request-ID` and starts a timer.
   - `limiter.limit("30/minute")` checks the caller IP in SlowAPI's in-memory store.
2. **Authentication (`src/main.py:190-202`)**:
   - `oauth2_scheme` extracts the `Bearer` token.
   - `get_current_user_payload` dispatches to `verify_oidc_token(token)` (`AUTH_MODE=oidc`) or `decode_access_token(token)` (`AUTH_MODE=local`).
   - Extracts `username = user_payload.get("sub", "unknown_user")` and `user_groups = user_payload.get("groups", ["Public"])` (`src/main.py:416-417`).
3. **Semantic Cache Check (`src/main.py:421`, `src/retrieval/search.py:79-116`)**:
   - Runs `search.semantic_cache_lookup(query_text, user_groups)` in FastAPI's threadpool.
   - Encodes `query_text` with `BGE-M3` (dense only) and queries RedisVL `semantic_cache` (`num_results=1`).
   - If `vector_distance < 0.15` and the group check passes (`not required_groups or any(g in user_groups for g in required_groups) or "Public" in required_groups`), records a cache `AuditLog` (`src/main.py:423-435`) and returns `QueryResponse(..., cached=True)`.
4. **HyDE Expansion & Hybrid Vector Search (`src/main.py:445`, `src/retrieval/search.py:152-231`)**:
   - Calls `self._llm_service.generate_hyde(query_text)` (blocking `requests.post` to Ollama/vLLM).
   - Encodes `f"{query_text}\n{hyde_answer}"` via `BGE-M3` (`return_dense=True, return_sparse=True`).
   - Converts sparse weights into a Qdrant `SparseVector` using SHA-256 mod `2^31 - 1` (`src/ingestion/pipeline.py:51-70`).
   - Constructs an ACL filter `must=[FieldCondition(key="allowed_groups", match=MatchAny(any=list(set(user_groups + ["Public"]))))]` (`src/retrieval/search.py:184-192`). Note: **does not filter `is_active`**.
   - Calls `qdrant_client.query_points` with dense + `text-sparse` prefetch (`limit=max(20, limit * 2)`) and `FusionQuery(fusion=Fusion.RRF)`.
5. **Cross-Encoder Reranking (`src/retrieval/search.py:234-256`)**:
   - Scores `[query_text, chunk["text"]]` pairs with `FlagReranker('BAAI/bge-reranker-v2-m3')`, sorts descending, and slices `[:5]`. (If `self.reranker` is `None`, assigns fallback scores `1.0 - idx * 0.1`.)
6. **Guardrails & LLM Synthesis (`src/main.py:448`, `src/retrieval/llm.py:101-173`)**:
   - If `retrieved_chunks` is empty, returns refusal string (`llm.py:107-108`).
   - **Confidence Gate**: If `retrieved_chunks[0].get("rerank_score", 0.0) < -3.0`, refuses (`llm.py:111-112`).
   - Formats chunks into prompt with strict `[Source: filename]` instructions and calls `self.generate(prompt, system_prompt)` (Ollama or vLLM).
   - Regex `r"\[Source:\s*([^\]]+)\]"` validates citations against `valid_filenames`, stripping unmapped citations (`llm.py:149-165`).
7. **Cache Write & Audit Persistence (`src/main.py:451-488`)**:
   - Collects union of `allowed_groups` across all `retrieved_chunks` and calls `search.semantic_cache_set` (1h TTL).
   - Persists `AuditLog` in PostgreSQL via `run_in_threadpool(_record_query_audit)` and returns `QueryResponse(..., cached=False)`.

### Flow B: File Upload & Ingestion (`POST /ingest/file`)

1. Authenticated user (no admin check) uploads a file to `POST /ingest/file` (`src/main.py:357-401`).
2. Extension is mapped to `source_type` (`.md`->`confluence`, `.json`->`slack`, `.csv`/`.xlsx`->`excel`, `.pdf`->`pdf`).
3. File is streamed to a temporary local file, uploaded to MinIO (`documents/{uuid}_{filename}`), deleted locally, and `ingest_file_task.delay(f"minio://documents/{object_name}", source_type)` is queued to Redis.
4. Celery worker (`src/celery_app.py:47-81`) downloads from MinIO to a temp file, runs the parser (with Presidio PII redaction if `AnalyzerEngine` initialized), deduplicates chunks via Redis `MinHashLSH`, encodes dense+sparse vectors via `BGE-M3` (`batch_size=1`), creates a `Document` + `DocumentChunk` rows in PostgreSQL (marking prior matching filename/source_type inactive in PG only), and upserts points into Qdrant.
5. On unhandled task exception, Celery retries up to 3 times with exponential backoff, then writes a `FailedIngestion` record to PostgreSQL on final failure (though parser exceptions are caught inside `pipeline.py:110-114` and never reach Celery's retry/DLQ handler).

---

## 6. Configuration, Deployment, and Running

- **Configuration (`config.py`, `.env.example`):** Driven by environment variables loaded via `python-dotenv` (`load_dotenv()`). Defaults in `config.py` assume `localhost` services (`postgres:5432`, `qdrant:6333`, `redis:6379`, `minio:9000`, `ollama:11434`) and supply hardcoded insecure fallback secrets (`JWT_SECRET`, `POSTGRES_PASSWORD`, `MINIO_ACCESS_KEY`/`SECRET_KEY`).
- **Container Deployment (`Dockerfile`, `docker-compose.yml`):**
  - `Dockerfile` uses `python:3.11-slim`, installs OS packages (`tesseract-ocr`, `poppler-utils`, `libgl1`, etc.), installs CPU PyTorch + `requirements.txt`, attempts `python -m spacy download en_core_web_sm || true`, and starts `uvicorn src.main:app --host 0.0.0.0 --port 8000`.
  - `docker-compose.yml` defines `qdrant`, `postgres`, `redis`, `minio`, `ollama`, `keycloak` (`start-dev`), `langfuse`, `prometheus`, `grafana`, `api`, `celery-worker`, and `streamlit` (with `vllm` commented out).
  - **Known Deployment Gaps:** Next.js (`frontend/`) has no container definition; `streamlit` hardcodes `localhost:8000`; `langfuse` fails startup if `POSTGRES_PASSWORD` is unset; `prometheus.yml` scrapes `host.docker.internal:8000`; no database migration tool (e.g., Alembic) exists; no Kubernetes manifests exist despite documentation claims.
