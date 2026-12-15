# AskTheCompany: Zero-Trust Enterprise RAG

Self-hosted retrieval-augmented generation over company documents, built so that a user can never
retrieve, see or be answered from a document they are not allowed to read. Everything runs on your
own infrastructure (Docker Compose); no document or question leaves it.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)](https://www.python.org/downloads/)
[![CI](https://img.shields.io/badge/CI-GitHub_Actions-2088FF.svg)](.github/workflows/ci.yml)

What it does today:

- **Payload-level ACLs.** Every chunk in Qdrant carries its `allowed_groups`, `workspace_id` and
  `is_active` flag; every search is filtered on all three, so unauthorised chunks are never retrieved.
- **Workspaces.** Users, documents, audit logs and failed ingestions belong to a workspace; search,
  the semantic cache and the admin views never cross workspaces.
- **PII redaction.** Microsoft Presidio, with GLiNER for names, redacts names, emails, phone numbers, credit cards and US SSNs
  before text is embedded, and again before questions and answers are written to the audit log.
  Ingestion fails closed if Presidio cannot start.
- **Hybrid retrieval.** BGE-M3 dense + sparse vectors fused with RRF in Qdrant, HyDE query expansion,
  then BGE-Reranker-v2-m3.
- **Grounded answers.** A confidence gate refuses to answer when reranking failed or scored too low,
  and a citation validator strips citations of documents that were not retrieved (no valid citation,
  no answer).
- **Local or SSO login.** Built-in accounts with JWTs in an HttpOnly cookie, or OpenID Connect
  (Authorization Code + PKCE) against Keycloak, Okta, Azure AD or any OIDC provider.
- **Reliable ingestion.** Uploads go to MinIO and are processed by Celery workers with retries and
  backoff; exhausted jobs land in a dead letter queue that admins can retry.
- **Audit trail.** Redacted query logs (deleted after `AUDIT_RETENTION_DAYS`, default 90) and a
  permanent admin event trail (uploads, group changes, registrations, DLQ retries).
- **Observability.** Prometheus metrics, structured JSON logs, and optional Langfuse (v4) traces of
  every retrieval and LLM call.

## Architecture

```mermaid
graph TD
    A["Upload: PDF, Markdown, Slack JSON, CSV/XLSX"] --> B["FastAPI /ingest/file"]
    B --> S3["MinIO"]
    B --> C["Celery worker (retries, DLQ)"]
    C --> P["Parsers: Unstructured (PDF + OCR), pandas (CSV/XLSX), Markdown headings, Slack threads"]
    P --> H["Presidio PII redaction"]
    H --> J["Chunks of about 400 tokens, inside sections of up to 2048"]
    J --> K["BGE-M3 dense + sparse"]
    K --> L["Qdrant: vectors + ACL / workspace payload"]
    J --> M[("PostgreSQL: users, workspaces, document versions, audit, DLQ, admin events")]

    N["Question + session (local JWT or OIDC)"] --> O["FastAPI /query (rate limited)"]
    O --> Q{"Semantic cache (RedisVL), same workspace and groups only"}
    Q -->|hit| R["Cached answer"]
    Q -->|miss| T["HyDE"]
    T --> U["Qdrant hybrid search with ACL + workspace filter"]
    U --> V["BGE-Reranker-v2-m3"]
    V --> W["Confidence gate + citation validator"]
    W --> X["Ollama or vLLM"]
    X --> Y["Next.js app / Streamlit console"]
    O -.-> Z["Langfuse traces, Prometheus metrics"]
```

Details: [docs/design_doc.md](docs/design_doc.md) (how it works and why) and
[docs/architecture_tech_stack.md](docs/architecture_tech_stack.md) (components, versions, ports).

## Quickstart

```bash
git clone https://github.com/ManoharKonala/AskTheCompnay.git
cd AskTheCompnay
cp .env.example .env        # replace every <placeholder>; the stack refuses to start without them
docker compose up -d        # the API applies database migrations on start
docker compose exec ollama ollama pull llama3.1:8b
```

| Interface | URL |
|---|---|
| Next.js app | http://localhost:3000 |
| Streamlit console | http://localhost:8501 |
| API docs (Swagger) | http://localhost:8000/docs |
| Langfuse | http://localhost:3002 |
| Prometheus / Grafana | http://localhost:9090 / http://localhost:3001 |
| MinIO console | http://localhost:9001 |

These addresses work on the machine running the stack only: every port is bound to `127.0.0.1`, and Qdrant,
Redis and Grafana need the `QDRANT_API_KEY`, `REDIS_PASSWORD` and `GRAFANA_ADMIN_PASSWORD` from `.env`.

The first admin is created from `BOOTSTRAP_ADMIN_USER` / `BOOTSTRAP_ADMIN_PASSWORD`. Set
`AUTH_MODE=oidc` and the `OIDC_*` variables to use SSO instead (see `.env.example`).

### Serving other people (HTTPS)

Set `APP_DOMAIN`, `CADDY_TLS`, `NEXT_PUBLIC_API_URL=https://<APP_DOMAIN>/api`, `CORS_ORIGINS=https://<APP_DOMAIN>`,
`COOKIE_SECURE=true` and `APP_ENV=production` in `.env`, then:

```bash
docker compose --profile https up -d --build
```

Caddy is then the only service reachable from other machines: the web app at `https://<APP_DOMAIN>`, the API under
`/api`. `CADDY_TLS=internal` needs no internet (install Caddy's root certificate on the clients), an email address
gets a Let's Encrypt certificate, and `/certs/cert.pem /certs/key.pem` uses your own from `./certs`. Outside
`APP_ENV=dev` the API refuses to start with a missing secret, a placeholder from `.env.example` or
`COOKIE_SECURE=false`.

### Upgrading an existing installation

Add `QDRANT_API_KEY`, `REDIS_PASSWORD` and `GRAFANA_ADMIN_PASSWORD` to `.env` (compose stops with a message naming
any that is missing), then `docker compose up -d --build`. The API adds the `username` column to the audit log on
start. Logins now last `SESSION_MINUTES` (8 hours), and removing a user's group takes effect at once.

## Development

```bash
pip install -r requirements.lock -r requirements-dev.txt \
  --extra-index-url https://download.pytorch.org/whl/cpu
pytest tests/                                  # API, ACL, ingestion, tenancy, OIDC, tracing
ruff check src/ tests/ alembic/ config.py && mypy
cd frontend && npm ci && npm run lint && npm test && npm run build
```

CI runs ruff, mypy, bandit, pip-audit on the lock file, the pytest suite against PostgreSQL and
Redis, the frontend lint, tests, type check, build and `npm audit`, and builds both images.
`python tests/evaluation.py` runs a RAGAS and ACL-leak evaluation against a live stack.

## Roadmap (not implemented yet)

- Kubernetes / Helm deployment (Compose is the only supported deployment).
- A separate model-serving service for BGE-M3 and the reranker (today each API and worker process
  loads them once).
- LLM failover between models or backends (an LLM outage returns 503 today).
- Per-document semantic cache invalidation (a new document version currently clears the whole cache).
- OIDC token refresh and RP-initiated logout (SSO sessions end when the IdP access token expires).
- Provisioned Grafana dashboards; Prometheus scraping works but no dashboards ship.
- More PII entity types and custom recognisers (employee IDs, project codes).

## License

MIT; see [LICENSE](LICENSE).
