# AskTheCompany — Agent Remediation Handoff & Remaining Roadmap

> **Purpose:** Read this file alongside [FINDINGS.csv](FINDINGS.csv), [EVALUATION.md](EVALUATION.md), and [ARCHITECTURE.md](ARCHITECTURE.md) before making any changes. It captures the exact current state of the repository, locked user decisions, what has already been fixed and verified, and the remaining ordered work queue.

---

## 1. Current Repository State

- **Git Branch:** `remediation/audit-fixes` (branched from audit baseline `e15fa3d` and pushed to `origin`).
- **Latest Audit Tracker Commit:** `d83e3ae` (`docs(audit): add evaluation reports and update findings tracker through F-014`).
- **Findings Progress (31 total in [FINDINGS.csv](FINDINGS.csv)):**
  - **8 `FIXED`:** `F-001`, `F-002`, `F-003`, `F-004`, `F-005`, `F-006`, `F-013`, `F-014`
  - **1 `PARTIAL`:** `F-012` (test isolation & dead SQLite fallback removed; Alembic migrations remain in Phase D)
  - **22 `OPEN`:** Remaining Phase B (`F-015`, `F-007`, `F-011`), Phase C (`F-008`, `F-009`, `F-010`, `F-018`, `F-019`, `F-021`, `F-022`, `F-023`), Phase D (`F-016`, `F-017`, `F-024`, `F-025`, `F-026`, `F-027`, `F-030`, plus `F-012` Alembic & Fresh-DB dev seeding), and Phase E deferred items (`F-020`, `F-028`, `F-029`, `F-031`).

### Completed Commits on `remediation/audit-fixes`

| Commit | Finding | Summary of What Changed |
| :--- | :--- | :--- |
| `8947f17` | `F-012` (`PARTIAL`) | Removed dead SQLite fallback around lazy `create_engine` in `src/db/connection.py`; isolated `tests/conftest.py` using `StaticPool` in-memory SQLite and patched `init_dbs` in `client` fixture. |
| `373a0cb` | `F-002` (`FIXED`) | Fixed semantic cache ACL leakage in `src/retrieval/search.py` and `src/main.py`: requires user groups to be a superset of all cached `allowed_groups`, rejects empty `allowed_groups`, increased `num_results=20` to prevent shadowing, and skips caching empty/refused answers. |
| `f62a544` | `F-001` (`FIXED`) | Removed all unverified JWT fallbacks (`get_unverified_claims`, `verify_signature: False`) in `src/auth/oidc.py`; enforces RS256/384/512, signature, `exp`, `iss`, and `aud`; added `_require_admin` helper in `src/main.py` and negative RBAC tests for all 4 `/admin/*` routes. |
| `afa2293` | `F-003` (`FIXED`) | Replaced fail-open global Presidio init in `src/ingestion/parsers.py` with fail-closed `init_presidio()` using `NlpEngineProvider` + `en_core_web_sm`; `IngestionPipeline.__init__` fails fast before loading `BGE-M3`; removed `\|\| true` from `Dockerfile` spaCy download. |
| `f8b988a` | `F-004` (`FIXED`) | Added `APP_ENV` (default `"production"`), `BOOTSTRAP_ADMIN_USER/PASSWORD`, and `MAX_UPLOAD_BYTES` (25MB default) to `config.py`/`.env.example`; restricted `/auth/register` to admin-only outside `APP_ENV=dev`, forbade extra fields (`groups`/`role`) on `UserRegister`, seeded bootstrap admin in lifespan, restricted `/ingest` and `/ingest/file` to `admin`/`ingestor`, sanitized uploaded filenames, and enforced streaming size caps. |
| `8b1d6e8` | `F-005` (`FIXED`) | Added `validate_allowed_groups` against `Config.KNOWN_ACL_GROUPS`; removed in-file `> **Allowed Groups:**` parsing in `ConfluenceParser` and filename heuristics in `ExcelCSVParser`; made `allowed_groups` form field mandatory (`400` on missing/empty/unknown) on `POST /ingest/file`; added `allowed_groups` column to `FailedIngestion` and updated `SEED_FILE_ACLS`, `frontend/src/app/admin/page.tsx`, `frontend/src/lib/api.ts`, and `src/app.py`. |
| `2c59c29` | `F-006` (`FIXED`) | Upgraded `next` from `14.2.4` to `^16.5.0` via `npm audit fix --force` (`0` vulnerabilities in `npm audit`), updated `frontend/tsconfig.json`, and committed `frontend/package-lock.json`. |
| `cbf95f1` | `F-013` (`FIXED`) | Added `Config.validate_runtime_secrets()` failing startup outside `APP_ENV=dev` if `JWT_SECRET`, `POSTGRES_PASSWORD`, `MINIO_*`, or `BOOTSTRAP_ADMIN_PASSWORD` are missing or insecure defaults; made `src/auth/jwt.py` read `Config.JWT_SECRET` dynamically; removed hardcoded secrets from `docker-compose.yml` using `${VAR:?...}`. |
| `38147c1` | `F-014` (`FIXED`) | Moved browser auth to `HttpOnly; SameSite=Lax` cookies (`Secure` outside `dev`) while keeping `Authorization: Bearer`; added CSRF custom-header check (`X-Requested-With: XMLHttpRequest` or `X-CSRF-Check: 1`) on cookie-authenticated mutating routes; added `POST /auth/logout` and `GET /auth/me`; restricted CORS methods/headers; removed `atc_token` `localStorage` storage and hardcoded demo passwords from `frontend/` (`NEXT_PUBLIC_DEMO_MODE=true` gate only prefills username). |

---

## 2. Environment, Verification Baseline & Known Runtime Gaps

### Verified Checks (as of `38147c1`)
- **Python Environment:** Must use **Python 3.11** (Python 3.13 fails building `tokenizers==0.13.3` required by `FlagEmbedding==1.2.0` -> `transformers==4.33.0` without Rust). `en_core_web_sm` must be installed in the 3.11 venv (`python -m spacy download en_core_web_sm`).
- **Backend Tests:**
  - Full suite at `cbf95f1` (`F-013`): **`25 passed`** (`pytest tests/ -v`).
  - `tests/test_api.py` at `38147c1` (`F-014`): **`16 passed`** (`pytest tests/test_api.py -v`).
- **Strict `ruff`:** Passed (`0` errors) on all files modified across `F-001..F-014`. Untouched files (e.g. `tests/evaluation.py`, etc.) still have strict lint errors to be resolved in `F-026`; run `ruff check src/ tests/ config.py` to view current exact count.
- **Frontend:**
  - `npm audit`: **`0 vulnerabilities`** (down from 1 critical, 1 high).
  - `npx tsc --noEmit`: Passed (`0` errors).
  - `npx next build --webpack`: Passed (`next@16.5.0`). Note: on restricted Windows sandboxes, Next.js 16 Turbopack fails PostCSS loopback IPC (`connect EACCES 127.0.0.1:...`), while `--webpack` (or standard unsandboxed environments) succeeds.
- **`bandit -r src/ config.py`:** Still has `7` baseline issues in `src/app.py` (`6 Medium B113` missing `timeout` on `requests`, `1 Low B110` `try/except/pass`).

### UNVERIFIED / Not Installed
- **Docker Compose / Live Services:** Docker Desktop daemon was not running on the host (`open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified`). `Qdrant`, `Postgres`, `Redis`, `MinIO`, `Ollama/vLLM`, `Keycloak`, `Langfuse`, `Prometheus`, `Grafana`, and `Celery` worker runtime behavior are **UNVERIFIED**.
- **Unavailable Host Scanners:** `mypy`, `pip-audit`, `semgrep`, `gitleaks`, and `trivy` are not installed on the host.
- **Local Untracked Artifacts:** `frontend/next-env.d.ts` and `frontend/tsconfig.tsbuildinfo` exist locally from `next build` (not committed; consider adding to `.gitignore` in Phase D).

---

## 3. Locked User Decisions & Rules (Do Not Re-Ask)

1. **Public Auth / API Shape (`F-014`, `F-004`, `F-005`):**
   - Keep `Authorization: Bearer` alongside `HttpOnly` cookie auth + CSRF custom-header guard on cookie-auth mutating routes.
   - `APP_ENV` defaults to `"production"`; dev behavior requires explicit `APP_ENV=dev`.
   - `POST /auth/register` is admin-only outside `APP_ENV=dev`, forbids `groups`/`role` in payload, and always sets `groups=["Public"]`.
   - `POST /ingest/file` requires explicit `allowed_groups` form field (rejects missing/empty/unknown with `400`); never trusts filenames or in-file headers.
2. **Escalation Triggers (Ask User Before Proceeding):**
   - Deleting `src/app.py` (Streamlit UI).
   - Any DB schema change requiring a data migration on existing rows.
   - Swapping the embedding/reranker library (`FlagEmbedding` / `BAAI/bge-m3` / `BAAI/bge-reranker-v2-m3`).
   - Changing the public API shape beyond the approved decisions above.
   - Changing the storage backend (e.g., replacing MinIO).
3. **Engineering Rules:**
   - **One finding at a time:** red test -> fix -> green test -> strict `ruff` -> commit `fix(F-0XX): <what>` -> update `evaluation/FINDINGS.csv` (`status` + `commit`).
   - **Never weaken tests or lint rules** (`# noqa` / ruff `--ignore` disallowed).
   - **Never claim what wasn't run:** Mark unexecuted runtime checks `UNVERIFIED` with exact runnable commands.
   - **Keep `.env.example` in sync** with every new environment variable; never commit secrets.

---

## 4. Remaining Work Queue (Execute in Order)

### Phase B (Remaining P0 Security & Reliability)

1. **`F-015` — Streamlit XSS Escaping (`src/app.py`)**
   - Wrap UI execution under `if __name__ == "__main__":` (or extract pure HTML render helpers `render_answer_card_html`, `render_chunk_card_html`) and apply `html.escape()` to `answer`, `filename`, `text_content`, `source_type`, `badge_class`, and every `allowed_groups` badge rendered via `unsafe_allow_html=True` (and sidebar group badges).
   - **Red->Green Test:** Pass `<script>alert(1)</script>`, `<img src=x onerror=alert(1)>`, and `<b>HR</b>` in chunk/answer payloads and assert raw tags are absent and escaped `&lt;script&gt;` is present.
2. **`F-007` — Stop Swallowing Ingestion Errors (`src/ingestion/pipeline.py`, `src/celery_app.py`)**
   - In `IngestionPipeline.ingest_file`, re-raise parser, MinIO, DB, and Qdrant exceptions instead of logging and returning cleanly; ensure temp file cleanup runs in `finally`. Also check `ExcelCSVParser.parse` / `PDFParser.parse` in `src/ingestion/parsers.py` (`try/except` returning `[]` silently hides `unstructured` failures — re-raise so corrupt PDFs/CSVs retry and enter DLQ).
   - **Red->Green Test:** Run `ingest_file_task` in eager mode (or simulated final retry `retries=max_retries`) on a corrupt file and assert it raises and writes a `FAILED` record into `failed_ingestions`.
3. **`F-011` — Typed LLM Outage Handling (`src/retrieval/llm.py`, `src/main.py`)**
   - Define `class LLMServiceError(Exception)` and raise it from `call_vllm` / `call_ollama` on HTTP/request/timeout/response-shape errors instead of returning `"Error: Unable to reach..."`.
   - In `src/main.py` `/query` (and `SearchService.search` HyDE call), catch `LLMServiceError` and return HTTP `502`/`503` (never HTTP `200`, never write error messages to semantic cache).
   - **Red->Green Test:** Mock Ollama/vLLM connection failure -> assert `/query` returns `502`/`503` and `semantic_cache_set` is not called.

---

### Phase C (Correctness & Reliability)

4. **`F-008` — Qdrant `is_active` Tombstones & Cache Eviction on Re-Ingest (`src/ingestion/pipeline.py`, `src/retrieval/search.py`, `src/main.py`)**
   - Add `"is_active": True` to Qdrant point payloads in `ingest_file`.
   - When a document (`filename`, `source_type`) is replaced/re-ingested, update prior Qdrant points (matching `document_id` or `filename`+`source_type`) via `qdrant_client.set_payload(..., payload={"is_active": False}, ...)` (or filter by `must=[FieldCondition(key="document_id", ...)]`).
   - Add `FieldCondition(key="is_active", match=MatchValue(value=True))` to `acl_filter` in `SearchService.search`.
   - Invalidate semantic cache entries that could serve stale or newly restricted content when a document is retired/replaced (e.g. track `doc_ids`/`source_docs` in cache payload and delete matching `cache:*` keys on re-ingest, or clear affected cache entries).
5. **`F-009` — MinHash LSH Versioning & Redis URL Parsing (`src/ingestion/pipeline.py`)**
   - Fix `MinHashLSH` Redis connection config using `urllib.parse.urlparse(Config.REDIS_URL)` (support password/username, custom port, `db`, and `rediss://` TLS instead of naive `.split("://")[1].split(":")[0]` + hardcoded `6379`).
   - Scope LSH deduplication so replacing/re-ingesting a document does not get blocked by chunks belonging to an older/inactive version of the same document (`filename`), and include `version` in `lsh_key` (or remove old version's keys before checking/inserting).
6. **`F-010` — Aggregate Colliding Sparse Indices (`src/ingestion/pipeline.py`)**
   - In `get_sparse_vector`, accumulate `lexical_weights` into a `Dict[int, float]` keyed by `hash_token(str(token))` (summing or taking `max` on hash collisions) before sorting keys into unique `indices` and `values`.
7. **`F-019` — Thread-Safe DB Sessions in `/query` (`src/main.py`)**
   - Remove shared request `db: Session` from `_record_cache_audit` and `_record_query_audit` inside `run_in_threadpool`; open and close a dedicated `db_connection.SessionLocal()` inside each threadpool function.
8. **`F-018` — Confidence Gate Fail-Closed, Prompt Delimiters & Strict Citation Refusal (`src/retrieval/search.py`, `src/retrieval/llm.py`)**
   - In `SearchService.search`, do **not** assign synthetic `1.0 - idx * 0.1` scores when `self.reranker is None` (fail closed or mark `rerank_available=False` so `LLMService.generate_answer` refuses if reranker is unavailable, or require explicit config).
   - Wrap retrieved document chunks with clear prompt-injection delimiters (e.g. `<untrusted_document_chunk index="...">...</untrusted_document_chunk>`) and instruct the system prompt to treat chunk text strictly as data, ignoring any instructions inside documents.
   - In `LLMService.generate_answer`, if `citations` is empty after validation (no valid `[Source: filename]` citations), refuse instead of returning ungrounded claims.
9. **`F-022` — `/health/live` and `/health/ready` Probes (`src/main.py`)**
   - Keep `/health/live` returning `200 {"status": "alive"}` (liveness).
   - Add `/health/ready` (and align `/health`) returning HTTP **`503`** when PostgreSQL, Qdrant, Redis, or configured LLM backend (`OLLAMA_HOST` / `VLLM_API_URL`) is unreachable.
10. **`F-023` — Idempotent Ingestion & Compensation (`src/ingestion/pipeline.py`)**
    - Ensure retries do not create orphaned active PostgreSQL `Document` rows or duplicate versions if Qdrant upsert fails: compute a content hash / idempotency check or compensate (rollback/delete newly inserted PG `Document`/`DocumentChunk` and restore prior version `is_active=1` if Qdrant upsert raises).
11. **`F-021` — Configurable Embedding Batch Size (`src/ingestion/pipeline.py`, `config.py`)**
    - Replace hardcoded `batch_size=1` in `self.model.encode(...)` with `Config.EMBEDDING_BATCH_SIZE` (default `16`, configurable via `.env.example`).

---

### Phase D (Build, CI, Wiring, Verification)

12. **`F-016` — Clean Dependencies & Lockfile (`requirements.txt`, lockfile)**
    - Resolve/modernize `requirements.txt` so it installs cleanly in minutes on Python 3.11 (and ideally 3.13) without backtracking or Rust build failures; bump `FlagEmbedding`/`transformers` if compatible without breaking `BGEM3FlagModel`/`FlagReranker` APIs (check Rule 8: do NOT swap the embedding/reranker library without asking!).
    - Audit & drop verified-unused dependencies (`llama-index` unused in `src/` — note `tests/evaluation.py` uses `SimpleDirectoryReader` unless updated; `structlog` if unused or use it in `F-024`; duplicate `python-jose` vs `PyJWT`; extra `opencv-*` if unused). Split `dev`/`eval`/`ocr` extras if helpful and commit a lockfile (`requirements.lock` or `uv.lock`).
13. **`F-012` (cont.) — Alembic Database Migrations (`alembic/`, `src/db/connection.py`, `src/main.py`)**
    - Initialize Alembic, generate an initial migration matching `src/db/models.py` (`User`, `Document`, `DocumentChunk`, `AuditLog`, `FailedIngestion`), and replace `Base.metadata.create_all()` in app `lifespan` (and `init_postgres()`) with migrations (keeping test SQLite setup isolated in `tests/conftest.py`).
14. **`F-017` — Frontend Dockerfile, Compose Wiring, Healthchecks & Non-Root Users (`frontend/Dockerfile`, `Dockerfile`, `docker-compose.yml`, `src/app.py`)**
    - Add `frontend/Dockerfile` (non-root user) and `frontend` service to `docker-compose.yml` (`NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_DEMO_MODE`).
    - Fix `src/app.py:18` to read `API_URL = os.getenv("API_URL", "http://localhost:8000")`.
    - Add non-root user to backend `Dockerfile` and `healthcheck` directives + resource/restart settings in `docker-compose.yml`.
    - Fix Langfuse `DATABASE_URL` / env vars cleanly.
15. **`F-030` — Pin Image Digests/Versions, Remove External DNS, Document MinIO License (`docker-compose.yml`, `NOTES.md`)**
    - Replace all `:latest` tags (`qdrant`, `minio`, `ollama`, `prometheus`, `grafana`) with pinned versions/digests.
    - Remove `dns: [8.8.8.8, 8.8.4.4]` from `ollama` in `docker-compose.yml`.
    - Create `NOTES.md` noting MinIO's `AGPLv3` licensing risk for user decision (do not change storage backend without approval).
16. **`F-024` — Observability Fixes (`prometheus.yml`, `src/main.py`, `src/retrieval/llm.py`, `.env.example`, `docker-compose.yml`)**
    - Change `prometheus.yml` scrape target from `host.docker.internal:8000` to `api:8000`.
    - Bind `X-Request-ID` into structured JSON logging (`structlog` or `logging` filter/formatter) across requests.
    - Add `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` to `.env.example` and `docker-compose.yml` `api` service; add retrieval/rerank spans.
17. **`F-026` & `F-027` — Strict CI, Type Checking & Frontend Lint (`.github/workflows/ci.yml`, `frontend/package.json`, `frontend/.eslintrc.json`)**
    - Add `eslint`, `eslint-config-next`, and `.eslintrc.json` to `frontend/` so `npm run lint` runs non-interactively.
    - Clean remaining strict `ruff` errors across `src/`, `tests/`, `config.py` and remove `--ignore E501,E402,F401,F841,B008` from `.github/workflows/ci.yml`.
    - Add `mypy` (or `pyright`), `bandit`, `pip-audit` (or `uv` audit), and frontend `npm ci` + `npm run lint` + `npx tsc --noEmit` + `npm run build` + `npm audit` to `.github/workflows/ci.yml`.
    - Remove `|| true` from `spacy download` in `.github/workflows/ci.yml`.
18. **Fresh-DB Dev Seeding DX (`src/main.py` or seed script)**
    - Only when `APP_ENV == "dev"` (never in production!), allow optional dev-mode demo user seeding (passwords read from env, never hardcoded) so Next.js login works out-of-the-box on a clean dev DB.
19. **`F-025` — Fix RAGAS Evaluation Harness (`tests/evaluation.py`)**
    - Replace `search_service.hybrid_search(..., top_k=2)` with `search_service.search(..., limit=2)`.
    - Generate real answers via `LLMService.generate_answer()` instead of copying `ground_truth`.
    - Align salary-band ground truths with `data/seed/excel/employee_salary_bands.csv` (`L1`, `L2`, `M1`, `D1`).
    - Mark live execution `UNVERIFIED` unless Ollama/Qdrant are running.
20. **Final Smoke Test (or Runnable Checklist if Docker Unavailable)**
    - If Docker is running: `docker compose up -d`, ingest seed docs, verify Presidio PII redaction, query as `Public` vs `HR` vs `admin` verifying ACLs, verify semantic cache isolation across groups, force a corrupt file verifying Celery DLQ + `/admin/dlq/{id}/retry`, send forged OIDC token verifying `401`.
    - If Docker is unavailable: provide the exact runnable command checklist and mark live smoke test `UNVERIFIED`.

---

### Phase E (approved by the owner and done; see §7)
Originally out of scope until approved:
- `F-020`: Split embedding/reranking into separate inference service + async `httpx` LLM client.
- `F-028`: Audit-log PII redaction, multi-tenancy, retention policies, document upload audit logs.
- `F-029`: Real OIDC Authorization Code + PKCE browser flow in Next.js.
- `F-031`: Full documentation rewrite (`README.md`, `docs/`, `sentient_foundation_pitch_deck.md`).

---

## 5. Final Verification Checklist Before Reporting

- [ ] Every finding `F-001..F-031` is present in [FINDINGS.csv](FINDINGS.csv) with a valid `status` (`FIXED` / `PARTIAL` / `UNVERIFIED` / `DEFERRED` / `WONTFIX`) and commit hash (where fixed).
- [ ] `ruff check src/ tests/ config.py` passes with `0` errors and no new ignores.
- [ ] `pytest tests/ -v` passes with `0` failures/errors.
- [ ] `cd frontend && npm run lint && npx tsc --noEmit && npm run build && npm audit` passes with `0` errors and `0` vulnerabilities.
- [ ] `bandit -r src/ config.py` re-run and delta reported honestly.
- [ ] All unexecuted runtime checks (e.g. Docker Compose, Ollama, Keycloak, RAGAS live run) are explicitly labeled `UNVERIFIED` with exact runnable commands.

---

## 6. Status at handoff (Phase D complete)

All Phase B, C and D findings are committed on `remediation/audit-fixes`. Last commits: F-026 `e51db39`,
dev demo seeding `15d6e88`, F-025 `912f9bc`.

Verified locally (Windows, Python 3.11 venv from `requirements.lock`):
- `ruff check src/ tests/ alembic/ config.py`: 0 errors, no ignored rules (`pyproject.toml`).
- `mypy` (config in `pyproject.toml`, real packages installed): no issues in 17 files.
- `bandit -r src/ config.py`: 0 issues, no `# nosec`.
- Frontend: `npm run lint`, `npx tsc --noEmit`, `npx next build --webpack`, `npm audit`: all clean, 0 vulnerabilities.

Verified in CI on `remediation/audit-fixes` (commit `7d2fe2c`): the full `pytest` suite, ruff, mypy, bandit and the
frontend job all pass. Locally, importing `unstructured` hangs on this Windows machine, so run pytest in CI or Linux.

F-032 (`44de1c7`): transformers 5.27 and sentence-transformers 6.3 clear the last pip-audit advisories. Every other
flagged package was upgraded earlier (FastAPI 0.165 / Starlette 1.10, uvicorn, pillow 13, streamlit, soupsieve 4,
python-dotenv), and python-jose was replaced by PyJWT.

UNVERIFIED (need services):
- BGE-M3 and bge-reranker-v2-m3 with the real BAAI weights on transformers 5 (only small local XLM-R models were
  checked): ingest the seed corpus and compare retrieval and rerank scores with a run on the previous lock.
- Live RAGAS run: `pip install -r requirements-eval.txt`, then `python tests/evaluation.py`
  (or `--no-ragas` for the retrieval and ACL checks only). Needs Qdrant with the seed corpus and Ollama/vLLM.
- Docker smoke test: `docker compose up -d`, then `POST /ingest` as admin, query as Public, HR and admin
  to check ACLs and PII redaction, corrupt a file to check the DLQ and `/admin/dlq/{id}/retry`, and send a
  forged OIDC token, which must get `401`.

Found here and fixed in Phase E as F-033: `requirements.lock` pinned `langfuse==5.3.0`, which has no
`langfuse.decorators` module, so tracing had silently been off.

---

## 7. Status at handoff (Phase E complete)

Branch `remediation/phase-e`. Owner decisions: one `default` workspace for existing data (F-028),
audit-log retention 90 days via `AUDIT_RETENTION_DAYS` (`0` disables deletion), and moving to the
Langfuse v4 server with SDK 5.

| Finding | Commits | What changed |
|---|---|---|
| F-033 | `2faa6eb` `181f9e1` `0539a2c` | Tracing on Langfuse SDK 5; compose runs Langfuse 4.95 web + worker, ClickHouse and its own Postgres; lock clears the filelock and unstructured advisories |
| F-028 | `5511ba8` | Workspaces (migration 0002), PII-redacted audit logs, `admin_events` + `GET /admin/events`, daily retention job in `celery-beat` |
| F-020 | `4561b10` | One BGE-M3 per process, dead `get_pipeline()` removed, httpx with an async path for `/query` |
| F-029 | `5ad723d` `4fbe2d0` | OIDC group claim/group/email-domain allowlists, `POST /auth/oidc/session`, Next.js Authorization Code + PKCE login |
| F-031 | `0ea8c8a` | README, `docs/design_doc.md`, `docs/architecture_tech_stack.md` rewritten from the code; missing features only under Roadmap |

Verified locally (Windows, run pytest from PowerShell; Git Bash hangs on python-magic):
- `pytest tests`: all pass (new: `test_tenancy_audit.py`, `test_observability.py`, `test_inference.py`, `test_oidc.py`).
- `ruff check .`, `mypy`, `bandit -r src/ config.py`: clean, no suppressions.
- `pip-audit -r requirements.lock --no-deps --disable-pip`: no known vulnerabilities (torch `+cpu` cannot be audited).
- Frontend: `npm run lint`, `npm test` (PKCE helpers, RFC 7636 vector), `npx tsc --noEmit`, `npm run build`.
- Browser (`next dev` with SSO env): the SSO button redirects to the IdP with `code_challenge_method=S256`,
  state and callback URL; a forged callback with the wrong state is rejected before any token exchange.
- `docker compose config` validates; the API's Langfuse address resolves to `http://langfuse-web:3000`.

UNVERIFIED (need Docker / live services):
- Langfuse v4 stack: `docker compose up -d langfuse-web langfuse-worker`, open http://localhost:3002, create a
  project and keys, set `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`, restart `api`, ask a question and check
  the trace shows `search`, `generate_hyde`, `agenerate_answer` and generations with the model name.
- Migration 0002 on a real PostgreSQL database with data (verified on SQLite only):
  `docker compose up -d postgres api` and check `SELECT workspace_id, count(*) FROM users GROUP BY 1`.
- SSO end to end with Keycloak: create a public client `askthecompany-app` with PKCE (S256) and redirect URI
  `http://localhost:3000/login/callback`, add a `groups` mapper, set `AUTH_MODE=oidc` and rebuild `frontend`,
  then sign in and check `/auth/me`. The API still reads JWKS from Keycloak's
  `/protocol/openid-connect/certs` path; other IdPs need that path made configurable.
- Retention job in `celery-beat`: `docker compose exec celery-worker celery -A src.celery_app call purge_expired_audit_logs`.
- Async LLM path against real Ollama: `POST /query` as admin after `POST /ingest`.

Left for the owner:
- `sentient_foundation_pitch_deck.md` was rewritten to match the code and the measured results, with a
  "Not done yet" list. Update its numbers and that list when either changes.
- `src/check.txt` (owner note): check present retrieval, embedding and generation quality. The live
  `python tests/evaluation.py` run above is the starting point.

---

## 8. Live quality check (branch `quality/live-eval`)

`python -m tests.quality_report` runs the real models, Qdrant, PostgreSQL, Redis and Ollama.
`.github/workflows/quality.yml` runs it on every push to `quality/**` (75 to 155 minutes per model, CPU only).
The table below has 11 answerable questions, 6 that must be refused, 45 chunks: a small set, and scores move by about one question between runs.

| Measured | Before fixes (3B) | 3B, two runs | 8B, two runs | 3B after F-038, two runs | 8B after F-038, two runs |
|---|---|---|---|---|---|
| Correct answers | 5/10 | 9/11, 8/11 | 7/11, 7/11 | 5/11, 6/11 | **11/11, 11/11** |
| Wrong answers | 1 | 0, 1 | 0, 0 | 1, 0 | 0, 0 |
| Unanswerable questions refused | 6/6 | 6/6, 6/6 | 6/6, 6/6 | 6/6, 6/6 | 6/6, 6/6 |
| Right chunk ranked first | 10/10 | 11/11 | 11/11 | 11/11 | 11/11 |
| ACL leaks | 0 | 0 | 0 | 0 | 0 |

The stricter not-found rule in the prompt helps `llama3.1:8b` (the default) and hurts `llama3.2:3b`, which then
refuses good questions. It is kept for the default; do not deploy the 3B model. Two 8B runs on the same questions the
fix was made for is not proof: repeat it on a larger, separate set.

After the new chunking (F-040 to F-042), one run per model, with 4 added questions on documents that are easy to
split badly (79 chunks, the longest 488 tokens):

| Measured | 3B | 8B |
|---|---|---|
| Correct answers, original 11 | 6/11 | **11/11** |
| Correct answers, 4 new | 3/4 | **4/4** |
| Wrong answers | 0 | 0 |
| Unanswerable questions refused | 6/6 | 6/6 |
| Right chunk ranked first | 15/15 | 15/15 |
| ACL leaks | 0 | 0 |

The old chunking was not run on the 4 new questions, so this does not measure the gain. F-040 stays `PARTIAL` until a
larger, separate question set compares chunk sizes.

Why the cutoff changed: without the old cutoff, both models refused all five off-topic questions it
blocked and answered the doctor's note question correctly. That is why the cutoff is now -8.0; it rests on
few questions, so recheck it on a larger set.

- F-034 to F-038: see FINDINGS.csv. F-038 stays `PARTIAL` until a larger question set confirms it.
- `notebooks/kaggle_quality.ipynb` runs the same report on a free Kaggle GPU through
  `scripts/quality_without_docker.sh`, to test stronger models. UNVERIFIED on Kaggle itself.
- F-039 is open: a model can read the wrong table row and still cite the right file.
- HyDE made no difference to ranking in these runs (recall@1 is 1.0 with and without it). Kept until a larger set is tested.
- Migration 0002 is now verified on PostgreSQL with existing rows (upgrade, downgrade, upgrade).

### The large set

`tests/large_set.py` generates a made-up company: 368 documents and 247 questions, of which 66 answerable ones are held out (whole
families of questions, reported only as totals). `python -m tests.large_report --design app` scores chunking and search;
`--answers` also asks the LLM. `.github/workflows/large_set.yml` runs the chunking designs (`tests/chunk_designs.py`).

Rule for choosing a design, written before the first run: the app's design stays unless another one gets the needed text
into the prompt for at least 6 more open questions, net, and for at least as many held-out ones. Between designs that
close, the one with the shorter prompt wins, because prompts decide answer time and cost.

The first run (2a8d3e0) does not count for `large` and `whole`: the size settings arrived after the app had read its
configuration, so both ran with 400-token chunks. The script now stops when that happens. Valid results of that run, on
the set as it was then (122 open and 50 held-out answerable questions, needed text in the prompt):

| Design | Open | Held out | Median prompt |
|---|---|---|---|
| `app` | 110 | 43 | 695 tokens |
| `semantic` | 110 | 43 | 695 tokens |
| `document` (what `whole` really ran) | 118 | 47 | 1671 tokens |

The whole difference is one kind of question: policies that name their country only in the scope section. Those
policies were short enough to fit in one 400-token chunk, which favours `document`. So 36 policies of about 1,350 tokens
with 12 questions (`long_scope_only`) were added before the second run; the rule above did not change.

The second run (8fbdae8), with sizes that took effect, 130 open and 54 held-out answerable questions:

| Design | Open | Held out | Median prompt | Median search (4 CPU cores) |
|---|---|---|---|---|
| `app` | 110 | 43 | 710 tokens | 50 s |
| `semantic` | 110 | 43 | 710 tokens | 49 s |
| `large` (2048-token chunks) | 110 | 43 | 730 tokens | 46 s |
| `document` | 120 | 49 | 1688 tokens | 56 s |
| `whole` (2048 tokens across headings) | not finished: stopped at the 5 h 50 min limit | | | |

`app`, `large` and `semantic` read the needed text for exactly the same open questions. By the rule, `document` beats
`app`. It is not adopted yet, because `whole` has no result and it solves only 2 of the 8 open `long_scope_only`
questions. The third run repeats `app`, `document` and `whole` (in four parts) with the new privacy filter.

The third run (0cb1680), all with the first GLiNER labels, which lost 6 open and 10 held-out facts in every design:

| Design | Open | Held out | Median prompt | Median search (4 CPU cores) |
|---|---|---|---|---|
| `app` | 108 | 36 | 721 tokens | 33 s |
| `document` | 117 | 41 | 1715 tokens | 58 s |
| `whole` | 124 | 44 | 2733 to 3550 tokens | 132 to 259 s |

By the rule, `whole` wins: 16 open and 8 held-out questions more than `app`, 7 and 3 more than `document`. It read every
fact that the filter had left. Its cost is the prompt and the reranker, which scores 20 candidates of up to 2048 tokens.
The top 5 before reranking already held all of them, so fewer candidates may cut that time. Not adopted yet.

The fourth run uses the final name labels. For each question it also builds the prompt as if only the first 5, 8, 10 or
15 candidates had been reranked. Rule, written before that run: take the smallest number that reads at most one open
question and no held-out question fewer than 20 candidates do.

The fourth run (6f41bc0), final name labels, 130 open and 54 held-out answerable questions: `app` 114 and 46
(median prompt 713 tokens), `document` 124 and 52 (1,688), `whole` 130 and 54 (about 2,600 to 3,400).

The sixth run (5302833) adds 20 agreements whose headings have no `#` (F-053) and splits `whole` into six parts so it
finishes. 158 open and 66 held-out answerable questions, needed text in the prompt:

| Design | Open | Held out | Median prompt | Longest prompt | Median search (4 CPU cores) |
|---|---|---|---|---|---|
| `app` | 141 | 58 | 938 tokens | 5,329 | 48 s |
| `document` | 151 | 64 | 1,884 tokens | 5,861 | 57 s |
| `whole` | 158 | 66 | 3,003 to 4,691 tokens | 6,253 | 148 to 328 s |

By the rule, `whole` wins again: 17 open and 8 held-out questions more than `app`, 7 and 2 more than `document`. `app`
misses the 16 questions whose policies name their country only in the scope section and 1 numbered clause. The
longest prompt fits the 8,192-token context (`LLM_CONTEXT_TOKENS`). Search times of the `whole` parts are not
comparable with each other: six jobs ran at once on shared runners. Not adopted yet: the owner decides, and the answers
on the large set (`--answers`) have not been compared, so a prompt four times longer may cost more answer quality and
time than it gains.

Reranked candidates: with 15 instead of 20, `app` reads 3 open questions fewer (138 against 141), so by the rule above
20 stays.

Limits of the set: one person wrote the documents and the questions, the documents come from templates, and there are
no PDF or Word files in it. It compares designs; it does not predict the score on a customer's documents.

### The privacy filter

`python -m tests.privacy_report` counts names caught against business words hidden by mistake (`tests/privacy_set.py`:
54 names and 110 words in different kinds of text, half of them held out). Both halves together, on GitHub:

| Name model | Names hidden | Business words kept | Seconds for 1208 texts (CPU) |
|---|---|---|---|
| spaCy small (before) | 416/594 | 475/614 | 10 |
| spaCy large | 537/594 | 505/614 | 11 |
| dslim/bert-base-NER | 576/594 | 531/614 | 57 |
| Davlan/bert-base-multilingual-cased-ner-hrl | 578/594 | 563/614 | 61 |
| urchade/gliner_multi_pii-v1 | 580/594 | 590/614 | 268 |
| **gliner-community/gliner_medium-v2.5** | **590/594** | **588/614** | 275 |

The last one is now the default (`PII_NAME_MODEL`, Apache 2.0, 834 MB). What it still hides by mistake are mostly
projects that carry a person's first name (Jasmine, Robin): list those in `PII_NEVER_NAMES`. It is an English and
European test set in Latin script; names in Hindi, Arabic or Chinese script and lower-case names are not measured.
The filter as built into the app was then run with the real model (0cb1680): the same 590/594 and 588/614, in 171
seconds. All nine models were compared on this one set, so expect somewhat lower scores on a customer's documents.

That set was too easy on one point. On the large set the same filter hid people in general (full-time employees, safety
officer, Quality Inspector) and lost 16 facts (6 open, 10 held out), against 7 with spaCy. The privacy set now has job
titles, groups of people and names after a title, and `--large-set` counts what is hidden in documents that name nobody.
GLiNER finds what its labels describe, so the labels were compared (2e9a772):

| Labels | Names hidden | Words kept | Hidden in the large set | Facts lost |
|---|---|---|---|---|
| "person" | 695/702 | 656/758 | 4020 | 16 |
| "person" + job title | 696/702 | 715/758 | 2235 | 10 |
| "person" + job title + group of people | 697/702 | 730/758 | 2166 | 3 |
| "person name" | 695/702 | 665/758 | 1972 | 3 |
| "person name" + job title + group of people | 698/702 | 707/758 | 360 | 0 |
| **"first name or last name of a person" + both** | **696/702** | **713/758** | **47** | **0** |

The last one is in `src/ingestion/names.py`. With one more rule (a single letter is not a name), the app's own filter
scored the same on names and words, hid 12 words in the large set and lost no fact (ee63e57). It hides a few more places and projects that are also names (Salem, Jasmine)
than the "person" labels with both additions do.

Documents stored before this change were filtered by the old model: ingest them again.

Still UNVERIFIED: Keycloak sign-in, the Langfuse v4 stack, the `celery-beat` retention job and the full
Docker Compose stack (commands in section 7), and the Docker image build with the new lock:
`docker compose build api`.

## 9. Security gaps closed (F-047 to F-052)

Found by reading the code against what a company would expect from a private deployment; nothing was attacked.

| Finding | What changed |
|---|---|
| F-047 | Qdrant API key and Redis password, required by compose and the API; Grafana password; ports on `127.0.0.1` only |
| F-048 | `audit_logs.username` (migration 0003): SSO users' questions name the person; admin views show it |
| F-049 | Built-in accounts: groups and workspace from the database on every request; `SESSION_MINUTES` (8 h) |
| F-050 | Same file name, other groups: 409 unless confirmed by an admin or someone who can read the old file |
| F-051 | Caddy with HTTPS (`--profile https`); production refuses `COOKIE_SECURE=false` and placeholders |
| F-052 | `.dockerignore`: `.env` and certificates never go into an image |

Existing installations need three new values in `.env` (see README, "Upgrading"). Migration 0003 only adds a
nullable column.

Verified locally: `pytest tests` (221 passed, 1 skipped, including `tests/test_security.py`); ruff, mypy, bandit;
frontend lint, tests, type check and build; `docker compose config` with `.env.example` filled in, and failing with
a clear message when any of the three new values is missing. Migration 0003 up, down and up on SQLite.

UNVERIFIED (need Docker):
- The stack with passwords: `docker compose up -d`, then `docker compose ps` shows `redis` and `qdrant` healthy, and
  `curl -s localhost:6333/collections` answers 401 without the `api-key` header. The API's `/health/ready` is ready.
- HTTPS: `docker compose --profile https up -d --build` with `APP_DOMAIN=localhost`, then
  `curl -k https://localhost/api/health/live` and a login at `https://localhost`; `https://localhost/api/metrics`
  answers 404.
- Migration 0003 on PostgreSQL with data (the quality workflow's migration job runs `alembic upgrade head`).
- SSO: removing a group at the identity provider takes effect when its access token expires.
