import secrets

from src.retrieval.search import SearchService


def test_acl_filter_building(mocker):
    # Mock the heavy pipeline and reranker inside SearchService
    mock_pipeline = mocker.MagicMock()
    mock_pipeline.model.encode.return_value = {
        'dense_vecs': [[0.1, 0.2]],
        'lexical_weights': [{"foo": 0.5}]
    }

    # We mock SearchService's initialization of BGE-Reranker and Redis
    mocker.patch("src.retrieval.search.FlagReranker")
    mocker.patch("redis.Redis.from_url")

    mock_qdrant = mocker.MagicMock()
    mock_qdrant.query_points.return_value.points = []
    mocker.patch("src.retrieval.search.qdrant_client", mock_qdrant)

    # We mock the HyDE LLM call
    mock_llm = mocker.patch("src.retrieval.llm.LLMService")
    mock_llm.return_value.generate_hyde.return_value = "hyde answer"

    service = SearchService(pipeline=mock_pipeline)

    # Run search for a user with HR group
    service.search("test query", ["HR"])

    # Check that qdrant_client.query_points was called
    assert mock_qdrant.query_points.called

    # Inspect the acl_filter that was passed to query_points
    call_kwargs = mock_qdrant.query_points.call_args.kwargs
    query_filter = call_kwargs.get("query_filter")

    assert query_filter is not None
    # The filter must scope to the workspace and to the caller's groups
    conditions = {c.key: c for c in query_filter.must}
    assert conditions["workspace_id"].match.value == 1
    condition = conditions["allowed_groups"]

    # The any values should contain "Public" and "HR"
    assert "Public" in condition.match.any
    assert "HR" in condition.match.any
    assert "Management" not in condition.match.any

def test_semantic_cache_logic(mocker):
    mocker.patch("src.retrieval.search.FlagReranker")
    mocker.patch("redis.Redis.from_url")

    mock_pipeline = mocker.MagicMock()
    mock_pipeline.model.encode.return_value = {
        'dense_vecs': [[0.1, 0.2]],
        'lexical_weights': [{"foo": 0.5}]
    }

    service = SearchService(pipeline=mock_pipeline)
    service.redisvl_index = mocker.MagicMock()
    service.VectorQuery = mocker.MagicMock()

    # Mock cache hit derived from HR + Public chunks (user must satisfy ALL groups)
    service.redisvl_index.query.return_value = [{
        "query_text": "query",
        "response_text": "cached response",
        "allowed_groups": "HR,Public",
        "workspace_id": "1",  # entries are cached per workspace
        "vector_distance": 0.05  # Below SEMANTIC_CACHE_MAX_DISTANCE
    }]

    # If user has HR (which implicitly includes Public), it may hit
    res = service.semantic_cache_lookup("query", ["HR"])
    assert res == "cached response"

    # If user has only Engineering, it MUST NOT hit (response used HR chunks)
    res_eng = service.semantic_cache_lookup("query", ["Engineering"])
    assert res_eng is None

    # Multi-group answer (HR + Engineering): Engineering-only user MUST NOT hit
    service.redisvl_index.query.return_value = [{
        "query_text": "query",
        "response_text": "multi-group secret",
        "allowed_groups": "HR,Engineering",
        "workspace_id": "1",  # entries are cached per workspace
        "vector_distance": 0.05
    }]
    assert service.semantic_cache_lookup("query", ["Engineering"]) is None
    assert service.semantic_cache_lookup("query", ["HR", "Engineering"]) == "multi-group secret"

    # Empty allowed_groups MUST NOT bypass ACLs
    service.redisvl_index.query.return_value = [{
        "query_text": "query",
        "response_text": "untagged response",
        "allowed_groups": "",
        "workspace_id": "1",  # entries are cached per workspace
        "vector_distance": 0.05
    }]
    assert service.semantic_cache_lookup("query", ["Public"]) is None

    # Now simulate a cache entry restricted only to 'Management'
    service.redisvl_index.query.return_value = [{
        "query_text": "query",
        "response_text": "secret cached response",
        "allowed_groups": "Management",
        "workspace_id": "1",  # entries are cached per workspace
        "vector_distance": 0.05
    }]

    # HR user cannot see Management cache
    assert service.semantic_cache_lookup("query", ["HR"]) is None

    # Management user can see it
    assert service.semantic_cache_lookup("query", ["Management"]) == "secret cached response"

    # Shadowing test: closer Management entry must not shadow a valid Public entry
    service.redisvl_index.query.return_value = [
        {
            "query_text": "query",
            "response_text": "management secret",
            "allowed_groups": "Management",
            "workspace_id": "1",  # entries are cached per workspace
            "vector_distance": 0.05,
        },
        {
            "query_text": "query",
            "response_text": "public answer",
            "allowed_groups": "Public",
            "workspace_id": "1",  # entries are cached per workspace
            "vector_distance": 0.055,
        },
    ]
    assert service.semantic_cache_lookup("query", ["Public"]) == "public answer"
    assert service.VectorQuery.call_args.kwargs.get("num_results", 1) > 1

    # Refused/empty allowed_groups must never be cached
    service.redis_client = mocker.MagicMock()
    service.semantic_cache_set("query", "answer", [])
    assert not service.redis_client.hset.called


def test_f008_active_version_filter_and_tombstone(tmp_path, mocker, monkeypatch):
    from unittest.mock import MagicMock

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import src.ingestion.pipeline as pipe_mod
    from src.db.models import Base, Document

    # 1. Verify SearchService filters Qdrant queries to is_active=True
    mocker.patch("src.retrieval.search.FlagReranker")
    mocker.patch("redis.Redis.from_url")
    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = []
    mocker.patch("src.retrieval.search.qdrant_client", mock_qdrant)
    mock_llm = mocker.patch("src.retrieval.llm.LLMService")
    mock_llm.return_value.generate_hyde.return_value = "hyde"

    mock_pipeline = MagicMock()
    mock_pipeline.model.encode.return_value = {
        "dense_vecs": [[0.1, 0.2]],
        "lexical_weights": [{"policy": 0.5}],
    }
    service = SearchService(pipeline=mock_pipeline)
    service.search("policy", ["HR"])

    query_filter = mock_qdrant.query_points.call_args.kwargs["query_filter"]
    is_active_conds = [c for c in query_filter.must if c.key == "is_active"]
    assert len(is_active_conds) == 1
    assert is_active_conds[0].match.value is True

    # 2. Verify IngestionPipeline tombstones prior Qdrant points and evicts cache
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSession()

    ingest_qdrant = MagicMock()
    monkeypatch.setattr(pipe_mod, "qdrant_client", ingest_qdrant)
    monkeypatch.setattr(pipe_mod, "lsh", None)
    mock_redis = MagicMock()
    mock_redis.scan_iter.return_value = [b"cache:old-1", b"cache:old-2"]
    monkeypatch.setattr(pipe_mod, "redis_client", mock_redis)

    pipeline = pipe_mod.IngestionPipeline.__new__(pipe_mod.IngestionPipeline)
    pipeline.model = MagicMock()
    pipeline.model.encode.return_value = {
        "dense_vecs": [MagicMock(tolist=lambda: [0.1, 0.2])],
        "lexical_weights": [{"alpha": 0.8}],
    }
    fake_parser = MagicMock()
    pipeline.parsers = {"confluence": fake_parser}

    sample_file = tmp_path / "handbook.md"
    sample_file.write_text("v1", encoding="utf-8")

    try:
        fake_parser.parse.return_value = [
            {"chunk_index": 0, "text_content": "Version 1 rules", "allowed_groups": ["HR"]}
        ]
        pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])

        v1_points = ingest_qdrant.upsert.call_args.kwargs["points"]
        assert v1_points[0].payload["is_active"] is True

        fake_parser.parse.return_value = [
            {"chunk_index": 0, "text_content": "Version 2 updated rules", "allowed_groups": ["HR"]}
        ]
        pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])

        docs = db.query(Document).order_by(Document.version.asc()).all()
        assert len(docs) == 2
        assert docs[0].is_active == 0
        assert docs[1].is_active == 1

        assert ingest_qdrant.set_payload.called
        sp_kwargs = ingest_qdrant.set_payload.call_args.kwargs
        assert sp_kwargs["payload"] == {"is_active": False}
        assert mock_redis.delete.called
    finally:
        db.close()


def test_f009_lsh_redis_url_parsing_and_version_reupload(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from datasketch import MinHashLSH
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import src.ingestion.pipeline as pipe_mod
    from src.db.models import Base, Document

    password = secrets.token_urlsafe(12)  # generated so no credential-shaped URL is committed
    cfg = pipe_mod.build_lsh_redis_config(f"rediss://svc:{password}@redis.internal:6380/4")
    assert cfg == {
        "host": "redis.internal",
        "port": 6380,
        "db": 4,
        "password": password,
        "username": "svc",
        "ssl": True,
    }

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSession()

    inmem_lsh = MinHashLSH(threshold=0.9, num_perm=128)
    ingest_qdrant = MagicMock()
    monkeypatch.setattr(pipe_mod, "qdrant_client", ingest_qdrant)
    monkeypatch.setattr(pipe_mod, "lsh", inmem_lsh)
    monkeypatch.setattr(pipe_mod, "redis_client", None)

    pipeline = pipe_mod.IngestionPipeline.__new__(pipe_mod.IngestionPipeline)
    pipeline.model = MagicMock()
    pipeline.model.encode.return_value = {
        "dense_vecs": [MagicMock(tolist=lambda: [0.1, 0.2])],
        "lexical_weights": [{"alpha": 0.8}],
    }
    fake_parser = MagicMock()
    pipeline.parsers = {"confluence": fake_parser}

    sample_file = tmp_path / "policy.md"
    sample_file.write_text("v1", encoding="utf-8")
    same_text = "All employees receive twenty paid days of annual leave each calendar year."

    try:
        fake_parser.parse.return_value = [
            {"chunk_index": 0, "text_content": same_text, "allowed_groups": ["HR"]}
        ]
        pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])
        assert "ws1|confluence:policy.md:v1:0" in inmem_lsh

        # Re-uploading identical/similar content as a new version MUST succeed without collision
        pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])
        docs = db.query(Document).order_by(Document.version.asc()).all()
        assert len(docs) == 2
        assert docs[1].is_active == 1
        assert "ws1|confluence:policy.md:v1:0" not in inmem_lsh
        assert "ws1|confluence:policy.md:v2:0" in inmem_lsh

        # Uploading a DIFFERENT file with identical content MUST still be deduplicated
        dup_file = tmp_path / "policy_copy.md"
        dup_file.write_text("dup", encoding="utf-8")
        pipeline.ingest_file(db, str(dup_file), "confluence", allowed_groups=["HR"])
        assert db.query(Document).filter(Document.filename == "policy_copy.md").count() == 0
    finally:
        db.close()


def test_f010_sparse_vector_aggregates_hash_collisions(monkeypatch):
    from src.ingestion.pipeline import IngestionPipeline

    pipeline = IngestionPipeline.__new__(IngestionPipeline)
    monkeypatch.setattr(pipeline, "hash_token", lambda tok: 42 if tok in ("tok_a", "tok_b") else 7)
    vec = pipeline.get_sparse_vector({"tok_a": 0.3, "tok_b": 0.8, "tok_c": 0.5})
    assert vec.indices == [7, 42]
    assert vec.values == [0.5, 0.8]
    assert len(vec.indices) == len(set(vec.indices))


def test_f018_search_marks_unreranked_chunks_failed_closed(mocker):
    from unittest.mock import MagicMock

    mocker.patch("src.retrieval.search.FlagReranker", side_effect=RuntimeError("no reranker"))
    mocker.patch("redis.Redis.from_url")
    mock_qdrant = MagicMock()
    point = MagicMock()
    point.id = 1
    point.payload = {
        "text": "Policy body",
        "filename": "policy.md",
        "source_type": "confluence",
        "allowed_groups": ["Public"],
    }
    mock_qdrant.query_points.return_value.points = [point]
    mocker.patch("src.retrieval.search.qdrant_client", mock_qdrant)
    mock_llm = mocker.patch("src.retrieval.llm.LLMService")
    mock_llm.return_value.generate_hyde.return_value = "hyde"

    mock_pipeline = MagicMock()
    mock_pipeline.model.encode.return_value = {
        "dense_vecs": [[0.1, 0.2]],
        "lexical_weights": [{"policy": 0.5}],
    }
    service = SearchService(pipeline=mock_pipeline)
    results = service.search("policy", ["Public"])
    assert len(results) == 1
    assert results[0]["reranked"] is False
    assert results[0]["rerank_score"] is None


def test_f023_qdrant_failure_rolls_back_db_and_compensates(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import src.ingestion.pipeline as pipe_mod
    from src.db.models import Base, Document, DocumentChunk

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSession()

    ingest_qdrant = MagicMock()
    monkeypatch.setattr(pipe_mod, "qdrant_client", ingest_qdrant)
    monkeypatch.setattr(pipe_mod, "lsh", None)
    monkeypatch.setattr(pipe_mod, "redis_client", None)

    pipeline = pipe_mod.IngestionPipeline.__new__(pipe_mod.IngestionPipeline)
    pipeline.model = MagicMock()
    pipeline.model.encode.return_value = {
        "dense_vecs": [MagicMock(tolist=lambda: [0.1, 0.2])],
        "lexical_weights": [{"alpha": 0.8}],
    }
    fake_parser = MagicMock()
    pipeline.parsers = {"confluence": fake_parser}

    sample_file = tmp_path / "handbook.md"
    sample_file.write_text("v1", encoding="utf-8")

    try:
        # First ingestion succeeds -> v1 active
        fake_parser.parse.return_value = [
            {"chunk_index": 0, "text_content": "v1 body", "allowed_groups": ["HR"]}
        ]
        pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])

        # Second ingestion fails during Qdrant upsert -> Postgres rolls back cleanly
        ingest_qdrant.upsert.side_effect = RuntimeError("qdrant connection lost")
        fake_parser.parse.return_value = [
            {"chunk_index": 0, "text_content": "v2 body", "allowed_groups": ["HR"]}
        ]
        with pytest.raises(RuntimeError, match="qdrant connection lost"):
            pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])

        docs = db.query(Document).all()
        assert len(docs) == 1
        assert docs[0].version == 1
        assert docs[0].is_active == 1
        assert db.query(DocumentChunk).count() == 1

        # If set_payload fails after upsert succeeded -> compensation delete runs & Postgres rolls back
        ingest_qdrant.upsert.side_effect = None
        ingest_qdrant.set_payload.side_effect = RuntimeError("qdrant tombstone failed")
        with pytest.raises(RuntimeError, match="qdrant tombstone failed"):
            pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])

        assert ingest_qdrant.delete.called
        assert db.query(Document).count() == 1
        assert db.query(Document).first().is_active == 1
    finally:
        db.close()


def test_f021_configurable_embedding_batch_size(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import src.ingestion.pipeline as pipe_mod
    from config import Config
    from src.db.models import Base

    assert Config.EMBEDDING_BATCH_SIZE >= 16

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSession()

    monkeypatch.setattr(Config, "EMBEDDING_BATCH_SIZE", 24)
    monkeypatch.setattr(pipe_mod, "qdrant_client", MagicMock())
    monkeypatch.setattr(pipe_mod, "lsh", None)
    monkeypatch.setattr(pipe_mod, "redis_client", None)

    pipeline = pipe_mod.IngestionPipeline.__new__(pipe_mod.IngestionPipeline)
    pipeline.model = MagicMock()
    pipeline.model.encode.return_value = {
        "dense_vecs": [MagicMock(tolist=lambda: [0.1, 0.2])],
        "lexical_weights": [{"alpha": 0.8}],
    }
    fake_parser = MagicMock()
    fake_parser.parse.return_value = [
        {"chunk_index": 0, "text_content": "batched chunk", "allowed_groups": ["HR"]}
    ]
    pipeline.parsers = {"confluence": fake_parser}

    sample_file = tmp_path / "batch.md"
    sample_file.write_text("x", encoding="utf-8")
    try:
        pipeline.ingest_file(db, str(sample_file), "confluence", allowed_groups=["HR"])
        assert pipeline.model.encode.call_args.kwargs["batch_size"] == 24
    finally:
        db.close()
