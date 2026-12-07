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
    qdrant_client = QdrantClient(host=Config.QDRANT_HOST, port=Config.QDRANT_PORT)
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
    except Exception as e:
        logger.warning(f"Could not initialize Qdrant collection: {e}")

def init_dbs():
    init_postgres()
    init_qdrant()
