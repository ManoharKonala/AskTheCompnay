# Audit Coverage Log

> **Repository:** `https://github.com/ManoharKonala/AskTheCompnay.git`  
> **Audited Commit (`HEAD`):** `e15fa3d50fc6a34f713a11bee1ed5428a51b408d` (`main`)  
> **Workspace Note:** At audit start, the local working tree at `C:\Users\konal\RAG-Futurense` had all 51 tracked files deleted from disk (`git status` reported all 51 tracked files as `deleted:`, leaving only `.git`). Per user instruction ("clone the repo itself"), the intact repository at commit `e15fa3d` was cloned into an isolated scratch directory (`...\scratch\repo`) and audited in full without modifying any source code.

## Coverage Summary

- **Total repository files (excluding `.git`, `node_modules`, `.next`, `venv`):** `51`
- **Files read in full:** `51 / 51` (`100%`)
- **Files skipped:** `0`

---

## Complete File Inventory

| # | Path | Bytes | Status | Notes |
| :---: | :--- | :---: | :--- | :--- |
| 1 | `.env.example` | 1,410 | Read (full, L1-46) | Env var template; missing Langfuse & HF token vars |
| 2 | `.github/workflows/ci.yml` | 3,071 | Read (full, L1-112) | CI config; ignores ruff rules, no mypy/frontend/security checks |
| 3 | `.gitignore` | 211 | Read (full, L1-13) | Includes stale template filenames (`01_Workflow_Guide.md`, etc.) |
| 4 | `Dockerfile` | 985 | Read (full, L1-32) | Python 3.11-slim, CPU torch, `spacy download en_core_web_sm \|\| true` |
| 5 | `LICENSE` | 1,100 | Read (full, L1-21) | MIT License (`Copyright (c) 2026 Futurense Technologies`) |
| 6 | `README.md` | 6,891 | Read (full, L1-139) | Project overview; multiple claims diverge from implementation |
| 7 | `config.py` | 2,309 | Read (full, L1-46) | Env config + hardcoded insecure fallback defaults + HF monkey-patch |
| 8 | `data/seed/confluence/sample_policy.md` | 428 | Read (full, L1-11) | Sample leave policy with `> **Allowed Groups:** HR, Management` |
| 9 | `data/seed/excel/employee_salary_bands.csv` | 222 | Read (full, L1-5) | Salary bands L1/L2/M1/D1 (diverges from `tests/evaluation.py`) |
| 10 | `data/seed/pdfs/employee_handbook.pdf` | 1,558 | Read (full, 1 page) | Inspected visually & OCR text extracted |
| 11 | `data/seed/slack/slack_export.json` | 298 | Read (full, L1-12) | 2 sample Slack messages (Q3 revenue target) |
| 12 | `docker-compose.yml` | 4,736 | Read (full, L1-192) | 12 services + commented `vllm`; omits Next.js `frontend/` |
| 13 | `docs/architecture_tech_stack.md` | 22,335 | Read (full, L1-592) | Detailed architecture reference; references missing `/docs/adr/` |
| 14 | `docs/design_doc.md` | 15,715 | Read (full, L1-261) | Design doc; multiple unimplemented features |
| 15 | `frontend/next.config.js` | 228 | Read (full, L1-9) | `NEXT_PUBLIC_API_URL` fallback `http://localhost:8000` |
| 16 | `frontend/package.json` | 612 | Read (full, L1-26) | `next@14.2.4`; missing `eslint`/`eslint-config-next`; no lockfile |
| 17 | `frontend/postcss.config.js` | 89 | Read (full, L1-6) | Standard Tailwind/Autoprefixer config |
| 18 | `frontend/src/app/admin/page.tsx` | 14,692 | Read (full, L1-353) | Ingestion, DLQ table/retry, Audit Logs UI |
| 19 | `frontend/src/app/globals.css` | 632 | Read (full, L1-22) | Tailwind base + glassmorphism utility classes |
| 20 | `frontend/src/app/layout.tsx` | 2,796 | Read (full, L1-66) | Root layout & nav bar |
| 21 | `frontend/src/app/login/page.tsx` | 9,318 | Read (full, L1-224) | Hardcoded demo passwords; OIDC button is `alert()` placeholder |
| 22 | `frontend/src/app/page.tsx` | 10,402 | Read (full, L1-240) | Search UI, lineage cards, cache badge |
| 23 | `frontend/src/lib/api.ts` | 4,392 | Read (full, L1-157) | Fetch wrappers + `localStorage` session storage |
| 24 | `frontend/tailwind.config.js` | 536 | Read (full, L1-24) | Tailwind theme config |
| 25 | `frontend/tsconfig.json` | 604 | Read (full, L1-26) | Strict TypeScript config |
| 26 | `prometheus.yml` | 146 | Read (full, L1-7) | Scrapes `host.docker.internal:8000` |
| 27 | `requirements.txt` | 1,286 | Read (full, L1-53) | Mixed pins & unpinned `>=`; hangs `pip` resolver |
| 28 | `sentient_foundation_pitch_deck.md` | 8,392 | Read (full, L1-92) | Grant pitch deck making overstated production claims |
| 29 | `src/__init__.py` | 43 | Read (full, L1) | Comment only |
| 30 | `src/app.py` | 16,048 | Read (full, L1-356) | Legacy Streamlit UI; hardcoded `localhost:8000`; XSS via `unsafe_allow_html` |
| 31 | `src/auth/__init__.py` | 15 | Read (full, L1) | Comment only |
| 32 | `src/auth/jwt.py` | 1,486 | Read (full, L1-42) | `bcrypt` + `python-jose` `HS256` JWT helpers |
| 33 | `src/auth/oidc.py` | 3,746 | Read (full, L1-109) | `PyJWKClient` + dangerous unverified-signature fallback |
| 34 | `src/celery_app.py` | 2,828 | Read (full, L1-82) | Celery worker init + `ingest_file_task` + DLQ persistence |
| 35 | `src/db/__init__.py` | 19 | Read (full, L1) | Comment only |
| 36 | `src/db/connection.py` | 2,697 | Read (full, L1-75) | SQLAlchemy + Qdrant init; broken SQLite fallback |
| 37 | `src/db/models.py` | 2,935 | Read (full, L1-63) | 5 SQLAlchemy tables (`User`, `Document`, `DocumentChunk`, `AuditLog`, `FailedIngestion`) |
| 38 | `src/ingestion/__init__.py` | 20 | Read (full, L1) | Comment only |
| 39 | `src/ingestion/parsers.py` | 6,706 | Read (full, L1-182) | Presidio global init + 4 parsers; filename-based ACL heuristics |
| 40 | `src/ingestion/pipeline.py` | 10,487 | Read (full, L1-274) | MinHashLSH + BGE-M3 + PG/Qdrant ingestion; swallows parse errors |
| 41 | `src/main.py` | 21,816 | Read (full, L1-592) | FastAPI app, middleware, MinIO, auth, ingestion, query, admin routes |
| 42 | `src/retrieval/__init__.py` | 20 | Read (full, L1) | Comment only |
| 43 | `src/retrieval/llm.py` | 7,536 | Read (full, L1-173) | Ollama/vLLM clients, Langfuse `@observe`, confidence gate, citation check |
| 44 | `src/retrieval/search.py` | 10,659 | Read (full, L1-256) | RedisVL cache + HyDE + Qdrant hybrid ACL search + BGE-Reranker |
| 45 | `tests/__init__.py` | 17 | Read (full, L1) | Comment only |
| 46 | `tests/conftest.py` | 3,938 | Read (full, L1-138) | Test fixtures; fails to isolate `init_dbs()` during FastAPI lifespan |
| 47 | `tests/evaluation.py` | 3,851 | Read (full, L1-105) | Broken RAGAS script (`hybrid_search` AttributeError, mocked answers) |
| 48 | `tests/test_api.py` | 5,950 | Read (full, L1-145) | 6 FastAPI endpoint tests (all 6 error without live Postgres) |
| 49 | `tests/test_llm.py` | 1,445 | Read (full, L1-39) | 3 unit tests for `LLMService` |
| 50 | `tests/test_rag.py` | 2,625 | Read (full, L1-57) | 3 unit tests for Confluence/Slack parsers & JWT auth |
| 51 | `tests/test_search.py` | 3,263 | Read (full, L1-85) | 2 unit tests for Qdrant ACL filter & semantic cache |

---

## Tooling & Runtime Verification Coverage

| Check / Tool | Executed? | Outcome & Scope |
| :--- | :--- | :--- |
| `ruff check` (CI flags) | Yes | Passed (ignores `E501,E402,F401,F841,B008`) |
| `ruff check` (strict) | Yes | Failed: 28 errors (`F401`, `E402`) across `src/` & `tests/` |
| `bandit -r src/ config.py` | Yes | 7 findings (6 Medium `B113` missing timeout, 1 Low `B110` `try/except/pass` in `src/app.py`) |
| `pip install -r requirements.txt` (Py 3.13) | Yes | Hung >29 min backtracking (canceled); `uv pip install` failed building `tokenizers==0.13.3` (no Rust compiler) |
| `uv pip install -r requirements.txt` (Py 3.11.9) | Yes | Succeeded (288 packages resolved in 2.88s, installed in ~25m) |
| `pytest tests/ -v --cov=src` (Py 3.11.9) | Yes | 8 passed, 6 errors (`test_api.py` `InterfaceError` connecting to `localhost:5432`); 40% coverage |
| `npm install` (`frontend/`) | Yes | Installed 105 packages; warned `next@14.2.4` security vulnerability |
| `npm audit` (`frontend/`) | Yes | 2 vulnerabilities (1 Critical on `next`, 1 High on `postcss`) |
| `npx tsc --noEmit` (`frontend/`) | Yes | Passed (0 TypeScript errors) |
| `npm run build` (`frontend/`) | Yes | Passed (Next.js static build) |
| `npm run lint` (`frontend/`) | Yes | Failed non-interactively (prompts to configure ESLint; no `eslint` installed) |
| `mypy` / `pip-audit` / `semgrep` / `gitleaks` / `trivy` | No | Not installed on host (`command not found`); replaced with manual code review & regex scans |
| Live Docker Compose / Ollama / Keycloak / Qdrant | No | **UNVERIFIED** — Docker daemon requires elevated privileges / not running on Windows host |
