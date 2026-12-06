# Enterprise Architecture & Production-Readiness Audit: AskTheCompany

> **Repository:** `https://github.com/ManoharKonala/AskTheCompnay.git`  
> **Audited Commit (`HEAD`):** `e15fa3d50fc6a34f713a11bee1ed5428a51b408d` (`main`)  
> **Audit Date:** 2026-12-05  
> **Workspace Note:** At audit start, `C:\Users\konal\RAG-Futurense` had all 51 tracked files deleted from the working directory (only `.git` present on disk). Per user direction ("clone the repo itself"), commit `e15fa3d` was cloned into an isolated scratch directory and audited completely without modifying any source code.

---

## Executive Scorecard

| # | Evaluation Area | Score (/10) | Weight | Weighted Pts | Single Biggest Risk |
| :---: | :--- | :---: | :---: | :---: | :--- |
| 1 | Architecture & Design | 4 | 10% | 4.0 | Import-time external service coupling and silent fail-open fallbacks |
| 2 | Code Quality | 4 | 4% | 1.6 | Silent exception swallowing across security/data paths + ignored lint errors |
| 3 | Correctness & Logic | 3 | 15% | 4.5 | Semantic cache ACL logic leaks restricted HR/Management answers to unauthorized users |
| 4 | Testing | 3 | 8% | 2.4 | Mocked unit tests hide broken local API test isolation (6/14 error) and 0% coverage of critical paths |
| 5 | Security | 2 | 15% | 3.0 | Unverified OIDC JWT fallback allows trivial admin token forgery + open ingestion endpoints |
| 6 | Scalability & Performance | 4 | 8% | 3.2 | Duplicate multi-GB PyTorch model loads + synchronous CPU blocking + in-memory rate limits |
| 7 | Reliability & Resilience | 3 | 10% | 3.0 | Parser exceptions are swallowed in `ingest_file`, silently defeating the Celery DLQ |
| 8 | Observability | 4 | 2% | 0.8 | Misconfigured Prometheus target (`host.docker.internal`) + unconfigured Langfuse + uncorrelated logs |
| 9 | DevOps & Deployment | 3 | 8% | 2.4 | Unreproducible Python deps (`pip` hangs 29+m), missing Next.js Compose build, no DB migrations |
| 10 | Dependencies & Maintainability | 3 | 2% | 0.6 | `FlagEmbedding==1.2.0` pins `transformers==4.33.0` (`tokenizers==0.13.3`) + critical Next.js CVEs |
| 11 | Documentation & DX | 4 | 2% | 0.8 | 14+ doc-vs-code mismatches misrepresent unimplemented security and resilience controls |
| 12 | Data & ML/AI Concerns | 3 | 6% | 1.8 | Broken RAGAS eval (`AttributeError`), silent PII failure into embeddings, bypassed confidence gate |
| 13 | Compliance & Enterprise Readiness | 2 | 10% | 2.0 | Broken zero-trust ACLs, plaintext PII in audit logs, no tenancy or document ACL management |
| | **TOTAL** | | **100%** | **30.1 / 100** | |

### Overall Verdict: **NOT production-ready**

AskTheCompany is an early-stage prototype with strong architectural intent on paper, but its core enterprise guarantees—zero-trust ACL isolation, PII redaction, OIDC SSO, document versioning, and Dead Letter Queue reliability—are broken or unimplemented in the actual code. Specifically, an attacker can forge admin tokens if OIDC JWKS fails (`src/auth/oidc.py:66-70`), any self-registered user can ingest arbitrary files (`src/main.py:314-361`), semantic cache lookups leak restricted answers across groups (`src/retrieval/search.py:107-113`), Presidio PII redaction silently disables itself when `en_core_web_lg` is missing (`src/ingestion/parsers.py:17-28`), and `next@14.2.4` carries critical CVEs (`npm audit`). Putting this in front of corporate financial, HR, or regulated data today would be an immediate security and compliance incident.

---

## Top 5 Go-Live Blockers

1. **OIDC Signature Verification Bypass (`src/auth/oidc.py:66-70`):** If `PyJWKClient` fails or is unconfigured, `verify_oidc_token` falls back to `jose_jwt.get_unverified_claims(token)` / `jwt.decode(..., verify_signature=False)`. Any forged unsigned JWT with `"groups": ["admin"]` passes authentication.
2. **Semantic Cache Cross-Group ACL Leakage (`src/retrieval/search.py:107-113`, `src/main.py:451-455`):** `/query` caches the union of chunk groups (`"HR,Public"`), and `semantic_cache_lookup` grants a hit if `"Public" in required_groups` OR `any(g in user_groups)` OR `not required_groups`. Answers synthesized from mixed `HR` + `Public` (or `HR` + `Engineering`) chunks leak restricted data to unauthorized users.
3. **Silent Presidio PII Redaction Failure (`src/ingestion/parsers.py:17-39`):** `AnalyzerEngine()` defaults to `en_core_web_lg` (not installed by `Dockerfile` or `ci.yml`, which run `spacy download en_core_web_sm || true`), fails at import time, sets `analyzer = None`, and silently returns unredacted SSNs, emails, and names into PostgreSQL and Qdrant.
4. **Unrestricted Ingestion Endpoints & Filename-Heuristic ACLs (`src/main.py:314-361`, `src/ingestion/parsers.py:140-180`):** `POST /ingest` and `POST /ingest/file` perform no role check (allowing any self-registered `Public` user to inject documents), while PDFs/Slack default to `["Public"]` and Excel/CSV ACLs depend solely on whether the filename contains `salary`, `payroll`, or `financial`.
5. **Broken Dependency/Build/Test Setup & Critical Next.js CVEs (`requirements.txt`, `frontend/package.json:13`, `src/db/connection.py:14-18`, `src/ingestion/pipeline.py:110-114`):** `pip install -r requirements.txt` hangs backtracking (>29m), `uv` fails on Python 3.13 without Rust (`tokenizers==0.13.3`), `next@14.2.4` has critical CVEs, all 6 API tests error locally without Postgres, and `ingest_file` swallows parser exceptions so Celery never triggers retries or the DLQ.

---

## Phase 1: Discovery

### 1.1 Repository Structure & Tech Stack Summary
The repository contains **51 tracked files** across a Python backend (`src/`), a Next.js 14 TypeScript frontend (`frontend/`), a legacy Streamlit UI (`src/app.py`), unit/integration tests (`tests/`), seed data (`data/seed/`), container/CI configs (`Dockerfile`, `docker-compose.yml`, `.github/workflows/ci.yml`, `prometheus.yml`), and extensive design docs (`README.md`, `docs/`, `sentient_foundation_pitch_deck.md`). See [COVERAGE.md](COVERAGE.md) for the complete 51-file inventory and [ARCHITECTURE.md](ARCHITECTURE.md) for module details.

- **Entry Points:**
  - FastAPI API: `src/main.py` (`uvicorn src.main:app --host 0.0.0.0 --port 8000`)
  - Celery Worker: `src/celery_app.py` (`celery -A src.celery_app worker`)
  - CLI Seed Ingestion: `src/ingestion/pipeline.py` (`__main__`)
  - Legacy Streamlit UI: `src/app.py` (`streamlit run src/app.py`)
  - Next.js Web App: `frontend/src/app/page.tsx`, `login/page.tsx`, `admin/page.tsx`
  - RAGAS Eval Script: `tests/evaluation.py` (`__main__`)
- **DB Schema & IaC:**
  - Schema defined via SQLAlchemy ORM (`src/db/models.py`) and created via `Base.metadata.create_all()` (`src/db/connection.py:30`). **Zero database migrations (no Alembic).**
  - **Zero IaC / Kubernetes / Helm manifests** despite "Kubernetes-Native" claims.

### 1.2 Intended Purpose vs. Docs-Code Discrepancies
AskTheCompany is intended for regulated enterprises (finance, healthcare, defense) to search internal heterogeneous data using on-premise open-source models with strict ACL isolation and PII redaction (`README.md:2`, `docs/design_doc.md:14-17`). However, **14 significant discrepancies** exist between documentation and code:

| Claim in Docs (`README.md`, `docs/`, Pitch Deck) | Actual Implementation in Code | Evidence |
| :--- | :--- | :--- |
| "Kubernetes-Native", Helm charts, `/docs/adr/` ADRs | Zero K8s/Helm manifests and no `/docs/adr/` directory | `README.md:2`, `docs/architecture_tech_stack.md:548-592` |
| Next.js production UI at `:3000`, Langfuse at `:3000` | `docker-compose.yml` runs Streamlit (`:8501`) and Langfuse (`:3002`); omits Next.js | `docker-compose.yml:101-102, 174-185` |
| Streamlit container uses `API_URL=http://api:8000` | `src/app.py` hardcodes `API_URL = "http://localhost:8000"` | `docker-compose.yml:182` vs `src/app.py:19` |
| Qdrant tombstones (`is_active: false`) + query filter `is_active: true` | `is_active` only updated in PostgreSQL; never stored or filtered in Qdrant | `docs/design_doc.md:197-198` vs `src/ingestion/pipeline.py:177, 214-221`, `src/retrieval/search.py:185-192` |
| Semantic cache: similarity >= 0.95, 24h TTL, source-ID eviction | Cosine distance `< 0.15` (~0.85 sim), 1h TTL (`3600s`), zero cache eviction logic | `docs/architecture_tech_stack.md:262-264` vs `src/retrieval/search.py:107, 147`, `src/ingestion/pipeline.py` |
| Confidence gate `max_rerank_score < 0.25` | Threshold `< -3.0`; bypassed (`1.0 - idx*0.1`) if reranker fails to load | `docs/design_doc.md:136` vs `src/retrieval/llm.py:111`, `src/retrieval/search.py:253` |
| Citations `[Source N]` + flag for human review if >50% invalid | `[Source: filename]` regex strip; no human-review flagging or claim verification | `docs/design_doc.md:140-142` vs `src/retrieval/llm.py:132, 149-171` |
| LLM 3-failure circuit breaker (Llama-8B -> 70B -> GPT-4o-mini) | Single `if/else` (`vllm` or `ollama`), no circuit breaker or fallback chain | `docs/design_doc.md:155-163` vs `src/retrieval/llm.py:90-94` |
| Chunking via LlamaIndex `RecursiveCharacterTextSplitter` (512/64) & LlamaParse full-table Markdown | LlamaIndex & LlamaParse unused in `src/`; uses regex MD split, 600s Slack gap, Unstructured `chunk_by_title` | `docs/design_doc.md:118-120` vs `src/ingestion/parsers.py:49-181` |
| Presidio redacts 30+ PII entities | Scans only 5 entities and silently disables on `en_core_web_lg` load failure | `docs/design_doc.md:81` vs `src/ingestion/parsers.py:18-39` |
| PostgreSQL tables: `roles`, `user_roles`, `document_versions`, `ingestion_logs` | Actual tables: `users`, `documents`, `document_chunks`, `audit_logs`, `failed_ingestions` | `docs/architecture_tech_stack.md:321-328` vs `src/db/models.py:7-63` |
| "Air-gapped... zero bytes cross the public internet" | `ollama` forces DNS `8.8.8.8/8.8.4.4`; Presidio/HF/Langfuse/Google Fonts call external hosts | `sentient_foundation_pitch_deck.md:40` vs `docker-compose.yml:52-54`, `src/app.py:24` |
| OIDC SSO login via Keycloak/Okta | Frontend SSO button triggers `alert("OIDC SSO redirect placeholder...")` | `README.md:74` vs `frontend/src/app/login/page.tsx:206-208` |
| CI runs `lint-and-typecheck` | Runs only `ruff` ignoring `E501,E402,F401,F841,B008`; no mypy, no tsc, no frontend checks | `.github/workflows/ci.yml:10-30` |

### 1.3 Installation, Tests, Linters & Type Check Results

| Check | Command | Result & Exact Error / Output |
| :--- | :--- | :--- |
| **Python 3.13 `pip install`** | `pip install -r requirements.txt` | **BROKEN / HUNG:** Entered catastrophic backtracking on `streamlit`, `sentence-transformers`, `accelerate`, `datasets`, `redisvl` for **29+ minutes** before manual termination. |
| **Python 3.13 `uv pip install`** | `uv pip install -r requirements.txt` | **FAILED:** `Failed to build tokenizers==0.13.3` (`error: can't find Rust compiler`), pulled by `FlagEmbedding==1.2.0` -> `transformers==4.33.0`. |
| **Python 3.11.9 `uv pip install`** | `uv pip install --python venv311 -r requirements.txt` | **PASSED:** Resolved 288 packages in 2.88s; installed in ~25m. |
| **Pytest Suite (Py 3.11.9)** | `python -m pytest tests/ -v --cov=src --cov-report=term-missing` | **PARTIAL FAILURE (8 passed, 6 errors in 57.01s, 40% coverage):** All 6 tests in `tests/test_api.py` errored in `TestClient(app)` lifespan setup with `sqlalchemy.exc.InterfaceError: (pg8000.exceptions.InterfaceError) Can't create a connection to host localhost and port 5432`. Presidio also logged `WARNING:presidio-analyzer:Model en_core_web_lg is not installed. Downloading...` and failed to initialize (`parsers.py` line 19 missed). |
| **Import Timing Check (Py 3.11.9)** | `python -u -c "import src.main"` | **CRASHED (exit 1, 2m08s):** `config` took `9.3s`, `src.db.connection` took `24.3s`, then `AnalyzerEngine()` triggered `uv pip` download of `en_core_web_lg` (`error: No virtual environment found...`). |
| **Ruff (CI Mode)** | `ruff check src/ tests/ --select E,F --ignore E501,E402,F401,F841,B008` | **PASSED:** `All checks passed!` |
| **Ruff (Strict Mode)** | `ruff check src/ tests/ config.py` | **FAILED (28 errors):** `F401` unused imports (15), `E402` module-level imports not at top (13) across `src/app.py`, `src/auth/jwt.py`, `src/auth/oidc.py`, `src/celery_app.py`, `src/ingestion/parsers.py`, `src/ingestion/pipeline.py`, `src/retrieval/search.py`, `tests/conftest.py`, `tests/evaluation.py`, `tests/test_api.py`. |
| **Python Type Check** | `mypy` | **UNVERIFIED (missing):** `mypy` is not installed (`command not found`) and absent from `requirements.txt` and `ci.yml`. |
| **Frontend Install & Build** | `npm install`, `npx tsc --noEmit`, `npm run build` | **PASSED WITH VULN WARNING:** Installed 105 packages (`next@14.2.4` security warning); `tsc --noEmit` (0 errors) and `next build` succeeded. |
| **Frontend Lint** | `npm run lint` | **BROKEN (exit 1):** Prompts interactively (`? How would you like to configure ESLint?`) because `eslint` and `.eslintrc` are missing from `frontend/`. |
| **Docker Compose Runtime** | `docker ps` | **UNVERIFIED:** Docker daemon not running / inaccessible in Windows host configuration (`open //./pipe/docker_engine: The system cannot find the file specified`). |

### 1.4 Security & Dependency Scanner Results
- **`bandit -r src/ config.py` (v1.7.8):** Scanned 1,795 LOC -> **7 issues** (6 Medium `B113` `requests` calls without `timeout` at `src/app.py:122, 151, 202, 276, 294, 327`; 1 Low `B110` `try/except/pass` at `src/app.py:123`).
- **`npm audit` (`frontend/`):** **2 vulnerabilities (1 Critical, 1 High)** — `next <=16.3.0-preview.10` (critical, includes Windows unauthenticated RCE `GHSA-p293-qw3h-jr36`, middleware auth bypass `GHSA-f82v-jwr5-mffw`, SSRF, cache poisoning, DoS) and `postcss <=8.5.22` (high, CSS XSS & sourceMappingURL path traversal).
- **`pip-audit`, `semgrep`, `gitleaks`, `trivy`:** **Not installed** on host (`command not found`). Manual code & regex review identified:
  - Hardcoded demo passwords in `frontend/src/app/login/page.tsx:19-45` (`guest123`, `hr123`, `manager123`, `admin123`).
  - Hardcoded fallback secrets in `config.py:15, 24-25, 38` and `docker-compose.yml:17, 37-38, 64-65, 106-107` (`super_secret_key_change_me_in_production`, `minioadmin`, `admin`, `mysecret`, `mysalt`).
  - Critical auth/ACL/PII bugs documented in Phase 3 below.

---

## Phase 2: Architecture Summary

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full onboarding guide, C4 container Mermaid diagram, component breakdown, and end-to-end request traces for `POST /query` and `POST /ingest/file`.

---

## Phase 3: Detailed Evaluation

### 1. Architecture and Design — **4 / 10**
- **Good:** Clear macro-separation between real-time query serving (`FastAPI`) and heavy ingestion (`Celery` + `Redis` + `MinIO`) (`src/main.py:357-401`, `src/celery_app.py`).
- **Good:** Unified dense + sparse embedding design via `BAAI/bge-m3` in a single Qdrant collection avoids maintaining a separate out-of-sync BM25 index (`src/db/connection.py:53-66`).
- **Bad:** `src/main.py` (592 lines) is a monolithic god-file mixing app lifespan, MinIO client init, Prometheus setup, SlowAPI fallback classes, Pydantic schemas, auth routes, ingestion routes, query orchestration, and admin endpoints.
- **Bad:** Heavy import-time side effects across modules: `config.py:5-7` monkey-patches `huggingface_hub`; `src/db/connection.py:15, 37` initializes DB/Qdrant clients at import; `src/main.py:130-137` connects to MinIO and creates buckets at import; `src/ingestion/parsers.py:18-19` downloads/loads Presidio NLP models at import; `src/ingestion/pipeline.py:22-31` connects to Redis LSH at import.
- **Bad:** Dual UI divergence: both `src/app.py` (Streamlit) and `frontend/` (Next.js) exist with different behaviors (Streamlit auto-registers demo users without `"admin"` group; Next.js hardcodes passwords and omits registration).
- **Single Biggest Risk:** Import-time coupling to external services and silent fail-open fallbacks make runtime behavior unpredictable and untestable without live infrastructure.

### 2. Code Quality — **4 / 10**
- **Good:** Clean, readable modular directory layout (`src/auth/`, `src/db/`, `src/ingestion/`, `src/retrieval/`) with descriptive Pydantic schemas for `/query` and `/admin/dlq` (`src/main.py:162-186`).
- **Good:** Proper use of `starlette.concurrency.run_in_threadpool` around blocking search/LLM/MinIO calls in async FastAPI handlers (`src/main.py:343, 389, 421, 445, 448`).
- **Bad:** CI hides 28 strict `ruff` errors (`15 F401`, `13 E402`) by ignoring `E501,E402,F401,F841,B008` (`.github/workflows/ci.yml:30`). Zero static type checking (`mypy`/`pyright`) in Python, and `npm run lint` in `frontend/` is unconfigured.
- **Bad:** Broad `except Exception:` blocks silently swallow errors and return degraded/unsafe defaults in `src/ingestion/parsers.py:20-23, 37-39, 135-137, 165-167`, `src/auth/oidc.py:107-109`, `src/retrieval/search.py:226-228`, and `src/app.py:123-124`.
- **Bad:** Dead and broken code present: `src/db/connection.py:14-18` (dead SQLite fallback), `tests/evaluation.py:66` (calls non-existent `hybrid_search`), `src/app.py:19` (hardcoded `API_URL` ignoring Compose env), `src/main.py:147-149` (`get_pipeline` unused by routes).
- **Single Biggest Risk:** Silent exception swallowing across security-critical and data-critical paths masks production failures as successful operations.

### 3. Correctness and Logic — **3 / 10**
- **Good:** `hash_token` (`src/ingestion/pipeline.py:51-54`) uses deterministic SHA-256 instead of Python's process-randomized `hash()` for Qdrant sparse indices.
- **Bad:** **Semantic cache ACL bypass (`src/main.py:451-455`, `src/retrieval/search.py:107-113`):** `semantic_cache_set` stores the *union* of retrieved chunks' `allowed_groups` (`"HR,Public"`), and lookup grants a hit if `"Public" in required_groups` OR `any(g in user_groups)` OR `not required_groups`. Any answer combining an `HR` chunk and a `Public` chunk (or `HR` + `Engineering` chunks) leaks restricted data to unauthorized users. Furthermore, `num_results=1` means a single cached entry for `"Management"` shadows cache hits for `"Public"` users asking the same query.
- **Bad:** **Stale document versions never retired (`src/ingestion/pipeline.py:172-189`, `src/retrieval/search.py:185-192`):** `is_active = 0` is only set in PostgreSQL, never updated in Qdrant payloads and never filtered in Qdrant queries. Worse, `MinHashLSH` (`pipeline.py:132-143`) permanently blocks re-ingesting updated files whose chunks exceed 0.9 similarity.
- **Bad:** **Sparse vector index collision bug (`src/ingestion/pipeline.py:56-70`):** Hashing tokens mod `2147483647` does not aggregate or deduplicate colliding indices before creating `rest.SparseVector`, risking Qdrant validation failures on hash collision.
- **Bad:** **LLM error strings treated as valid answers (`src/retrieval/llm.py:61-88`, `src/main.py:448-456`):** Network timeouts return `"Error: Unable to reach..."` as a normal string, returned as HTTP 200 and cached in RedisVL for 1 hour.
- **Bad:** **Thread-unsafe SQLAlchemy session (`src/main.py:412, 435, 481`):** Request-scoped sync `Session` is passed into `run_in_threadpool` from an `async def` handler.
- **Single Biggest Risk:** The semantic cache ACL logic leaks restricted multi-chunk answers to unauthorized users, invalidating DB-level Qdrant filtering.

### 4. Testing — **3 / 10**
- **Good:** 8 fast unit tests (`tests/test_llm.py`, `tests/test_rag.py`, `tests/test_search.py`) validate JWT roundtrip, Confluence/Slack parsing, confidence gate, citation stripping, and Qdrant filter construction.
- **Bad:** **Broken local test suite (`tests/test_api.py`, `tests/conftest.py`):** All 6 API tests ERROR on `TestClient(app)` startup without a live PostgreSQL instance on `localhost:5432` because `lifespan` calls `init_dbs()` against the un-mocked module `engine`. Total measured line coverage is **40%** (`src/app.py` 0%, `src/ingestion/pipeline.py` 16%, `src/auth/oidc.py` 21%, `src/celery_app.py` 33%, `src/main.py` 36%).
- **Bad:** **Tests codify bugs:** `tests/test_search.py:60-72` explicitly asserts that a cache entry with `allowed_groups="HR,Public"` should hit for an `"Engineering"`-only user—testing the exact cache-leak bug as expected behavior.
- **Bad:** **Critical paths completely untested:** Zero tests for `PDFParser`, `ExcelCSVParser`, Presidio PII redaction, `MinHashLSH`, real Qdrant upsert/search, `ingest_file_task` DLQ retries, `verify_oidc_token`, `call_ollama`/`call_vllm`, or any Next.js frontend code.
- **Bad:** `tests/evaluation.py` is broken (`AttributeError` on `search_service.hybrid_search` at line 66).
- **Single Biggest Risk:** Over-mocked unit tests and CI-only Postgres service containers create false confidence while core security, ingestion, and DLQ paths have near-zero test coverage.

### 5. Security — **2 / 10**
- **Good:** Passwords hashed with `bcrypt` (`src/auth/jwt.py:12-21`); `/query` limits input length (`max_length=2000`, `src/main.py:170`); `slowapi` rate-limits `/auth/*` and `/query`; Qdrant queries enforce DB-level payload filters (`src/retrieval/search.py:185-192`).
- **Bad:** **Critical Auth Bypass (`src/auth/oidc.py:66-70`):** OIDC verification silently falls back to `get_unverified_claims` / `verify_signature: False` when JWKS fails or isn't initialized, allowing arbitrary forged JWTs with `"groups": ["admin"]`.
- **Bad:** **Broken Access Control on Ingestion (`src/main.py:314-361`):** Any authenticated user (including anyone self-registering via `POST /auth/register` as `["Public"]`) can invoke `/ingest` and `/ingest/file` without role checks, upload unbounded files, and pass unsanitized filenames (`file.filename`) into MinIO object names.
- **Bad:** **Silent PII Exposure (`src/ingestion/parsers.py:17-39`):** Presidio `AnalyzerEngine()` fails when `en_core_web_lg` is missing and silently sets `analyzer = None`, ingesting raw PII unredacted.
- **Bad:** **Hardcoded Secrets, Client Credentials & Critical CVEs:** `config.py:38` uses weak default `JWT_SECRET`; `docker-compose.yml` uses `minioadmin`, `admin/admin`, `mysecret`, `mysalt`; `frontend/src/app/login/page.tsx:19-45` ships hardcoded demo passwords in client JS; `frontend/src/lib/api.ts:40` stores JWTs in XSS-accessible `localStorage`; `npm audit` reports **critical CVEs in `next@14.2.4`** (including Windows RCE and middleware auth bypass).
- **Bad:** **HTML Injection / XSS in Streamlit (`src/app.py:221, 244-253`):** Unescaped document content and LLM output rendered via `unsafe_allow_html=True`.
- **Single Biggest Risk:** Unverified OIDC JWT fallback combined with unprivileged ingestion access and semantic cache ACL leakage compromises every security boundary in the application.

### 6. Scalability and Performance — **4 / 10**
- **Good:** Async FastAPI offloads blocking I/O to `run_in_threadpool` (`src/main.py`) and heavy parsing/embedding to Celery workers (`src/celery_app.py:37-81`); Celery loads `IngestionPipeline` once per worker via `@worker_init.connect`.
- **Bad:** **Severe memory waste in API container (`src/main.py:147-157`, `src/retrieval/search.py:24, 33`):** `get_search_service()` instantiates `IngestionPipeline()` (loading `BAAI/bge-m3`) AND `FlagReranker('BAAI/bge-reranker-v2-m3')` directly inside the API server (~3.5+ GB RAM per Uvicorn worker), and `get_pipeline()` would allocate a second `BGE-M3` instance if called.
- **Bad:** **Doubled synchronous LLM latency (`src/retrieval/search.py:158`, `src/retrieval/llm.py:55, 81`):** Every cache miss executes two synchronous blocking `requests.post` calls sequentially (HyDE generation + final answer), tying up threadpool threads for up to 120s.
- **Bad:** **Embedding `batch_size=1` (`src/ingestion/pipeline.py:164`):** Forces one-by-one forward passes during document ingestion.
- **Bad:** **Non-horizontal rate limiter & unindexed admin queries:** `slowapi` uses in-memory storage (`src/main.py:69`) so multi-replica API scaling breaks rate limits; `/admin/logs` and `/admin/dlq` run `COUNT(*)` on every page request without DB indexes on `timestamp` or `status`.
- **Single Biggest Risk:** Embedding multi-GB CPU PyTorch models inside the API process alongside synchronous double-LLM calls prevents horizontal scaling and causes severe latency spikes under load.

### 7. Reliability and Resilience — **3 / 10**
- **Good:** Celery `ingest_file_task` configures `autoretry_for=(Exception,)`, `max_retries=3`, exponential backoff with jitter, and persists permanent failures to `failed_ingestions` (`src/celery_app.py:37-79`) with a retry API (`src/main.py:566-592`).
- **Bad:** **Swallowed parser errors bypass DLQ (`src/ingestion/pipeline.py:108-115`):** `ingest_file` catches `Exception` from `parser.parse()`, logs it, and `return`s cleanly—so Celery marks crashed/corrupted files as `SUCCESS` and never writes to the DLQ.
- **Bad:** **Non-atomic Postgres/Qdrant writes (`src/ingestion/pipeline.py:171-233`):** Commits `Document` (and deactivates old versions) in Postgres *before* Qdrant upsert; if Qdrant fails, Postgres is left inconsistent and Celery retries create duplicate document versions.
- **Bad:** **Naive Redis LSH URL parsing (`src/ingestion/pipeline.py:29`):** Splits `Config.REDIS_URL` naively and hardcodes `'port': 6379`, breaking on Redis URLs with passwords, custom ports, or `rediss://` TLS.
- **Bad:** **Deceptive `/health` endpoint (`src/main.py:275-309`):** Always returns HTTP 200 even if Postgres, Qdrant, and Redis are all `False`, and never probes MinIO, Celery, or Ollama/vLLM.
- **Single Biggest Risk:** Silent exception handling in `ingest_file` and `LLMService` masks infrastructure and parsing outages as successful operations, defeating the DLQ and caching outage errors.

### 8. Observability — **4 / 10**
- **Good:** Correlation ID (`X-Request-ID`) and latency (`X-Process-Time-Ms`) HTTP middleware (`src/main.py:105-115`); Prometheus `/metrics` exposed via `prometheus-fastapi-instrumentator` (`src/main.py:118-122`); `AuditLog` captures query, response, and chunk scores.
- **Bad:** **Broken Prometheus scrape config (`prometheus.yml:6`):** Targets `host.docker.internal:8000` instead of `api:8000` inside the Compose network.
- **Bad:** **Unconfigured Langfuse & partial tracing (`src/retrieval/llm.py:29-32, 34-101`):** `.env.example` and `docker-compose.yml` omit `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST` on `api`; retrieval, Qdrant latency, reranker scores, and token counts are never logged to Langfuse spans.
- **Bad:** **No structured logging or worker metrics:** `structlog` is in `requirements.txt:52` but unused; `X-Request-ID` is never bound to Python log records; Celery workers export zero Prometheus metrics; Grafana has zero provisioned dashboards or alerts.
- **Single Biggest Risk:** Broken Prometheus scrape targets and unconfigured Langfuse leave operators without working metrics or end-to-end LLM/retrieval traces in production.

### 9. DevOps and Deployment — **3 / 10**
- **Good:** Complete multi-service `docker-compose.yml` template for local evaluation, plus automated GitHub Actions CI running `ruff`, Postgres/Redis service tests, and Docker build verification (`.github/workflows/ci.yml`).
- **Bad:** **Unreproducible Python & Docker builds:** `pip install -r requirements.txt` hangs backtracking (>29m on Python 3.13); no lockfiles (`uv.lock` or `package-lock.json`); `docker-compose.yml` uses `:latest` tags across 5 core services; `Dockerfile:23` silently ignores spaCy model download errors (`|| true`) and runs containers as `root`.
- **Bad:** **Broken/Incomplete Compose Stack:** `frontend/` (Next.js) is omitted from `docker-compose.yml`; `streamlit` container fails because `src/app.py:19` ignores `API_URL`; `langfuse` fails if `POSTGRES_PASSWORD` is unset in `.env` (`docker-compose.yml:104`); no container healthchecks or resource limits.
- **Bad:** **Zero Database Migrations:** Relies on `Base.metadata.create_all()` (`src/db/connection.py:30`) at app startup—unsafe for schema evolution and multi-replica startups.
- **Bad:** **CI Blind Spots:** `.github/workflows/ci.yml` never builds/lints/audits `frontend/`, runs no typechecker or security scanner, and suppresses lint rules.
- **Single Biggest Risk:** Unpinned dependency trees without lockfiles, missing DB migrations, and an incomplete Compose/CI pipeline make deployments fragile and non-reproducible.

### 10. Dependencies and Maintainability — **3 / 10**
- **Good:** Built on mainstream, well-documented ecosystems (FastAPI, SQLAlchemy, Qdrant, Celery, Next.js).
- **Bad:** **Legacy lock-in from `FlagEmbedding==1.2.0` (`requirements.txt:8`):** Pins `transformers==4.33.0`, forcing `tokenizers==0.13.3` (requires Rust to compile on Python 3.13, blocks upgrades to modern security-patched Transformers/HuggingFace releases).
- **Bad:** **Severe Dependency Bloat & Dead Libraries:** Resolves to **288 packages** (~1.5+ GB), including 3 separate OpenCV distributions (`opencv-python`, `opencv-contrib-python`, `opencv-python-headless`), unused `llama-index`, unused `structlog`, and redundant JWT libraries (`python-jose` *and* `PyJWT`).
- **Bad:** **Critical Frontend Vulnerabilities & No Lockfiles:** `next@14.2.4` has critical CVEs (`npm audit`); neither Python nor Node dependencies are locked.
- **Bad:** **License Compliance Risk:** `MinIO` is `AGPLv3` (`docs/design_doc.md:77`), conflicting with permissive MIT assumptions if hosted/distributed as a managed SaaS without enterprise licensing.
- **Single Biggest Risk:** `FlagEmbedding==1.2.0` pinning `transformers==4.33.0` traps the Python stack on obsolete ML dependencies while unpatched `next@14.2.4` exposes critical CVEs.

### 11. Documentation and Developer Experience — **4 / 10**
- **Good:** Clear high-level `README.md` and thorough design docs (`docs/design_doc.md`, `docs/architecture_tech_stack.md`) with clean Mermaid diagrams and `.env.example` template.
- **Bad:** **14+ Doc-vs-Code Mismatches:** Docs promise Kubernetes/Helm, ADRs, Qdrant tombstones, cache invalidation, 30+ PII entities, circuit breakers, LlamaParse, and OIDC SSO—none of which work as documented.
- **Bad:** **Broken Local Onboarding:** Fresh setup fails out of the box (`pip install` hangs, `pytest` errors on all API tests without manual Postgres setup, `npm run lint` stalls interactively, Next.js login fails on fresh DB because only Streamlit creates demo users).
- **Bad:** **Template Artifacts Left Behind:** `.gitignore:7-9` references external template docs (`01_Workflow_Guide.md`, etc.), and `sentient_foundation_pitch_deck.md` makes exaggerated "battle-hardened / heavily tested" claims unsupported by the repo.
- **Single Biggest Risk:** Onboarding engineers will rely on documented security/resilience controls (Qdrant tombstones, cache eviction, circuit breaker, OIDC) that do not actually exist in code.

### 12. Data and ML/AI Concerns — **3 / 10**
- **Good:** Strong retrieval architecture pairing `BAAI/bge-m3` (unified dense+sparse) with `BAAI/bge-reranker-v2-m3` cross-encoder reranking and deterministic `temperature=0.0` synthesis (`src/retrieval/llm.py:47, 73`).
- **Bad:** **Broken Evaluation Harness (`tests/evaluation.py`):** Calls non-existent `search_service.hybrid_search()` (`line 66`), mocks generated answers with ground truths (`line 71`), and compares against wrong ground-truth salary bands (`L3/L4` vs `L1/L2/M1/D1` in `data/seed/excel/employee_salary_bands.csv`).
- **Bad:** **Bypassable Confidence Gate & Weak Guardrails (`src/retrieval/llm.py:111, 149-171`, `src/retrieval/search.py:253`):** `-3.0` raw logit threshold is uncalibrated and defeated if reranker fails (`1.0 - idx*0.1`); citation validator only checks tag existence rather than claim faithfulness; raw document chunks are injected into the prompt without prompt-injection isolation.
- **Bad:** **Unconditional HyDE Overhead (`src/retrieval/search.py:158`):** Always generates a hypothetical answer on cache miss—adding latency and hallucinated terms even on exact keyword/ID queries.
- **Bad:** **No Prompt/Model Versioning or Drift Monitoring:** Prompts are inline strings (`llm.py:98, 128-142`); `MODEL_NAME` uses floating tag `llama3.1:8b`; token usage and retrieval metrics are not recorded.
- **Single Biggest Risk:** Silent PII failure feeds sensitive data into irreversible vector embeddings, while broken evaluation and bypassable guardrails leave hallucination and prompt-injection risks unmeasured.

### 13. Compliance and Enterprise Readiness — **2 / 10**
- **Good:** Explicit recognition of enterprise requirements (RBAC groups, audit logging table `AuditLog`, PII redaction intent, local inference option).
- **Bad:** **Non-Compliant Security Controls:** Broken OIDC verification (`src/auth/oidc.py:66-70`), semantic cache ACL leakage (`src/retrieval/search.py:111`), silent PII failure (`src/ingestion/parsers.py:18-28`), and unprivileged ingestion access (`src/main.py:314-361`) violate SOC2/GDPR/HIPAA baseline controls.
- **Bad:** **Plaintext PII in Audit Logs & Missing Audit Coverage (`src/db/models.py:42-52`, `src/main.py:426-479`):** `AuditLog` stores raw queries and responses without PII redaction, retention/deletion policies, or tamper protection; there is no ingestion audit table tracking who uploaded or modified documents.
- **Bad:** **No Multi-Tenancy or Document ACL Administration:** Global `ask_the_company` Qdrant collection has no tenant isolation; no endpoint exists to inspect, set, or update document ACLs; no user deactivation, password policy, or TLS termination.
- **Single Biggest Risk:** Failing core data-isolation and PII redaction controls exposes regulated data across user boundaries and creates direct GDPR/HIPAA/SOC2 liability.

---

## Phase 4: Judgment & Remediation Roadmap

### Overall Score Weighting
Weighted total = **30.1 / 100** (rounded **30 / 100**):
`Security (15%) + Correctness (15%) + Architecture (10%) + Reliability (10%) + Compliance (10%) + Testing (8%) + Scalability (8%) + DevOps (8%) + Data/ML (6%) + Code Quality (4%) + Observability (2%) + Dependencies (2%) + Docs/DX (2%)`.

### Honest Assessment (Architecture Review Board Perspective)
If this repository were presented to an enterprise architecture review board or hiring manager today:
- **What an ARB/Hiring Manager would say:** *"This looks like a well-documented hackathon or portfolio MVP whose marketing/docs dramatically outpaced its implementation. The author clearly understands modern RAG concepts (hybrid dense+sparse vectors, cross-encoder reranking, DB-level ACL filtering, semantic caching, DLQs, OIDC), but critical security and correctness invariants fail open or leak across boundaries, dependencies are unpinned and breaking on Python 3.13, and half the documented enterprise features don't exist in code."*
- **What it actually does well:** The conceptual pipeline design (`BGE-M3` + Qdrant RRF + `BGE-Reranker-v2-m3` + Celery DLQ + Presidio + RedisVL) is genuinely coherent and avoids naive pitfalls like in-memory `rank-bm25` or post-retrieval ACL filtering in the direct Qdrant query path. Deterministic SHA-256 hashing for sparse vector indices (`src/ingestion/pipeline.py:51-54`) and offloading sync work via `run_in_threadpool` show real engineering awareness.

### Prioritized Remediation Roadmap

#### P0 — Must Fix Before Any Production Use
1. **Fix OIDC Signature Verification Bypass** (`src/auth/oidc.py:66-70`) — Remove all unverified JWT decode fallbacks; fail closed (`401`) on JWKS fetch or signature/issuer/audience errors. **Effort:** 2 hours.
2. **Fix Semantic Cache ACL Leakage** (`src/retrieval/search.py:107-113`, `src/main.py:451-455`) — Partition or filter cache keys by exact sorted `user_groups` (or require user groups to satisfy *all* contributing chunk groups, never bypassing on `"Public"` or empty `required_groups`). **Effort:** 4 hours.
3. **Fix Presidio PII Redaction Fail-Open** (`src/ingestion/parsers.py:17-39`, `Dockerfile:23`) — Configure `NlpEngineProvider` explicitly for a pre-installed model (`en_core_web_sm` or baked-in `en_core_web_lg`), fail worker startup if initialization fails, and abort chunk ingestion if redaction errors. **Effort:** 4 hours.
4. **Lock Down Ingestion Authorization & Document ACLs** (`src/main.py:314-401`, `src/ingestion/parsers.py:140-180`) — Require `"admin"`/`"ingestor"` group on `/ingest` and `/ingest/file`, replace filename heuristics with explicit validated `allowed_groups`, sanitize filenames, and cap upload size. **Effort:** 1 day.
5. **Patch Next.js Critical CVEs & Lock Secrets** (`frontend/package.json:13`, `config.py:38`, `docker-compose.yml`) — Upgrade `next` to patched release, commit `package-lock.json`, fail startup on missing/default `JWT_SECRET` and DB/MinIO passwords, remove hardcoded client demo passwords, and move JWTs out of `localStorage` to `HttpOnly` cookies. **Effort:** 1 day.
6. **Stop Swallowing Errors in Ingestion & LLM** (`src/ingestion/pipeline.py:108-115`, `src/retrieval/llm.py:61-88`) — Re-raise parser/DB failures so Celery DLQ works; raise HTTP 502/503 on LLM outage instead of caching error strings as HTTP 200. **Effort:** 3 hours.

#### P1 — Fix Soon (Required for Staging / Pilot)
7. **Implement Qdrant Version Tombstones & Fix Deduplication** (`src/ingestion/pipeline.py:123-233`, `src/retrieval/search.py:185-192`) — Add `is_active: true` to Qdrant payloads and filters; mark/delete prior Qdrant points on re-ingestion; fix `MinHashLSH` version handling, Redis URL parsing, and sparse hash-collision aggregation. **Effort:** 1.5 days.
8. **Stabilize Dependencies & CI Pipeline** (`requirements.txt`, `.github/workflows/ci.yml`, `src/db/connection.py`) — Upgrade `FlagEmbedding`/`transformers` for Python 3.11–3.13 compatibility, split extras, generate lockfiles, add Alembic DB migrations, fix `tests/conftest.py` isolation, remove `ruff` ignores, and add `mypy`, `bandit`, `pip-audit`, and frontend CI checks. **Effort:** 2 days.
9. **Fix Docker Compose & Service Wiring** (`docker-compose.yml`, `src/app.py:19`, `prometheus.yml:6`, `src/main.py:275-309`) — Add Next.js `frontend/` Dockerfile and service, fix `API_URL` in `src/app.py`, fix `prometheus.yml` target (`api:8000`), pin image versions, add healthchecks, and return HTTP 503 on `/health` dependency failures. **Effort:** 1 day.
10. **Fix Thread-Unsafe DB Session & Confidence Gate Fallback** (`src/main.py:412-481`, `src/retrieval/search.py:252-253`, `src/app.py:221-253`) — Open fresh `SessionLocal()` inside threadpool DB helpers, fail closed when reranker is unavailable, and HTML-escape Streamlit markdown rendering. **Effort:** 4 hours.

#### P2 — Should Do (Operational & Quality Hardening)
11. **Decouple Embedding/Reranking Service & Async LLM I/O** (`src/main.py:147-157`, `src/retrieval/llm.py`, `src/ingestion/pipeline.py:164`) — Serve `BGE-M3` and `BGE-Reranker` via a shared inference service or remove duplicate `IngestionPipeline` from API; switch `requests` to `httpx.AsyncClient`; batch embeddings (`batch_size=16-32`); use Redis-backed `slowapi`. **Effort:** 3 days.
12. **Implement Real OIDC PKCE Flow & Complete Observability** (`frontend/src/app/login/page.tsx:206`, `src/retrieval/llm.py`, `src/main.py`) — Wire real OIDC PKCE redirect/callback, bind `X-Request-ID` to `structlog` JSON logs, wire Langfuse retrieval/rerank spans and env vars, and add Grafana dashboards. **Effort:** 3 days.
13. **Repair RAGAS Evaluation & Expand Test Coverage** (`tests/evaluation.py`, `tests/`) — Fix `evaluation.py`, add integration tests for PDF/Excel/Presidio/Qdrant/Celery DLQ/OIDC, and add Playwright/Jest tests for `frontend/`. **Effort:** 2–3 days.
14. **Harden Audit Logging & Multi-Tenancy Controls** (`src/db/models.py`, `src/main.py`) — Redact PII in `AuditLog`, add ingestion audit records, add document ACL management APIs, and add tenant ID scoping. **Effort:** 3 days.

#### P3 — Nice to Have
15. **Align Docs with Reality & Add Kubernetes/Helm Charts** (`docs/`, `README.md`, `sentient_foundation_pitch_deck.md`) — Sync all docs with actual code, remove stale pitch/template artifacts, add Helm charts if K8s deployment is desired, and implement semantic cache invalidation on document update. **Effort:** 3–5 days.

### Fastest Path to Production (Minimum Ordered Sequence)
1. **Security Lockdown (Day 1–2):** Remove `src/auth/oidc.py` unverified fallback; enforce admin RBAC + upload validation on `/ingest*`; replace filename ACL heuristics with explicit ACL metadata; fail startup on default secrets; upgrade `next@14.2.4` and move auth tokens to `HttpOnly` cookies.
2. **Data & Privacy Integrity (Day 3–4):** Fix Presidio model loading (`en_core_web_sm`/`lg`) to fail closed; fix semantic cache group-key isolation in `src/retrieval/search.py` and `src/main.py`; add Qdrant `is_active` tombstones and filter; re-raise ingestion parse errors so Celery DLQ works; return 503 on LLM errors instead of caching error strings.
3. **Build, Migrations & CI (Day 5–6):** Modernize `requirements.txt` with lockfiles; add Alembic migrations; fix `tests/conftest.py` isolation; add frontend Dockerfile + Compose service; fix `prometheus.yml` and `/health` 503 readiness; enforce strict `ruff`, `mypy`, `tsc`, `npm audit`, and `pytest` in CI.
4. **Minimal Production Verification (Day 7):** Run full Compose stack smoke test (ingestion -> Presidio redaction -> Qdrant ACL query -> cache isolation -> DLQ retry -> OIDC token validation) and fix `tests/evaluation.py` baseline against real seed data before go-live.
