import os
import re
import uuid
import logging
import tempfile
import time
from functools import lru_cache
from contextlib import asynccontextmanager
from typing import List, Optional, Dict, Any

from fastapi import FastAPI, Depends, HTTPException, status, Query, Request, UploadFile, File, Form, Response
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, Field
try:
    from prometheus_fastapi_instrumentator import Instrumentator
except ImportError:
    Instrumentator = None

try:
    from minio import Minio
except ImportError:
    Minio = None

try:
    from slowapi import Limiter, _rate_limit_exceeded_handler
    from slowapi.util import get_remote_address
    from slowapi.errors import RateLimitExceeded
except ImportError:
    class Limiter:
        def __init__(self, key_func=None):
            pass
        def limit(self, limit_value):
            def decorator(func):
                return func
            return decorator
    def get_remote_address(request):
        return "127.0.0.1"
    class RateLimitExceeded(Exception):
        pass
    def _rate_limit_exceeded_handler(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=429, content={"detail": "Rate limit exceeded"})

from config import Config
from src.db import connection as db_connection
from src.db.connection import get_db, init_dbs
from src.db.models import User, AuditLog, FailedIngestion
from src.auth.jwt import get_password_hash, verify_password, create_access_token, decode_access_token
from src.auth.oidc import verify_oidc_token
from src.ingestion.parsers import validate_allowed_groups
from src.ingestion.pipeline import IngestionPipeline, SEED_FILE_ACLS, SEED_SOURCE_DEFAULT_ACLS
from src.retrieval.search import SearchService
from src.retrieval.llm import LLMService, LLMServiceError
from src.celery_app import ingest_file_task

try:
    import structlog
except ImportError:
    structlog = None

# ==========================================
# Logging Configuration
# ==========================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
)
if structlog is not None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    logger = structlog.get_logger("askthecompany.api")
else:
    logger = logging.getLogger("askthecompany.api")

# ==========================================
# Rate Limiter
# ==========================================
limiter = Limiter(key_func=get_remote_address)

# ==========================================
# Application Lifespan & Initialization
# ==========================================
def seed_bootstrap_admin() -> None:
    if Config.APP_ENV != "dev" and (
        not Config.BOOTSTRAP_ADMIN_USER or not Config.BOOTSTRAP_ADMIN_PASSWORD
    ):
        raise RuntimeError(
            "BOOTSTRAP_ADMIN_USER and BOOTSTRAP_ADMIN_PASSWORD must be set when APP_ENV != 'dev'."
        )
    if not Config.BOOTSTRAP_ADMIN_USER or not Config.BOOTSTRAP_ADMIN_PASSWORD:
        return

    db = db_connection.SessionLocal()
    try:
        existing = db.query(User).filter(User.username == Config.BOOTSTRAP_ADMIN_USER).first()
        if not existing:
            admin_user = User(
                username=Config.BOOTSTRAP_ADMIN_USER,
                hashed_password=get_password_hash(Config.BOOTSTRAP_ADMIN_PASSWORD),
                groups=["admin", "Public"],
            )
            db.add(admin_user)
            db.commit()
            logger.info("Seeded bootstrap admin user '%s'.", Config.BOOTSTRAP_ADMIN_USER)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    Config.validate_runtime_secrets()
    logger.info("Initializing database schemas and vector collections...")
    init_dbs()
    ensure_minio_bucket()
    seed_bootstrap_admin()
    logger.info("Application startup complete.")
    yield
    logger.info("Application shutdown.")

app = FastAPI(
    title="AskTheCompany Enterprise API",
    description="Zero-Trust, High-Throughput Enterprise RAG with Payload ACLs & Presidio PII Redaction",
    version="2.0.0",
    lifespan=lifespan
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# ==========================================
# CORS Middleware for Next.js & UI
# ==========================================
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin for origin in Config.CORS_ORIGINS if origin != "*"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Requested-With",
        "X-CSRF-Check",
        "X-Request-ID",
    ],
)

# ==========================================
# Request Tracing Middleware
# ==========================================
@app.middleware("http")
async def add_correlation_id_and_timing(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
    start_time = time.perf_counter()
    if structlog is not None:
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
    try:
        response: Response = await call_next(request)
        process_time = time.perf_counter() - start_time
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = f"{process_time * 1000:.2f}"
        if structlog is not None:
            logger.info(
                "http_request",
                status_code=response.status_code,
                duration_ms=round(process_time * 1000, 2),
            )
        return response
    finally:
        if structlog is not None:
            structlog.contextvars.clear_contextvars()

# Instrument FastAPI with Prometheus if available
if Instrumentator:
    try:
        Instrumentator().instrument(app).expose(app)
    except Exception as e:
        logger.warning(f"Prometheus instrumentator notice: {e}")

# ==========================================
# MinIO Client
# ==========================================
minio_client = None
if Minio:
    try:
        minio_client = Minio(
            Config.MINIO_ENDPOINT,
            access_key=Config.MINIO_ACCESS_KEY,
            secret_key=Config.MINIO_SECRET_KEY,
            secure=Config.MINIO_SECURE
        )
    except Exception as e:
        logger.warning(f"MinIO client setup notice: {e}")


def ensure_minio_bucket() -> None:
    if not minio_client:
        return
    try:
        if not minio_client.bucket_exists("documents"):
            minio_client.make_bucket("documents")
    except Exception as e:
        logger.warning(f"MinIO initialization notice: {e}")

# ==========================================
# OAuth2 Scheme
# ==========================================
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/token")
oauth2_scheme_optional = OAuth2PasswordBearer(tokenUrl="auth/token", auto_error=False)

# Thread-safe singleton service initialization
@lru_cache(maxsize=1)
def get_pipeline():
    return IngestionPipeline()

@lru_cache(maxsize=1)
def get_llm_service():
    return LLMService()

@lru_cache(maxsize=1)
def get_search_service():
    return SearchService(llm_service=get_llm_service())

# ==========================================
# Pydantic Schemas
# ==========================================
class UserRegister(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)

class UserUpdateGroups(BaseModel):
    groups: List[str]

class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000, description="Query text (max 2000 chars)")

class QueryResponse(BaseModel):
    answer: str
    citations: List[str]
    retrieved_chunks: List[Dict[str, Any]]
    cached: bool

class FailedIngestionResponse(BaseModel):
    id: int
    filepath: str
    source_type: str
    error_message: str
    retry_count: int
    status: str
    created_at: str

# ==========================================
# Authentication Dependency (Local JWT + OIDC)
# ==========================================
def _require_admin(user_payload: Dict[str, Any]) -> None:
    groups = user_payload.get("groups", [])
    if not isinstance(groups, list) or "admin" not in groups:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )


def _require_ingestor(user_payload: Dict[str, Any]) -> None:
    groups = user_payload.get("groups", [])
    if not isinstance(groups, list) or not ({"admin", "ingestor"} & set(groups)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin or ingestor privileges required",
        )


def _sanitize_filename(raw_name: Optional[str]) -> str:
    base = os.path.basename((raw_name or "").replace("\\", "/")).strip()
    sanitized = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".")
    if not sanitized:
        raise HTTPException(status_code=400, detail="Invalid filename")
    return sanitized


def _verify_csrf_for_cookie(request: Request) -> None:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        has_custom_header = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or request.headers.get("X-CSRF-Check") == "1"
        )
        if not has_custom_header:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing CSRF guard header for cookie-authenticated request",
            )


def _decode_token_payload(token: str) -> Dict[str, Any]:
    if Config.AUTH_MODE == "oidc":
        return verify_oidc_token(token)
    return decode_access_token(token)


def get_current_user_payload(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme_optional),
) -> Dict[str, Any]:
    used_cookie = False
    auth_token = token
    if not auth_token:
        auth_token = request.cookies.get(Config.AUTH_COOKIE_NAME)
        used_cookie = bool(auth_token)

    if not auth_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials or token expired",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = _decode_token_payload(auth_token)
    if not payload or not payload.get("sub"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials or token expired",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if used_cookie:
        _verify_csrf_for_cookie(request)

    return payload


def get_optional_user_payload(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme_optional),
) -> Optional[Dict[str, Any]]:
    if not token and not request.cookies.get(Config.AUTH_COOKIE_NAME):
        return None
    return get_current_user_payload(request, token)

# ==========================================
# Authentication Routes
# ==========================================
@app.post("/auth/register", status_code=status.HTTP_201_CREATED, tags=["Authentication"])
@limiter.limit("5/minute")
def register(
    request: Request,
    user_data: UserRegister,
    db: Session = Depends(get_db),
    current_user: Optional[Dict[str, Any]] = Depends(get_optional_user_payload),
):
    if Config.AUTH_MODE == "oidc":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Local registration disabled. System is in OIDC mode (manage users in Keycloak/Okta)."
        )
    if Config.APP_ENV != "dev":
        if not current_user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Admin authentication required for registration",
                headers={"WWW-Authenticate": "Bearer"},
            )
        _require_admin(current_user)
    existing_user = db.query(User).filter(User.username == user_data.username).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already registered"
        )
    
    hashed_password = get_password_hash(user_data.password)
    user = User(
        username=user_data.username,
        hashed_password=hashed_password,
        groups=["Public"]
    )
    db.add(user)
    db.commit()
    return {"message": "User registered successfully"}

@app.post("/auth/token", tags=["Authentication"])
@limiter.limit("10/minute")
def login(
    request: Request,
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    if Config.AUTH_MODE == "oidc":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Direct login endpoint disabled in OIDC mode. Authenticate via your Identity Provider."
        )
    user = db.query(User).filter(User.username == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
        
    access_token = create_access_token(
        data={"sub": user.username, "groups": user.groups}
    )
    response.set_cookie(
        key=Config.AUTH_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=Config.COOKIE_SECURE,
        samesite="lax",
        path="/",
        max_age=60 * 60 * 24,
    )
    return {"access_token": access_token, "token_type": "bearer", "groups": user.groups}


@app.post("/auth/logout", tags=["Authentication"])
def logout(
    request: Request,
    response: Response,
    user_payload: Dict[str, Any] = Depends(get_current_user_payload),
):
    response.delete_cookie(
        key=Config.AUTH_COOKIE_NAME,
        path="/",
        samesite="lax",
    )
    return {"message": "Logged out"}


@app.get("/auth/me", tags=["Authentication"])
def get_current_session(user_payload: Dict[str, Any] = Depends(get_current_user_payload)):
    return {
        "username": user_payload.get("sub"),
        "groups": user_payload.get("groups", ["Public"]),
    }

@app.put("/admin/users/{username}/groups", status_code=status.HTTP_200_OK, tags=["Administration"])
def update_user_groups(
    username: str, 
    group_data: UserUpdateGroups, 
    db: Session = Depends(get_db), 
    current_user: dict = Depends(get_current_user_payload)
):
    _require_admin(current_user)
    try:
        validated_groups = validate_allowed_groups(group_data.groups)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    user = db.query(User).filter(User.username == username).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    user.groups = validated_groups
    db.commit()
    return {"message": f"Updated groups for {username}", "groups": user.groups}

# ==========================================
# Health & Diagnostic Routes
# ==========================================
def _check_readiness(db: Session) -> Dict[str, Any]:
    health_status: Dict[str, Any] = {
        "status": "degraded",
        "postgres": False,
        "qdrant": False,
        "redis": False,
        "llm": False,
        "inference_backend": Config.INFERENCE_BACKEND,
        "auth_mode": Config.AUTH_MODE,
    }

    try:
        from sqlalchemy import text
        db.execute(text("SELECT 1"))
        health_status["postgres"] = True
    except Exception as e:
        logger.warning(f"Postgres health check failed: {e}")

    try:
        db_connection.qdrant_client.get_collections()
        health_status["qdrant"] = True
    except Exception as e:
        logger.warning(f"Qdrant health check failed: {e}")

    try:
        import redis
        r = redis.Redis.from_url(Config.REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
        if r.ping():
            health_status["redis"] = True
    except Exception as e:
        logger.warning(f"Redis health check failed: {e}")

    try:
        import requests
        if Config.INFERENCE_BACKEND == "vllm":
            llm_url = f"{Config.VLLM_API_URL.rstrip('/')}/models"
        else:
            llm_url = f"{Config.OLLAMA_HOST.rstrip('/')}/api/tags"
        resp = requests.get(llm_url, timeout=2)
        resp.raise_for_status()
        health_status["llm"] = True
    except Exception as e:
        logger.warning(f"LLM backend health check failed: {e}")

    all_ready = (
        health_status["postgres"]
        and health_status["qdrant"]
        and health_status["redis"]
        and health_status["llm"]
    )
    health_status["status"] = "ready" if all_ready else "degraded"
    return health_status


@app.get("/health/live", status_code=status.HTTP_200_OK, tags=["Monitoring"])
def health_liveness():
    return {"status": "alive"}


@app.get("/health/ready", tags=["Monitoring"])
@app.get("/health", tags=["Monitoring"])
def health_readiness(db: Session = Depends(get_db)):
    health_status = _check_readiness(db)
    code = status.HTTP_200_OK if health_status["status"] == "ready" else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=code, content=health_status)

# ==========================================
# Ingestion Endpoints (Async & Non-blocking)
# ==========================================
@app.post("/ingest", status_code=status.HTTP_200_OK, tags=["Ingestion"])
async def trigger_ingestion(user_payload: Dict[str, Any] = Depends(get_current_user_payload)):
    _require_ingestor(user_payload)
    try:
        project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
        seed_dir = os.path.join(project_root, 'data', 'seed')
        
        source_mapping = {
            "confluence": "confluence",
            "slack": "slack",
            "excel": "excel",
            "pdfs": "pdf"
        }
        
        task_ids = []
        for folder_name, source_type in source_mapping.items():
            folder_path = os.path.join(seed_dir, folder_name)
            if not os.path.exists(folder_path):
                continue
                
            for root, _, files in os.walk(folder_path):
                for file in files:
                    filepath = os.path.join(root, file)
                    if file.startswith("~$") or file.startswith("temp_"):
                        continue
                    
                    object_name = f"{uuid.uuid4()}_{file}"
                    if minio_client:
                        try:
                            # Non-blocking MinIO upload via threadpool
                            await run_in_threadpool(minio_client.fput_object, "documents", object_name, filepath)
                        except Exception as e:
                            logger.warning(f"Failed to upload {file} to MinIO: {e}")
                        
                    seed_groups = SEED_FILE_ACLS.get(file, SEED_SOURCE_DEFAULT_ACLS[source_type])
                    task = ingest_file_task.delay(filepath, source_type, seed_groups)
                    task_ids.append(task.id)
                    
        return {"status": "success", "message": f"Dispatched {len(task_ids)} ingestion tasks to Celery.", "tasks": task_ids}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Ingestion dispatch failed: {str(e)}"
        )

@app.post("/ingest/file", status_code=status.HTTP_200_OK, tags=["Ingestion"])
async def upload_and_ingest(
    request: Request,
    file: UploadFile = File(...),
    allowed_groups: Optional[str] = Form(None),
    user_payload: Dict[str, Any] = Depends(get_current_user_payload)
):
    _require_ingestor(user_payload)
    temp_filepath = None
    try:
        form_data = await request.form()
        raw_groups = [v for v in form_data.getlist("allowed_groups") if isinstance(v, str)]
        if not raw_groups and allowed_groups is not None:
            raw_groups = [allowed_groups]
        try:
            validated_groups = validate_allowed_groups(raw_groups)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        safe_filename = _sanitize_filename(file.filename)
        ext = os.path.splitext(safe_filename)[1].lower()
        source_mapping = {
            ".md": "confluence",
            ".json": "slack",
            ".csv": "excel",
            ".xlsx": "excel",
            ".pdf": "pdf"
        }
        source_type = source_mapping.get(ext)
        if not source_type:
            raise HTTPException(status_code=400, detail=f"Unsupported file extension {ext}. Supported: .pdf, .md, .json, .csv, .xlsx")

        # Stream upload to temp file while enforcing MAX_UPLOAD_BYTES
        total_bytes = 0
        with tempfile.NamedTemporaryFile(delete=False) as temp_file:
            temp_filepath = temp_file.name
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > Config.MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"File exceeds maximum allowed size of {Config.MAX_UPLOAD_BYTES} bytes",
                    )
                temp_file.write(chunk)

        object_name = f"{uuid.uuid4()}_{safe_filename}"

        def _upload_to_minio():
            if minio_client:
                if not minio_client.bucket_exists("documents"):
                    minio_client.make_bucket("documents")
                minio_client.fput_object("documents", object_name, temp_filepath)

        await run_in_threadpool(_upload_to_minio)
            
        # Dispatch Celery task with MinIO object URI and explicit ACLs
        task = ingest_file_task.delay(
            f"minio://documents/{object_name}", source_type, validated_groups
        )
        
        return {
            "status": "success",
            "message": "File uploaded and ingestion task dispatched.",
            "task": task.id,
            "allowed_groups": validated_groups,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Upload failed: {str(e)}"
        )
    finally:
        if temp_filepath and os.path.exists(temp_filepath):
            os.remove(temp_filepath)

# ==========================================
# RAG Query Endpoint (Rate-limited & Monitored)
# ==========================================
@app.post("/query", response_model=QueryResponse, tags=["Query"])
@limiter.limit("30/minute")
async def query_rag(
    request: Request,
    query_req: QueryRequest,
    user_payload: Dict[str, Any] = Depends(get_current_user_payload),
    search: SearchService = Depends(get_search_service),
    llm: LLMService = Depends(get_llm_service)
):
    username = user_payload.get("sub", "unknown_user")
    user_groups = user_payload.get("groups", ["Public"])
    query_text = query_req.query
    
    # 1. Semantic Cache Lookup (RedisVL)
    cached_answer = await run_in_threadpool(search.semantic_cache_lookup, query_text, user_groups)
    if cached_answer:
        def _record_cache_audit():
            thread_db = db_connection.SessionLocal()
            try:
                user_obj = thread_db.query(User).filter(User.username == username).first()
                user_id = user_obj.id if user_obj else None
                audit_log = AuditLog(
                    user_id=user_id,
                    query=query_text,
                    response=cached_answer,
                    retrieved_chunks={"source": "semantic_cache"}
                )
                thread_db.add(audit_log)
                thread_db.commit()
            finally:
                thread_db.close()

        await run_in_threadpool(_record_cache_audit)
        
        return QueryResponse(
            answer=cached_answer,
            citations=[],
            retrieved_chunks=[],
            cached=True
        )
        
    # 2. Hybrid Search with Vector ACL Filtering (Dense + Sparse + BGE-Reranker)
    # 3. LLM Synthesis with Citation Validation & Confidence Gate
    try:
        retrieved_chunks = await run_in_threadpool(search.search, query_text, user_groups, 5)
        answer, citations = await run_in_threadpool(llm.generate_answer, query_text, retrieved_chunks)
    except LLMServiceError as exc:
        logger.error(f"LLM backend unavailable during /query: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM service is currently unavailable. Please try again later.",
        ) from exc
    
    # 4. Cache Response in Redis only when retrieval succeeded and answer was not refused
    if retrieved_chunks and citations and retrieved_chunks[0].get("rerank_score", 0.0) >= -3.0:
        effective_groups = sorted(set(user_groups) | {"Public"})
        await run_in_threadpool(search.semantic_cache_set, query_text, answer, effective_groups)
    
    # 5. Persist Audit Log in Postgres (dedicated thread-local Session per worker)
    def _record_query_audit():
        thread_db = db_connection.SessionLocal()
        try:
            user_obj = thread_db.query(User).filter(User.username == username).first()
            user_id = user_obj.id if user_obj else None
            
            retrieved_metadata = [
                {
                    "chunk_id": chunk.get("id"),
                    "filename": chunk.get("filename"),
                    "source_type": chunk.get("source_type"),
                    "allowed_groups": chunk.get("allowed_groups"),
                    "rerank_score": chunk.get("rerank_score")
                } for chunk in retrieved_chunks
            ]
            
            audit_log = AuditLog(
                user_id=user_id,
                query=query_text,
                response=answer,
                retrieved_chunks=retrieved_metadata
            )
            thread_db.add(audit_log)
            thread_db.commit()
        finally:
            thread_db.close()

    await run_in_threadpool(_record_query_audit)
    
    return QueryResponse(
        answer=answer,
        citations=citations,
        retrieved_chunks=retrieved_chunks,
        cached=False
    )

# ==========================================
# Administration & Dead Letter Queue (DLQ)
# ==========================================
@app.get("/admin/logs", status_code=status.HTTP_200_OK, tags=["Administration"])
def get_audit_logs(
    skip: int = Query(0, ge=0, description="Number of records to skip"),
    limit: int = Query(50, ge=1, le=500, description="Max records to return"),
    user_payload: Dict[str, Any] = Depends(get_current_user_payload),
    db: Session = Depends(get_db)
):
    _require_admin(user_payload)
        
    logs = db.query(AuditLog).order_by(AuditLog.timestamp.desc()).offset(skip).limit(limit).all()
    total = db.query(AuditLog).count()
    return {
        "total": total,
        "skip": skip,
        "limit": limit,
        "logs": [
            {
                "id": log.id,
                "user_id": log.user_id,
                "query": log.query,
                "response": log.response,
                "timestamp": log.timestamp.isoformat() if log.timestamp else "",
                "retrieved_chunks": log.retrieved_chunks
            }
            for log in logs
        ]
    }

@app.get("/admin/dlq", status_code=status.HTTP_200_OK, tags=["Administration"])
def get_dlq_records(
    status_filter: Optional[str] = Query(None, description="Filter by status (FAILED, RETRIED, RESOLVED)"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    user_payload: Dict[str, Any] = Depends(get_current_user_payload),
    db: Session = Depends(get_db)
):
    _require_admin(user_payload)
    
    query = db.query(FailedIngestion)
    if status_filter:
        query = query.filter(FailedIngestion.status == status_filter.upper())
        
    records = query.order_by(FailedIngestion.created_at.desc()).offset(skip).limit(limit).all()
    total = query.count()
    
    return {
        "total": total,
        "skip": skip,
        "limit": limit,
        "records": [
            {
                "id": r.id,
                "filepath": r.filepath,
                "source_type": r.source_type,
                "error_message": r.error_message,
                "retry_count": r.retry_count,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else ""
            }
            for r in records
        ]
    }

@app.post("/admin/dlq/{dlq_id}/retry", status_code=status.HTTP_200_OK, tags=["Administration"])
def retry_dlq_record(
    dlq_id: int,
    user_payload: Dict[str, Any] = Depends(get_current_user_payload),
    db: Session = Depends(get_db)
):
    _require_admin(user_payload)
        
    record = db.query(FailedIngestion).filter(FailedIngestion.id == dlq_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="DLQ record not found")

    try:
        validated_groups = validate_allowed_groups(record.allowed_groups)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"DLQ record lacks valid allowed_groups: {e}",
        )

    # Re-dispatch Celery task
    task = ingest_file_task.delay(record.filepath, record.source_type, validated_groups)
    record.status = "RETRIED"
    db.commit()
    
    return {
        "status": "success",
        "message": f"Re-dispatched task {task.id} for {record.filepath}",
        "task_id": task.id
    }
