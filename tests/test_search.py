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
    # The filter should be a rest.Filter with a must condition for "allowed_groups"
    condition = query_filter.must[0]
    assert condition.key == "allowed_groups"
    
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
        "response_text": "cached response",
        "allowed_groups": "HR,Public",
        "vector_distance": 0.1 # Below the 0.15 threshold
    }]
    
    # If user has HR (which implicitly includes Public), it may hit
    res = service.semantic_cache_lookup("query", ["HR"])
    assert res == "cached response"
    
    # If user has only Engineering, it MUST NOT hit (response used HR chunks)
    res_eng = service.semantic_cache_lookup("query", ["Engineering"])
    assert res_eng is None

    # Multi-group answer (HR + Engineering): Engineering-only user MUST NOT hit
    service.redisvl_index.query.return_value = [{
        "response_text": "multi-group secret",
        "allowed_groups": "HR,Engineering",
        "vector_distance": 0.1
    }]
    assert service.semantic_cache_lookup("query", ["Engineering"]) is None
    assert service.semantic_cache_lookup("query", ["HR", "Engineering"]) == "multi-group secret"

    # Empty allowed_groups MUST NOT bypass ACLs
    service.redisvl_index.query.return_value = [{
        "response_text": "untagged response",
        "allowed_groups": "",
        "vector_distance": 0.1
    }]
    assert service.semantic_cache_lookup("query", ["Public"]) is None
    
    # Now simulate a cache entry restricted only to 'Management'
    service.redisvl_index.query.return_value = [{
        "response_text": "secret cached response",
        "allowed_groups": "Management",
        "vector_distance": 0.1
    }]
    
    # HR user cannot see Management cache
    assert service.semantic_cache_lookup("query", ["HR"]) is None
    
    # Management user can see it
    assert service.semantic_cache_lookup("query", ["Management"]) == "secret cached response"

    # Shadowing test: closer Management entry must not shadow a valid Public entry
    service.redisvl_index.query.return_value = [
        {
            "response_text": "management secret",
            "allowed_groups": "Management",
            "vector_distance": 0.05,
        },
        {
            "response_text": "public answer",
            "allowed_groups": "Public",
            "vector_distance": 0.10,
        },
    ]
    assert service.semantic_cache_lookup("query", ["Public"]) == "public answer"
    assert service.VectorQuery.call_args.kwargs.get("num_results", 1) > 1

    # Refused/empty allowed_groups must never be cached
    service.redis_client = mocker.MagicMock()
    service.semantic_cache_set("query", "answer", [])
    assert not service.redis_client.hset.called
