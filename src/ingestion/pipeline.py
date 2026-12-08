import hashlib
import logging
import os
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

import redis
from datasketch import MinHash, MinHashLSH
from FlagEmbedding import BGEM3FlagModel
from qdrant_client.http import models as rest
from sqlalchemy.orm import Session

from config import Config
from src.db.connection import COLLECTION_NAME, SessionLocal, init_dbs, qdrant_client, require_qdrant
from src.db.models import DEFAULT_WORKSPACE_ID, Document, DocumentChunk
from src.ingestion.parsers import (
    ConfluenceParser,
    ExcelCSVParser,
    PDFParser,
    SlackParser,
    init_presidio,
    validate_allowed_groups,
)

SEED_FILE_ACLS: dict[str, list[str]] = {
    "sample_policy.md": ["HR", "Management"],
    "employee_salary_bands.csv": ["HR", "Management", "Finance"],
    "employee_handbook.pdf": ["Public"],
    "slack_export.json": ["Public"],
}

SEED_SOURCE_DEFAULT_ACLS: dict[str, list[str]] = {
    "confluence": ["HR", "Management"],
    "excel": ["HR", "Management", "Finance"],
    "pdf": ["Public"],
    "slack": ["Public"],
}

logger = logging.getLogger(__name__)

def build_lsh_redis_config(redis_url: str) -> dict[str, Any]:
    """Parse REDIS_URL (auth, custom port, db, TLS) into datasketch Redis storage parameters."""
    parsed = urlparse(redis_url)
    cfg: dict[str, Any] = {
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 6379,
    }
    path_db = (parsed.path or "").lstrip("/")
    if path_db.isdigit():
        cfg["db"] = int(path_db)
    if parsed.password:
        cfg["password"] = parsed.password
    if parsed.username:
        cfg["username"] = parsed.username
    if parsed.scheme == "rediss":
        cfg["ssl"] = True
    return cfg


def lsh_key(workspace_id: int, source_type: str, filename: str, version: int, chunk_index: int) -> str:
    """MinHash LSH key for one chunk; the workspace prefix keeps dedup inside a workspace."""
    return f"ws{workspace_id}|{source_type}:{filename}:v{version}:{chunk_index}"


def _split_lsh_key(key: Any) -> tuple[int | None, str]:
    key_str = key.decode("utf-8", errors="ignore") if isinstance(key, bytes) else str(key)
    prefix, sep, rest = key_str.partition("|")
    if sep and prefix.startswith("ws") and prefix[2:].isdigit():
        return int(prefix[2:]), rest
    return None, key_str


def lsh_key_in_workspace(key: Any, workspace_id: int) -> bool:
    """Keys written before workspaces existed have no prefix and belong to the default workspace."""
    key_workspace, _ = _split_lsh_key(key)
    if key_workspace is None:
        return workspace_id == DEFAULT_WORKSPACE_ID
    return key_workspace == workspace_id


def _is_same_document_lsh_key(key: Any, source_type: str, filename: str) -> bool:
    _, key_str = _split_lsh_key(key)
    return key_str.startswith(f"{source_type}:{filename}:") or key_str.startswith(f"{filename}_")


# Initialize Redis client for LSH storage
try:
    redis_client = redis.from_url(Config.REDIS_URL)
    lsh = MinHashLSH(
        threshold=0.9,
        num_perm=128,
        storage_config={
            "type": "redis",
            "redis": build_lsh_redis_config(Config.REDIS_URL),
        },
    )
except Exception as e:
    logger.error(f"Failed to initialize MinHashLSH with Redis: {e}")
    lsh = None


@lru_cache(maxsize=1)
def get_embedding_model() -> BGEM3FlagModel:
    """The process-wide BGE-M3 model (~2.3GB); every pipeline and the search service share it."""
    logger.info("Initializing BGE-M3 model...")
    # Load the BGE-M3 model on CPU by default (since we're on a CPU/Windows environment)
    # use_fp16=False is safer for CPU inference
    return BGEM3FlagModel('BAAI/bge-m3', use_fp16=False)


class IngestionPipeline:
    def __init__(self):
        # Fail closed before loading heavy embedding weights if Presidio PII redaction is broken
        init_presidio()
        self.model = get_embedding_model()

        self.parsers = {
            "confluence": ConfluenceParser(),
            "slack": SlackParser(),
            "excel": ExcelCSVParser(),
            "pdf": PDFParser()
        }

    def hash_token(self, token: str) -> int:
        """Hash a token string to a deterministic 32-bit signed integer for Qdrant sparse vector index.
        Uses SHA-256 instead of Python's built-in hash() which is randomized per process."""
        return int(hashlib.sha256(token.encode('utf-8')).hexdigest(), 16) % 2147483647

    def get_sparse_vector(self, lexical_weights: dict) -> rest.SparseVector:
        """Convert lexical weights from BGE-M3 into a Qdrant SparseVector."""
        aggregated: dict[int, float] = {}
        for token, weight in lexical_weights.items():
            idx = self.hash_token(str(token))
            w = float(weight)
            if idx in aggregated:
                aggregated[idx] = max(aggregated[idx], w)
            else:
                aggregated[idx] = w

        # Qdrant requires sparse vector indices to be unique and sorted
        if aggregated:
            sorted_pairs = sorted(aggregated.items())
            indices, values = zip(*sorted_pairs, strict=True)
            return rest.SparseVector(indices=list(indices), values=list(values))
        return rest.SparseVector(indices=[], values=[])

    def ingest_file(
        self,
        db: Session,
        filepath: str,
        source_type: str,
        allowed_groups: list[str] | None = None,
        workspace_id: int = DEFAULT_WORKSPACE_ID,
    ):
        validated_groups = validate_allowed_groups(allowed_groups)
        is_temp = False
        actual_filepath = filepath
        filename = os.path.basename(filepath)

        try:
            if filepath.startswith("minio://"):
                parts = filepath.replace("minio://", "").split("/")
                bucket_name = parts[0]
                object_name = "/".join(parts[1:])
                filename = object_name

                import tempfile

                from minio import Minio
                minio_client = Minio(
                    Config.MINIO_ENDPOINT,
                    access_key=Config.MINIO_ACCESS_KEY,
                    secret_key=Config.MINIO_SECRET_KEY,
                    secure=Config.MINIO_SECURE
                )
                _, ext = os.path.splitext(object_name)
                temp_fd, temp_path = tempfile.mkstemp(suffix=ext)
                os.close(temp_fd)
                is_temp = True
                actual_filepath = temp_path
                minio_client.fget_object(bucket_name, object_name, temp_path)

            logger.info(f"Parsing {filename} ({source_type})...")

            parser = self.parsers.get(source_type)
            if not parser:
                logger.error(f"No parser found for source type: {source_type}")
                raise ValueError(f"No parser found for source type: {source_type}")

            try:
                chunks_data = parser.parse(actual_filepath, allowed_groups=validated_groups)
            except Exception as e:
                logger.error(f"Failed to parse {filename}: {e}")
                raise

            if not chunks_data:
                logger.warning(f"No text extracted from {filename}")
                return

            # MinHash Deduplication (allow updates to the same document; dedup across other docs)
            unique_chunks_data = []
            pending_lsh = []
            for chunk in chunks_data:
                text = chunk["text_content"]
                m = MinHash(num_perm=128)
                for word in text.split():
                    m.update(word.encode("utf8"))

                is_duplicate = False
                if lsh:
                    result = lsh.query(m)
                    other_matches = [
                        k
                        for k in result
                        if lsh_key_in_workspace(k, workspace_id)
                        and not _is_same_document_lsh_key(k, source_type, filename)
                    ]
                    if other_matches:
                        is_duplicate = True
                        logger.info(f"Duplicate chunk found and skipped: {other_matches[0]}")

                if not is_duplicate:
                    unique_chunks_data.append(chunk)
                    pending_lsh.append((chunk, m))

            chunks_data = unique_chunks_data

            if not chunks_data:
                logger.warning(f"No unique chunks found in {filename} after deduplication.")
                return

            logger.info(f"Extracted {len(chunks_data)} chunks. Generating embeddings...")

            # Extract text contents for embedding generation
            texts = [c["text_content"] for c in chunks_data]

            # Compute embeddings in configured batches
            embeddings_output = self.model.encode(
                texts,
                return_dense=True,
                return_sparse=True,
                return_colbert_vecs=False,
                batch_size=Config.EMBEDDING_BATCH_SIZE,
                max_length=512
            )

            dense_vecs = embeddings_output['dense_vecs']
            sparse_vecs = embeddings_output['lexical_weights']

            # 1. Stage Document & Chunks in a single transaction until Qdrant succeeds
            latest_doc = db.query(Document).filter(
                Document.workspace_id == workspace_id,
                Document.filename == filename,
                Document.source_type == source_type,
            ).order_by(Document.version.desc()).first()
            prior_active_docs = db.query(Document).filter(
                Document.workspace_id == workspace_id,
                Document.filename == filename,
                Document.source_type == source_type,
                Document.is_active == 1,
            ).all()
            prior_active_ids = [d.id for d in prior_active_docs]
            prior_lsh_keys = [
                old_key
                for old_doc in prior_active_docs
                for old_chunk in getattr(old_doc, "chunks", [])
                for old_key in (
                    lsh_key(workspace_id, source_type, filename, old_doc.version, old_chunk.chunk_index),
                    f"{source_type}:{filename}:v{old_doc.version}:{old_chunk.chunk_index}",
                    f"{filename}_{old_chunk.chunk_index}",
                )
            ]

            new_version = (latest_doc.version + 1) if latest_doc else 1
            upserted_to_qdrant = False
            doc = Document(
                filename=filename,
                source_type=source_type,
                workspace_id=workspace_id,
                filepath=filepath, # Keep the original reference path
                version=new_version,
                is_active=1
            )
            try:
                for old_doc in prior_active_docs:
                    old_doc.is_active = 0
                db.add(doc)
                db.flush()

                # 2. Save Chunks in PostgreSQL & prepare Qdrant points
                points = []
                for idx, chunk_data in enumerate(chunks_data):
                    db_chunk = DocumentChunk(
                        document_id=doc.id,
                        chunk_index=chunk_data["chunk_index"],
                        text_content=chunk_data["text_content"],
                        allowed_groups=chunk_data["allowed_groups"]
                    )
                    db.add(db_chunk)
                    db.flush() # Populate chunk ID within uncommitted transaction

                    qdrant_sparse = self.get_sparse_vector(sparse_vecs[idx])
                    points.append(
                        rest.PointStruct(
                            id=db_chunk.id,
                            vector={
                                "": dense_vecs[idx].tolist(),
                                "text-sparse": qdrant_sparse
                            },
                            payload={
                                "chunk_id": db_chunk.id,
                                "document_id": doc.id,
                                "workspace_id": workspace_id,
                                "filename": filename,
                                "source_type": source_type,
                                "is_active": True,
                                "text": chunk_data["text_content"],
                                "allowed_groups": chunk_data["allowed_groups"]
                            }
                        )
                    )

                # Upsert points into Qdrant before committing Postgres
                if points:
                    require_qdrant(qdrant_client).upsert(
                        collection_name=COLLECTION_NAME,
                        points=points
                    )
                    upserted_to_qdrant = True
                    logger.info(f"Successfully ingested {len(points)} chunks into Postgres and Qdrant.")

                # Tombstone prior Qdrant chunks and evict stale semantic cache entries
                if prior_active_ids:
                    require_qdrant(qdrant_client).set_payload(
                        collection_name=COLLECTION_NAME,
                        payload={"is_active": False},
                        points=rest.FilterSelector(
                            filter=rest.Filter(
                                must=[
                                    rest.FieldCondition(
                                        key="document_id",
                                        match=rest.MatchAny(any=prior_active_ids),
                                    )
                                ]
                            )
                        ),
                    )
                    if redis_client:
                        try:
                            cache_keys = list(redis_client.scan_iter("cache:*"))
                            if cache_keys:
                                redis_client.delete(*cache_keys)
                        except Exception as cache_err:
                            logger.warning(f"Failed to evict semantic cache on document update: {cache_err}")

                db.commit() # Single atomic commit after Qdrant writes succeed
            except Exception:
                db.rollback()
                if upserted_to_qdrant and doc.id is not None:
                    try:
                        require_qdrant(qdrant_client).delete(
                            collection_name=COLLECTION_NAME,
                            points_selector=rest.FilterSelector(
                                filter=rest.Filter(
                                    must=[
                                        rest.FieldCondition(
                                            key="document_id",
                                            match=rest.MatchValue(value=doc.id),
                                        )
                                    ]
                                )
                            ),
                        )
                    except Exception as comp_err:
                        logger.error(f"Compensation delete in Qdrant failed for doc {doc.id}: {comp_err}")
                raise

            if lsh:
                # Evict prior version LSH keys and insert current active version keys
                for old_key in prior_lsh_keys:
                    try:
                        if old_key in lsh:
                            lsh.remove(old_key)
                    except Exception as lsh_err:
                        logger.warning(f"Could not evict LSH key {old_key}: {lsh_err}")
                for chunk, m in pending_lsh:
                    new_key = lsh_key(workspace_id, source_type, filename, new_version, chunk["chunk_index"])
                    try:
                        if new_key not in lsh:
                            lsh.insert(new_key, m)
                    except Exception as lsh_err:
                        logger.warning(f"Could not insert LSH key {new_key}: {lsh_err}")
        finally:
            if is_temp and os.path.exists(actual_filepath):
                try:
                    os.remove(actual_filepath)
                except Exception as e:
                    logger.warning(f"Could not remove temp file {actual_filepath}: {e}")

    def run_ingestion(self, data_dir: str):
        db = SessionLocal()
        try:
            init_dbs()

            # Subdirectories map to source types
            source_mapping = {
                "confluence": "confluence",
                "slack": "slack",
                "excel": "excel",
                "pdfs": "pdf"
            }

            for folder_name, source_type in source_mapping.items():
                folder_path = os.path.join(data_dir, folder_name)
                if not os.path.exists(folder_path):
                    continue

                for root, _, files in os.walk(folder_path):
                    for file in files:
                        filepath = os.path.join(root, file)
                        # Skip temporary files
                        if file.startswith("~$") or file.startswith("temp_"):
                            continue
                        seed_groups = SEED_FILE_ACLS.get(file, SEED_SOURCE_DEFAULT_ACLS[source_type])
                        self.ingest_file(db, filepath, source_type, allowed_groups=seed_groups)
        finally:
            db.close()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    # If run directly, ingest the seed data
    PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
    SEED_DATA_DIR = os.path.join(PROJECT_ROOT, 'data', 'seed')
    pipeline = IngestionPipeline()
    pipeline.run_ingestion(SEED_DATA_DIR)
