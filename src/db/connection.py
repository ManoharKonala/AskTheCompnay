import logging
import os

from alembic import command
from alembic.config import Config as AlembicConfig
from qdrant_client import QdrantClient
from qdrant_client.http import models as rest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from config import Config

logger = logging.getLogger(__name__)

# ==========================================
# Database Setup
# ==========================================
engine = create_engine(Config.DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def init_postgres():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    alembic_cfg = AlembicConfig(os.path.join(repo_root, "alembic.ini"))
    alembic_cfg.set_main_option("script_location", os.path.join(repo_root, "alembic"))
    with engine.begin() as conn:
        alembic_cfg.attributes["connection"] = conn
        command.upgrade(alembic_cfg, "head")
    logger.info("PostgreSQL Alembic migrations applied (head).")

# ==========================================
# Qdrant Setup
# ==========================================
qdrant_client: QdrantClient | None
try:
    qdrant_client = QdrantClient(
        host=Config.QDRANT_HOST,
        port=Config.QDRANT_PORT,
        api_key=Config.QDRANT_API_KEY or None,
        https=Config.QDRANT_HTTPS,  # would otherwise turn on with the key
    )
except Exception as e:
    logger.warning(f"Could not connect to Qdrant at {Config.QDRANT_HOST}:{Config.QDRANT_PORT}: {e}")
    qdrant_client = None

COLLECTION_NAME = "ask_the_company"


def require_qdrant(client: QdrantClient | None) -> QdrantClient:
    """Returns the Qdrant client, or raises when it could not be created at startup."""
    if client is None:
        raise RuntimeError("Qdrant is not available")
    return client

def init_qdrant():
    if not qdrant_client:
        logger.info("Qdrant client not initialized; skipping collection creation.")
        return
    try:
        collections = qdrant_client.get_collections().collections
        exists = any(c.name == COLLECTION_NAME for c in collections)

        if not exists:
            qdrant_client.create_collection(
                collection_name=COLLECTION_NAME,
                vectors_config=rest.VectorParams(
                    size=1024,  # BGE-M3 dense vector size
                    distance=rest.Distance.COSINE
                ),
                sparse_vectors_config={
                    "text-sparse": rest.SparseVectorParams(
                        index=rest.SparseIndexParams(
                            on_disk=True
                        )
                    )
                }
            )
            logger.info(f"Qdrant collection '{COLLECTION_NAME}' created with dense (1024) and sparse vector configs.")
        else:
            logger.info(f"Qdrant collection '{COLLECTION_NAME}' already exists.")
        scope_qdrant_points_to_workspaces(qdrant_client)
    except Exception as e:
        logger.warning(f"Could not initialize Qdrant collection: {e}")


def scope_qdrant_points_to_workspaces(client: QdrantClient) -> None:
    """Indexes workspace_id and moves points ingested before workspaces existed into the default one.

    Search always filters on workspace_id, so a point without it would otherwise be invisible.
    Idempotent: only points with no workspace_id are touched.
    """
    from src.db.models import DEFAULT_WORKSPACE_ID

    client.create_payload_index(
        collection_name=COLLECTION_NAME,
        field_name="workspace_id",
        field_schema=rest.PayloadSchemaType.INTEGER,
    )
    client.set_payload(
        collection_name=COLLECTION_NAME,
        payload={"workspace_id": DEFAULT_WORKSPACE_ID},
        points=rest.FilterSelector(
            filter=rest.Filter(must=[rest.IsEmptyCondition(is_empty=rest.PayloadField(key="workspace_id"))])
        ),
    )

def init_dbs():
    init_postgres()
    init_qdrant()
