# Design Doc: AskTheCompany — Enterprise RAG over Dirty, Permissioned Data
**Problem Code:** E3
**Segment:** LLM Systems & Applied GenAI
**Author:** Manohar Konala

This document describes the system **as built**. Anything planned but not implemented is listed in
[§7 Roadmap](#7-roadmap) and nowhere else. Component versions and ports are in
[architecture_tech_stack.md](architecture_tech_stack.md).

---

## 1. Goal

AskTheCompany answers questions over heterogeneous company documents (Markdown/Confluence exports,
PDFs including scans, Slack JSON exports, CSV and Excel sheets) without ever showing a user content
they are not entitled to. It targets three failures of off-the-shelf RAG:

1. **Messy data:** tables, scanned pages and chat threads that naive splitting destroys.
2. **Duplication and drift:** the same content uploaded repeatedly, or re-uploaded as a new version.
3. **Security and privacy:** document permissions ignored at retrieval time, and personal data sent
   to models and logs.

Everything is open source and self-hosted; no document, question or answer leaves the deployment.

---

## 2. Data flow

```mermaid
graph TD
    A["POST /ingest/file (admin or ingestor)"] --> B["MinIO documents/<uuid>_<file>"]
    A --> C["Celery ingest_file_task (workspace, groups)"]
    C --> D{"Parser by extension"}
    D -->|.md| E["Split on Markdown headings"]
    D -->|.json| F["Slack: group messages into threads (gap < 10 min)"]
    D -->|.csv / .xlsx| G["pandas: one line per row, each value with its heading"]
    D -->|.pdf| H["Unstructured hi_res (layout + Tesseract OCR) + chunk_by_title"]
    E & F & G & H --> I["Presidio PII redaction (fail closed)"]
    I --> J["MinHash LSH (threshold 0.9, 128 perms) within the workspace"]
    J --> K["BGE-M3 dense + sparse"]
    K --> L["Qdrant upsert: allowed_groups, workspace_id, is_active, document_id"]
    J --> M[("PostgreSQL: documents (versioned), document_chunks")]
    C -.->|3 retries exhausted| N[("failed_ingestions (DLQ)")]

    Q["POST /query"] --> R{"Semantic cache: same workspace, groups covered, distance < 0.06, same wording"}
    R -->|hit| S["Answer + audit log"]
    R -->|miss| T["HyDE: LLM writes a hypothetical answer"]
    T --> U["Qdrant: dense + sparse prefetch, RRF, ACL + workspace + is_active filter"]
    U --> V["BGE-Reranker-v2-m3"]
    V --> W["Confidence gate"]
    W --> X["Ollama / vLLM (async)"]
    X --> Y["Citation validator"]
    Y --> Z["Answer + cache write + redacted audit log"]
```

---

## 3. Components

| Concern | Implementation |
| :--- | :--- |
| API | FastAPI (`src/main.py`), rate limited with slowapi (query 30/min, login 10/min, register 5/min) |
| Workers | Celery + Redis broker; `celery-beat` for scheduled jobs |
| Parsing | `unstructured` (PDF hi_res with Tesseract); pandas/openpyxl for CSV/XLSX; own Markdown and Slack parsers |
| PII | Microsoft Presidio with spaCy: `PERSON`, `EMAIL_ADDRESS`, `PHONE_NUMBER`, `CREDIT_CARD`, `US_SSN` |
| Deduplication | `datasketch` MinHash LSH, stored in Redis |
| Embeddings | BGE-M3 via FlagEmbedding: 1024-dim dense + lexical (sparse) weights in one pass |
| Vector store | Qdrant collection `ask_the_company`: default 1024-dim cosine vector + sparse `text-sparse`; payload index on `workspace_id` |
| Reranker | BGE-Reranker-v2-m3 (cross-encoder, CPU) |
| LLM | Ollama (default `llama3.1:8b`) or vLLM's OpenAI-compatible API, chosen by `INFERENCE_BACKEND` |
| Metadata | PostgreSQL via SQLAlchemy 2, schema managed by Alembic (applied on API start) |
| Objects | MinIO (S3-compatible) for uploaded originals |
| Cache | RedisVL vector index over question embeddings, 1-hour TTL |
| UIs | Next.js 16 app (`frontend/`), Streamlit console (`src/app.py`) |
| Observability | structlog JSON logs, Prometheus metrics, Langfuse v4 traces (SDK 5), optional |
| Evaluation | `tests/evaluation.py`: RAGAS metrics + ACL-leak checks against a live stack |

---

## 4. Key design decisions

### A. One model for dense and sparse retrieval (BGE-M3)

**Decision:** BGE-M3 produces dense and lexical vectors in a single forward pass. Both go into
Qdrant, and a query prefetches from each (twice the requested limit) and fuses them with Reciprocal
Rank Fusion in one Qdrant call.

- No separate BM25 index to keep in sync; sparse weights catch exact identifiers that dense
  embeddings blur.
- The model (~2.3 GB) is loaded once per process (`get_embedding_model()`), shared by every pipeline
  and the search service.

### B. Chunking by structure, not by fixed size

| Source | Strategy |
| :--- | :--- |
| Markdown / Confluence | One chunk per heading section |
| Slack export | Messages sorted by timestamp; a gap of 10 minutes or more starts a new thread; one chunk per thread |
| CSV / Excel | Every sheet is read with pandas; one line per row with each value behind its heading, split at about 1,000 characters |
| PDF | `unstructured` `hi_res` (layout detection, Tesseract OCR for scans), then `chunk_by_title` |

Structure-aware chunks keep a table or a thread intact instead of cutting it at an arbitrary token
count. Very long sections are not split further today.

### C. Access control at retrieval time

- Each chunk's Qdrant payload holds `allowed_groups`, `workspace_id` and `is_active`.
- The caller's groups come from their verified token: local logins embed the groups stored for the
  user in PostgreSQL at login; OIDC logins map them from the IdP token (§4.F).
- Every search adds `must` conditions: `workspace_id` equals the caller's workspace,
  `allowed_groups` contains any of the caller's groups (plus `Public`), and `is_active` is true.
- Unauthorised chunks therefore never reach the reranker or the LLM's context window. Filtering
  after retrieval would already have exposed them to the model.
- Upload ACLs come only from the `allowed_groups` form field, validated against
  `ALLOWED_ACL_GROUPS`; groups written inside a document are ignored.

### D. Grounding guardrails

1. **Confidence gate (before generation).** If reranking failed, or the top chunk's raw
   cross-encoder score is below `MIN_RERANK_SCORE` (default −8.0), the system answers "I don't have enough confident context…"
   without calling the LLM. With no chunks at all it says no authorised information was found.
2. **Prompt isolation.** Retrieved text is wrapped in `<untrusted_content>` blocks and the system
   prompt forbids following instructions found inside them.
3. **Citation validator (after generation).** The model must cite `[Source: filename]`. Citations
   of files that were not retrieved are removed; if no valid citation remains, the answer is
   replaced by a refusal.

### E. Inference and failure handling

- `INFERENCE_BACKEND=ollama|vllm` selects the backend; both are called over HTTP with httpx.
- `/query` awaits an async client, so a slow generation does not hold a server thread; HyDE runs in
  the search threadpool with a pooled blocking client.
- Any backend failure raises `LLMServiceError`; `/query` returns **503** and caches nothing. There
  is no automatic failover to another model (see Roadmap).

### F. Identity

- `AUTH_MODE=local`: bcrypt password hashes in PostgreSQL, HS256 JWTs (`JWT_SECRET`) in an
  HttpOnly cookie; cookie-authenticated writes need a CSRF header. Self-registration is admin-only
  outside `APP_ENV=dev`.
- `AUTH_MODE=oidc`: the Next.js app runs Authorization Code + PKCE (S256) against the IdP's
  discovery document, then posts the access token to `/auth/oidc/session`. The API verifies
  signature (JWKS), issuer, audience and expiry and sets the same HttpOnly cookie.
- OIDC groups are read only from `OIDC_GROUP_CLAIMS` (default `groups`) and kept only if listed in
  `OIDC_ALLOWED_GROUPS`; `OIDC_ALLOWED_EMAIL_DOMAINS` can require a verified email in given domains.

### G. Workspaces (tenancy)

- A `workspaces` table; users, documents, audit logs, failed ingestions and admin events carry a
  `workspace_id`. Existing data was moved into the `default` workspace by migration 0002.
- Tokens carry the workspace slug (`ws`); OIDC users land in `DEFAULT_WORKSPACE`.
- Isolation points: the Qdrant filter, semantic cache entries (tagged and checked), MinHash keys
  (prefixed `ws<id>|`), document version numbering, and every admin endpoint.

### H. Semantic cache

- Key: the BGE-M3 dense vector of the question. A hit needs cosine distance < 0.06 (`SEMANTIC_CACHE_MAX_DISTANCE`),
  the same words in the same order (apart from fillers such as "what is the"), the same workspace, and a cached answer whose source groups are all within the caller's groups.
- The word check is there because distance alone is not safe: in the live quality run "paid leave" and
  "unpaid leave" questions were closer (0.031) than two wordings of one question (0.041). The price is
  that a reworded question is answered by the LLM again.
- Entries expire after one hour.
- **Invalidation:** when a new version of any document is ingested, every `cache:*` entry is
  deleted. This is coarse but never serves an answer built from a superseded version.

### I. Document versions

- Re-uploading the same file name and source type in a workspace creates version N+1 in
  `documents`. The previous version's Qdrant points are marked `is_active: false` (kept, not
  deleted) and its MinHash keys are evicted, so the new version is not rejected as a duplicate.
- Qdrant writes and the PostgreSQL commit are compensated: if the commit fails, the new points are
  deleted again.
- Originals are stored in MinIO as `documents/<uuid>_<filename>`. Old versions are not served
  through the API.

### J. Ingestion reliability

- Tasks retry up to 3 times with exponential backoff and jitter. After that the job is written to
  `failed_ingestions` and shown at `GET /admin/dlq`; `POST /admin/dlq/{id}/retry` re-queues it.

### K. Audit and retention

- `audit_logs`: one row per answered question (including cache hits): user, workspace, question
  and answer **after PII redaction**, and the retrieved sources. Deleted after
  `AUDIT_RETENTION_DAYS` (default 90, `0` keeps them) by a daily `celery-beat` job.
- `admin_events`: uploads, seed ingestion, registrations, group changes and DLQ retries with actor,
  target and details. Never purged.

### L. Deployment

Docker Compose is the only supported deployment: application services (`api`, `celery-worker`,
`celery-beat`, `frontend`, `streamlit`), infrastructure (`postgres`, `redis`, `qdrant`, `minio`,
`ollama`, optional `keycloak`) and observability (`langfuse-web`, `langfuse-worker`, `clickhouse`,
`langfuse-postgres`, `prometheus`, `grafana`). All images are pinned; secrets have no defaults.

---

## 5. Verification

Automated (CI on every push):

- `pytest` against PostgreSQL and Redis: ACL filtering, forged and mis-issued tokens, upload
  validation and size limits, CSRF, DLQ, versioning and compensation, workspace isolation, PII
  redaction in audit logs, retention, OIDC group mapping, the SSO session, Langfuse span export,
  the async LLM path and Alembic upgrades of existing data.
- Static checks: ruff, mypy, bandit, pip-audit (lock file), `npm audit`; frontend lint, unit tests
  (PKCE) and build; both Docker images build.

Against a live stack (manual, `python tests/evaluation.py`):

- A golden set of 6 questions from the seed corpus, asked as different groups; any forbidden
  source in the results (an ACL leak) or a missing expected source fails the run.
- RAGAS faithfulness, answer relevancy and context recall on the generated answers.

Not yet measured: latency targets under load, and a larger evaluation set (table lookups,
multi-hop questions).

---

## 6. Why these choices

| Choice | Reason |
| :--- | :--- |
| Filter in the vector store, not after retrieval | The LLM never sees what the user may not see |
| PII redaction before embedding and before logging | Vectors, prompts and audit logs hold no raw personal data |
| Refuse rather than guess | A wrong policy answer costs more than "I don't know" |
| Unified hybrid search | One model, one index, exact-term recall without BM25 |
| Async, retried ingestion with a DLQ | Uploads never block queries; failures are visible and recoverable |
| Versions with soft deletes | Updates take effect immediately without losing history |

---

## 7. Roadmap

Not implemented; listed so the rest of this document can be read as fact.

- **Kubernetes / Helm** manifests and autoscaling of workers by queue depth.
- **Model-serving service** for BGE-M3 and the reranker shared across processes (each API and
  worker process loads its own copy today).
- **LLM failover** (circuit breaker across models or backends).
- **Per-document cache invalidation** instead of clearing the whole semantic cache.
- **Orchestration frameworks** (LlamaIndex) and hosted parsers (LlamaParse) are not used; parsing
  and retrieval are implemented directly.
- **Token-based chunk size limits** for very long sections.
- **OIDC refresh and RP-initiated logout**; workspace mapping from an IdP claim.
- **Historical-version retrieval** for auditors through the API.
- **Grafana dashboards** (Prometheus is scraped but no dashboards are provisioned).
- **More PII recognisers** (employee IDs, internal project codes, non-US identifiers).
- **Architecture decision records**: none are written yet; this document holds the decisions.
