# AskTheCompany — Architecture & Tech Stack Reference

> **Scope:** the system as built on this branch. Design rationale is in [design_doc.md](design_doc.md);
> planned work is only in its [Roadmap](design_doc.md#7-roadmap).
> **Problem Code:** E3 · LLM Systems & Applied GenAI · 100% open source, self-hosted.

## Contents

1. [System overview](#1-system-overview)
2. [Services and ports](#2-services-and-ports)
3. [Libraries](#3-libraries)
4. [Ingestion pipeline](#4-ingestion-pipeline)
5. [Query pipeline](#5-query-pipeline)
6. [Data model](#6-data-model)
7. [API surface](#7-api-surface)
8. [Security](#8-security)
9. [Observability](#9-observability)
10. [Configuration](#10-configuration)

---

## 1. System overview

Two decoupled paths share PostgreSQL, Qdrant and Redis:

| Path | Runs in | Work |
|:---|:---|:---|
| Ingestion | `api` (accepts upload) → `celery-worker` | store original, parse, redact, chunk, embed, index |
| Query | `api` | authenticate, cache check, HyDE, hybrid search, rerank, guard, generate, audit |

A large or slow upload never blocks queries: the API only stores the file in MinIO and queues a
task.

```mermaid
graph LR
    subgraph Clients
        FE[Next.js app :3000]
        ST[Streamlit :8501]
    end
    subgraph App
        API[FastAPI api :8000]
        W[celery-worker]
        B[celery-beat]
    end
    subgraph Data
        PG[(PostgreSQL)]
        Q[(Qdrant)]
        R[(Redis)]
        M[(MinIO)]
    end
    subgraph Models
        OL[Ollama / vLLM]
    end
    subgraph Observability
        LF[Langfuse web + worker]
        PR[Prometheus] --> GR[Grafana]
    end
    IDP[OIDC IdP, e.g. Keycloak]

    FE & ST --> API
    FE -. PKCE login .-> IDP
    API --> PG & Q & R & M & OL
    API -- tasks --> R --> W
    B -- schedule --> R
    W --> PG & Q & R & M
    API -. traces .-> LF
    PR -. scrape /metrics .-> API
    API -. JWKS .-> IDP
```

---

## 2. Services and ports

All from `docker-compose.yml`; images are pinned.

| Service | Image | Host port | Role |
|:---|:---|:---|:---|
| `api` | built from `Dockerfile` (python:3.11.11-slim) | 8000 | FastAPI; applies Alembic migrations on start |
| `celery-worker` | same image | — | ingestion tasks |
| `celery-beat` | same image | — | daily audit-log retention job |
| `frontend` | built from `frontend/Dockerfile` (node:20.18-alpine) | 3000 | Next.js 16 app |
| `streamlit` | same API image | 8501 | Streamlit console (`src/app.py`) |
| `postgres` | postgres:15.10-alpine | 5432 | users, workspaces, documents, audit, DLQ, admin events |
| `qdrant` | qdrant/qdrant:v1.15.4 | 6333, 6334 | dense + sparse vectors with ACL payloads |
| `redis` | redis:8.2.13-alpine | 6379 | Celery broker, semantic cache (db 0); Langfuse queues (db 2) |
| `minio` | minio/minio:RELEASE.2025-02-18T16-25-55Z | 9000, 9001 | uploaded originals (`documents`), Langfuse events (`langfuse`) |
| `ollama` | ollama/ollama:0.5.12 | 11434 | local LLM (default `llama3.1:8b`) |
| `keycloak` | quay.io/keycloak/keycloak:24.0.5 | 8080 | optional OIDC IdP (dev mode) |
| `langfuse-web` | langfuse/langfuse:4.95.0 | 3002 | tracing UI and ingestion API |
| `langfuse-worker` | langfuse/langfuse-worker:4.95.0 | — | trace processing |
| `clickhouse` | clickhouse/clickhouse-server:26.3.62.3 | — | Langfuse trace store |
| `langfuse-postgres` | postgres:15.10-alpine | — | Langfuse's own database |
| `prometheus` | prom/prometheus:v2.55.1 | 9090 | scrapes `api:8000/metrics` |
| `grafana` | grafana/grafana:11.3.1 | 3001 | dashboards (none provisioned yet) |
| `vllm` (commented out) | vllm/vllm-openai:v0.6.6.post1 | 8001 | GPU inference, enable with NVIDIA Container Toolkit |

---

## 3. Libraries

Versions from `requirements.lock` (installed with the CPU PyTorch index) and `frontend/package-lock.json`.

| Area | Package | Version |
|:---|:---|:---|
| API | fastapi / starlette / uvicorn | 0.165.2 / 1.10.0 / 0.56.0 |
| Validation | pydantic | 2.14.4 |
| Rate limiting | slowapi | 0.1.10 |
| Auth | pyjwt (local HS256 + OIDC RS256/JWKS), bcrypt | 2.15.1, 4.1.2 |
| ORM / migrations | sqlalchemy / alembic | 2.0.23 / 1.20.1 |
| Queue | celery, redis | 5.4.0, 5.0.1 |
| Parsing | unstructured (PDF `hi_res` with Tesseract) | 0.27.39 |
| PII | presidio-analyzer / presidio-anonymizer, gliner (names), spacy | 2.2.366, 0.2.30, 3.8.18 |
| Embeddings / reranker | FlagEmbedding (BGE-M3, BGE-Reranker-v2-m3), transformers, torch (CPU) | 1.4.2, 5.27.0, 2.15.0 |
| Vector client | qdrant-client | 1.15.0 |
| Semantic cache | redisvl | 0.26.0 |
| Objects | minio | 7.2.7 |
| LLM HTTP | httpx | 0.29.0 |
| Tracing | langfuse (SDK 5, OpenTelemetry) | 5.3.0 |
| Metrics / logs | prometheus-fastapi-instrumentator, structlog | 8.1.0, 26.1.0 |
| Console UI | streamlit | 1.68.0 |
| Web UI | next, react, tailwindcss | 16.5.0, 18.3, 3.4 |
| Evaluation (separate) | ragas, datasets (`requirements-eval.txt`) | — |
| OCR extras (optional) | paddleocr, paddlepaddle (`requirements-ocr.txt`) | — |

Not used: LlamaIndex, LlamaParse, LangChain (except inside the optional RAGAS evaluation).

---

## 4. Ingestion pipeline

```mermaid
sequenceDiagram
    actor Admin as Admin / ingestor
    participant API as FastAPI
    participant MinIO
    participant Worker as Celery worker
    participant Presidio
    participant Qdrant
    participant PG as PostgreSQL

    Admin->>API: POST /ingest/file (file, allowed_groups)
    API->>API: validate type, size (MAX_UPLOAD_SIZE_MB), groups, filename
    API->>MinIO: put documents/<uuid>_<file>
    API->>PG: admin_events: document.upload
    API->>Worker: ingest_file_task(path, source_type, groups, workspace_id)
    Worker->>MinIO: download
    Worker->>Worker: parse by structure
    Worker->>Presidio: redact text and headings
    Worker->>Worker: split into chunks (to search) inside sections (to read)
    Worker->>Worker: BGE-M3 dense + sparse (batched)
    Worker->>Qdrant: upsert points (groups, workspace_id, is_active, document_id)
    Worker->>Qdrant: mark previous version is_active=false
    Worker->>PG: documents v(N+1), document_chunks (single commit)
    Note over Worker,Qdrant: commit failure → delete the new points (compensation)
    Note over Worker,PG: 3 failed attempts → failed_ingestions (DLQ)
```

Supported uploads: `.md` (headings), `.json` (Slack export, threads split at 10-minute gaps),
`.csv` / `.xlsx`, `.pdf`.

---

## 5. Query pipeline

```mermaid
sequenceDiagram
    actor User
    participant API as FastAPI /query
    participant Cache as RedisVL cache
    participant LLM as Ollama / vLLM
    participant Qdrant
    participant Rerank as BGE-Reranker
    participant PG as PostgreSQL

    User->>API: question (cookie or Bearer token)
    API->>API: verify token → user, groups, workspace
    API->>Cache: nearest cached question (distance < 0.06, same wording, same workspace, groups covered)
    alt hit
        Cache-->>API: answer
    else miss
        API->>LLM: HyDE hypothetical answer
        API->>Qdrant: dense + sparse prefetch, RRF, filter (workspace, groups, is_active)
        API->>Rerank: score candidates
        alt reranking failed or top score < MIN_RERANK_SCORE (-8.0)
            API-->>User: "not enough confident context" (no LLM call)
        else
            API->>LLM: grounded prompt with untrusted_content blocks (async)
            API->>API: drop invalid citations; refuse if none valid
            API->>Cache: store (1 h TTL, groups, workspace)
        end
    end
    API->>PG: audit_logs (PII-redacted question and answer)
    API-->>User: answer, citations, retrieved chunks
```

An LLM outage returns 503 and nothing is cached.

---

## 6. Data model

PostgreSQL (Alembic revisions `0001_initial_schema`, `0002_workspaces_and_admin_events`):

| Table | Key columns |
|:---|:---|
| `workspaces` | `id`, `slug` (unique), `name` |
| `users` | `username`, `hashed_password`, `groups` (JSON), `workspace_id` |
| `documents` | `filename`, `source_type`, `filepath`, `version`, `is_active`, `workspace_id` |
| `document_chunks` | `document_id`, `chunk_index`, `text_content` (redacted), `allowed_groups` |
| `audit_logs` | `user_id`, `workspace_id`, redacted `query` / `response`, `retrieved_chunks`, `timestamp` |
| `failed_ingestions` | `filepath`, `source_type`, `allowed_groups`, `error_message`, `retry_count`, `status`, `workspace_id` |
| `admin_events` | `workspace_id`, `actor`, `action`, `target`, `details` (JSON), `timestamp` |

Qdrant collection `ask_the_company`: default 1024-dim cosine vector (dense), sparse vector
`text-sparse`; payload `text`, `filename`, `source_type`, `allowed_groups`, `workspace_id`,
`is_active`, `document_id`, `chunk_id`, `chunk_index`, `section_text` (the text the model reads around a chunk).

---

## 7. API surface

| Method & path | Who | Purpose |
|:---|:---|:---|
| `POST /auth/token` | anyone (local mode) | password login, sets HttpOnly cookie |
| `POST /auth/oidc/session` | anyone (OIDC mode) | exchange a verified IdP access token for the cookie |
| `POST /auth/register` | admin (anyone in `APP_ENV=dev`) | create a local user in the admin's workspace |
| `POST /auth/logout`, `GET /auth/me` | signed in | end session / current user and workspace |
| `PUT /admin/users/{username}/groups` | admin | change a user's groups (same workspace) |
| `POST /ingest/file` | admin, ingestor | upload a document with its ACL groups |
| `POST /ingest` | admin, ingestor | ingest the bundled seed corpus |
| `POST /query` | signed in | ask a question |
| `GET /admin/logs`, `GET /admin/events` | admin | query audit log, admin event trail |
| `GET /admin/dlq`, `POST /admin/dlq/{id}/retry` | admin | dead letter queue |
| `GET /health/live`, `GET /health/ready`, `GET /health` | anyone | liveness, readiness (Postgres, Qdrant, Redis, LLM) |
| `GET /metrics` | Prometheus | request metrics |

---

## 8. Security

| Control | Where |
|:---|:---|
| ACL + workspace + `is_active` filter on every vector search | `src/retrieval/search.py` (`build_acl_filter`) |
| Workspace scoping of cache, versions and admin views | `search.py`, `ingestion/pipeline.py`, `main.py` |
| PII redaction before embedding and in audit logs; fail closed | `ingestion/parsers.py`, `main.py` |
| Upload validation: extension allowlist, size cap, sanitised filename, known groups only | `main.py` |
| No default secrets: startup refuses missing, known-insecure or placeholder values and insecure cookies | `config.py` (`validate_runtime_secrets`) |
| Qdrant API key and Redis password; every port bound to `127.0.0.1`, only Caddy published | `docker-compose.yml`, `src/db/connection.py` |
| HTTPS through Caddy (profile `https`), security headers, `/metrics` not exposed | `Caddyfile` |
| Groups and workspace of built-in accounts read from the database on every request | `main.py` (`_with_current_access`) |
| Every query audit row names the person, SSO users included | `main.py` (`_record_query`), migration 0003 |
| A file that other groups can read is only replaced on confirmation, by someone who can read it | `main.py`, `ingestion/pipeline.py` |
| Secrets kept out of images | `.dockerignore` |
| HttpOnly session cookie, CSRF header for cookie-authenticated writes, CORS allowlist | `main.py` |
| OIDC: JWKS signature, issuer, audience, expiry; group claim and group allowlists; email-domain allowlist | `src/auth/oidc.py` |
| Rate limits on login, register, SSO session and query | `main.py` (slowapi) |
| Prompt-injection isolation and citation validation | `src/retrieval/llm.py` |
| Supply chain: locked dependencies, pip-audit, npm audit, bandit, pinned images | CI, `requirements.lock`, compose |

---

## 9. Observability

- **Logs:** structlog JSON to stdout from the API and workers.
- **Metrics:** `prometheus-fastapi-instrumentator` exposes `/metrics`; Prometheus scrapes
  `api:8000`. Grafana is deployed without provisioned dashboards.
- **Traces:** Langfuse SDK 5 (`src/observability.py`) records spans for search and generations for
  every LLM call (model, prompt, output). Enabled only when `LANGFUSE_PUBLIC_KEY` and
  `LANGFUSE_SECRET_KEY` are set; the API reaches the server at `LANGFUSE_INTERNAL_HOST`
  (default `http://langfuse-web:3000`). Questions are traced before audit-log redaction, so
  restrict access to the Langfuse project accordingly.
- **Health:** `/health/ready` reports each dependency; compose health checks gate start order.

---

## 10. Configuration

Every setting is an environment variable read in `config.py`; `.env.example` lists them all with
placeholders. Groups that matter most:

| Group | Variables |
|:---|:---|
| Secrets (required) | `JWT_SECRET`, `POSTGRES_PASSWORD`, `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`, `BOOTSTRAP_ADMIN_USER` / `BOOTSTRAP_ADMIN_PASSWORD`, Langfuse and Keycloak secrets |
| Auth | `AUTH_MODE`, `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, `OIDC_AUDIENCE`, `OIDC_GROUP_CLAIMS`, `OIDC_ALLOWED_GROUPS`, `OIDC_ALLOWED_EMAIL_DOMAINS`, `COOKIE_SECURE`, `CORS_ORIGINS` |
| Tenancy and audit | `DEFAULT_WORKSPACE`, `ALLOWED_ACL_GROUPS`, `AUDIT_RETENTION_DAYS` |
| Inference | `INFERENCE_BACKEND`, `MODEL_NAME`, `LLM_CONTEXT_TOKENS`, `OLLAMA_HOST`, `VLLM_API_URL`, `VLLM_API_KEY` |
| Ingestion | `MAX_UPLOAD_SIZE_MB`, `EMBEDDING_BATCH_SIZE` |
| Frontend build | `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_AUTH_MODE`, `NEXT_PUBLIC_OIDC_ISSUER_URL`, `NEXT_PUBLIC_OIDC_CLIENT_ID` |
