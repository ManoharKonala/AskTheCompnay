import logging
from typing import Any

try:
    from FlagEmbedding import FlagReranker
except ImportError:
    FlagReranker = None
import redis
from qdrant_client.http import models as rest

from config import Config
from src.db.connection import COLLECTION_NAME, qdrant_client, require_qdrant
from src.db.models import DEFAULT_WORKSPACE_ID
from src.ingestion.pipeline import IngestionPipeline
from src.observability import observe, tracing_client

logger = logging.getLogger(__name__)

# Question and chunk together; the library's default (512) could cut off the end of a full chunk.
RERANK_MAX_TOKENS = min(8192, max(1024, 2 * Config.CHUNK_TOKENS))
# How many of the best sections the model reads in full. The other results stay as short chunks.
FULL_SECTIONS = 3

def build_acl_filter(user_groups: list[str], workspace_id: int) -> rest.Filter:
    """Qdrant filter: same workspace, groups intersecting the caller's (plus Public), active versions."""
    allowed_list = sorted(set(user_groups) | {"Public"})
    return rest.Filter(
        must=[
            rest.FieldCondition(key="workspace_id", match=rest.MatchValue(value=workspace_id)),
            rest.FieldCondition(key="allowed_groups", match=rest.MatchAny(any=allowed_list)),
            rest.FieldCondition(key="is_active", match=rest.MatchValue(value=True)),
        ]
    )


# Words that can differ between two questions without changing the answer.
FILLER_WORDS = {"a", "an", "the", "of", "for", "in", "our", "is", "are", "what", "which", "please"}


def question_words(text: str) -> list[str]:
    """The words of a question that decide its answer, in order."""
    words = (word.strip("?!.,;:\"'()[]").removesuffix("'s") for word in text.lower().replace("\u2019", "'").split())
    return [word for word in words if word and word not in FILLER_WORDS]


def can_reuse_answer(question: str, cached_question: str, distance: float) -> bool:
    """True when a cached answer also fits this question.

    Distance alone cannot decide: BGE-M3 puts "paid leave" and "unpaid leave" closer together (0.03) than
    two wordings of one question (0.04). So the words that carry meaning must also be the same.
    """
    return (
        distance < Config.SEMANTIC_CACHE_MAX_DISTANCE
        and question_words(question) == question_words(cached_question)
    )


def chunk_body(text: str) -> str:
    """The text below a chunk's first line, which names its document."""
    return " ".join(text.partition("\n\n")[2].split()) or text


def drop_repeats(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keeps the first of several identical chunks, for example from two copies of a file.

    Only exact copies count: near-identical policies (Berlin 30 days, Pune 18 days) are different answers. It is
    done here, after the permission filter, so one user's restricted copy never hides another user's public one.
    """
    seen: set[str] = set()
    kept = []
    for chunk in chunks:
        # The heading path is part of the meaning: "18 days" under India is not "18 days" under Germany.
        key = f"{chunk['text'].partition(chr(10))[0].partition(' > ')[2]}|{chunk_body(chunk['text'])}"
        if key not in seen:
            seen.add(key)
            kept.append(chunk)
    return kept


def read_sections(chunks: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The best `limit` results, where the top ones show their whole section instead of the matching chunk."""
    results: list[dict[str, Any]] = []
    sections: set[tuple[Any, str]] = set()
    for chunk in chunks:
        section = chunk.pop("section_text", None)
        if section:
            if (chunk["document_id"], section) in sections:
                continue  # the model already reads this chunk as part of its section
            if len(sections) < FULL_SECTIONS:
                sections.add((chunk["document_id"], section))
                chunk["text"] = section
        results.append(chunk)
        if len(results) == limit:
            break
    return results


class SearchService:
    def __init__(self, pipeline: IngestionPipeline | None = None, llm_service=None):
        if pipeline:
            self.pipeline = pipeline
        else:
            self.pipeline = IngestionPipeline()

        # Accept injected LLMService to avoid creating a new one per search() call
        self._llm_service = llm_service

        self.reranker = None
        if FlagReranker:
            try:
                logger.info("Initializing BGE-Reranker model...")
                self.reranker = FlagReranker('BAAI/bge-reranker-v2-m3', use_fp16=False, max_length=RERANK_MAX_TOKENS)
            except Exception as e:
                logger.warning(f"Could not load FlagReranker: {e}")

        self.redis_connected = False
        self.redisvl_index = None
        self.redis_client = None

        try:
            self.redis_client = redis.Redis.from_url(Config.REDIS_URL, decode_responses=False)
            self.redis_connected = True
            logger.info("Connected to Redis for semantic caching.")

            from redisvl.index import SearchIndex
            from redisvl.query import VectorQuery
            from redisvl.schema import IndexSchema

            schema = IndexSchema.from_dict({
                "index": {
                    "name": "semantic_cache",
                    "prefix": "cache",
                    "storage_type": "hash"
                },
                "fields": [
                    {"name": "query_text", "type": "text"},
                    {"name": "response_text", "type": "text"},
                    {"name": "allowed_groups", "type": "tag"},
                    {"name": "workspace_id", "type": "tag"},
                    {
                        "name": "query_vector",
                        "type": "vector",
                        "attrs": {
                            "dims": 1024,
                            "distance_metric": "cosine",
                            "algorithm": "flat",
                            "datatype": "float32"
                        }
                    }
                ]
            })

            self.redisvl_index = SearchIndex(schema, self.redis_client)
            self.redisvl_index.create(overwrite=False)
            self.VectorQuery = VectorQuery
        except Exception as e:
            logger.error(f"Failed to connect to Redis/RedisVL: {e}")

    def semantic_cache_lookup(
        self, query_text: str, user_groups: list[str], workspace_id: int = DEFAULT_WORKSPACE_ID
    ) -> str | None:
        if not self.redisvl_index:
            return None
        try:
            # 1. Embed query for similarity search
            embeddings = self.pipeline.model.encode(
                [query_text],
                return_dense=True,
                return_sparse=False,
                return_colbert_vecs=False
            )
            raw_dense = embeddings['dense_vecs'][0]
            dense_vector = raw_dense.tolist() if hasattr(raw_dense, 'tolist') else raw_dense

            # 2. RedisVL Vector Query (fetch multiple candidates to avoid ACL shadowing)
            query = self.VectorQuery(
                vector=dense_vector,
                vector_field_name="query_vector",
                return_fields=["query_text", "response_text", "allowed_groups", "workspace_id", "vector_distance"],
                num_results=20,
                dialect=2
            )

            results = self.redisvl_index.query(query)
            if not results:
                return None

            effective_user_groups = set(user_groups or []) | {"Public"}

            for candidate in results:
                distance = float(candidate.get("vector_distance", 1.0))
                if not can_reuse_answer(query_text, candidate.get("query_text") or "", distance):
                    continue
                # Never serve an answer cached for another workspace (or for no workspace).
                if str(candidate.get("workspace_id", "")) != str(workspace_id):
                    continue

                allowed_groups_str = candidate.get("allowed_groups", "")
                required_groups = [g.strip() for g in allowed_groups_str.split(",") if g.strip()]
                if not required_groups:
                    continue

                # User must be authorized for ALL groups associated with the cached answer
                if set(required_groups).issubset(effective_user_groups):
                    logger.info(f"Semantic cache hit! (distance: {distance})")
                    return candidate.get("response_text")
        except Exception as e:
            logger.error(f"Semantic Cache lookup failed: {e}")
        return None

    def semantic_cache_set(
        self,
        query_text: str,
        response_text: str,
        allowed_groups: list[str],
        workspace_id: int = DEFAULT_WORKSPACE_ID,
    ):
        if not self.redisvl_index or not self.redis_client:
            return
        if not response_text or not allowed_groups:
            return
        cleaned_groups = sorted({g.strip() for g in allowed_groups if g and g.strip()})
        if not cleaned_groups:
            return
        try:
            import uuid

            import numpy as np

            embeddings = self.pipeline.model.encode(
                [query_text],
                return_dense=True,
                return_sparse=False,
                return_colbert_vecs=False
            )
            raw_dense = embeddings['dense_vecs'][0]
            dense_vector = raw_dense.tolist() if hasattr(raw_dense, 'tolist') else raw_dense

            record = {
                "query_text": query_text,
                "response_text": response_text,
                "allowed_groups": ",".join(cleaned_groups),
                "workspace_id": str(workspace_id),
            }
            # RedisVL requires vector field to be raw bytes if not using loaded pandas df
            # but load() handles it.
            # Convert vector to numpy float32 bytes for Redis hash storage
            record["query_vector"] = np.array(dense_vector, dtype=np.float32).tobytes()

            key = f"cache:{uuid.uuid4()}"
            self.redis_client.hset(key, mapping=record)
            # Expire after 1 hour
            self.redis_client.expire(key, 3600)
            logger.info("Response semantically cached in Redis.")
        except Exception as e:
            logger.error(f"Failed to write to cache: {e}")

    @observe(as_type="span")
    def search(
        self,
        query_text: str,
        user_groups: list[str],
        limit: int = 5,
        workspace_id: int = DEFAULT_WORKSPACE_ID,
    ) -> list[dict[str, Any]]:
        tracing_client().update_current_span(
            input={"query": query_text, "user_groups": user_groups, "limit": limit, "workspace_id": workspace_id}
        )
        # HyDE: Generate hypothetical answer
        # Use injected LLMService; lazy-init as fallback
        if self._llm_service is None:
            from src.retrieval.llm import LLMService
            self._llm_service = LLMService()
        hyde_answer = self._llm_service.generate_hyde(query_text)

        # Combine query + hyde_answer for embedding
        combined_text = f"{query_text}\n{hyde_answer}"

        # 1. Generate dense and sparse embeddings for the COMBINED text
        embeddings = self.pipeline.model.encode(
            [combined_text],
            return_dense=True,
            return_sparse=True,
            return_colbert_vecs=False
        )

        raw_dense = embeddings['dense_vecs'][0]
        dense_vector = raw_dense.tolist() if hasattr(raw_dense, 'tolist') else raw_dense
        sparse_weights = embeddings['lexical_weights'][0]
        qdrant_sparse = self.pipeline.get_sparse_vector(sparse_weights)

        # Build SparseVector for Qdrant prefetch query
        sparse_query = rest.SparseVector(
            indices=qdrant_sparse.indices,
            values=qdrant_sparse.values
        )

        # 2. Access control: caller's workspace, allowed groups, active document version only
        acl_filter = build_acl_filter(user_groups, workspace_id)

        # 3. Perform Hybrid Search in Qdrant (Dense + Sparse with RRF)
        # We retrieve twice the limit to allow the reranker to work on a larger pool
        prefetch_limit = max(20, limit * 2)

        try:
            response = require_qdrant(qdrant_client).query_points(
                collection_name=COLLECTION_NAME,
                # The filter is also set on each half, so that permissions never depend on how fusion applies it.
                prefetch=[
                    rest.Prefetch(
                        query=dense_vector,
                        filter=acl_filter,
                        limit=prefetch_limit
                    ),
                    rest.Prefetch(
                        query=sparse_query,
                        using="text-sparse",
                        filter=acl_filter,
                        limit=prefetch_limit
                    )
                ],
                query=rest.FusionQuery(fusion=rest.Fusion.RRF),
                query_filter=acl_filter,
                limit=prefetch_limit
            )

            retrieved_chunks = []
            for point in response.points:
                payload = point.payload or {}
                retrieved_chunks.append({
                    "id": point.id,
                    "text": payload["text"],
                    "filename": payload["filename"],
                    "source_type": payload["source_type"],
                    "allowed_groups": payload["allowed_groups"],
                    "document_id": payload.get("document_id"),
                    "section_text": payload.get("section_text"),
                })
            retrieved_chunks = drop_repeats(retrieved_chunks)
        except Exception as e:
            logger.error(f"Qdrant search failed: {e}")
            return []

        if not retrieved_chunks:
            return []

        # 4. Re-rank the retrieved chunks using BGE-Reranker if available (fail closed if absent/broken)
        reranked_ok = False
        if self.reranker:
            try:
                pairs = [[query_text, chunk["text"]] for chunk in retrieved_chunks]
                rerank_scores = self.reranker.compute_score(pairs)

                # If compute_score returns a single float instead of a list (for single pair), wrap it
                if isinstance(rerank_scores, float):
                    rerank_scores = [rerank_scores]

                # Add rerank scores to chunks and sort
                for idx, score in enumerate(rerank_scores):
                    retrieved_chunks[idx]["rerank_score"] = float(score)
                    retrieved_chunks[idx]["reranked"] = True

                # Sort chunks by rerank score descending
                retrieved_chunks.sort(key=lambda x: x.get("rerank_score", -100.0), reverse=True)
                reranked_ok = True
            except Exception as e:
                logger.warning(f"Reranking computation failed; failing confidence gate closed: {e}")

        if not reranked_ok:
            for chunk in retrieved_chunks:
                chunk["rerank_score"] = None
                chunk["reranked"] = False

        return read_sections(retrieved_chunks, limit)
