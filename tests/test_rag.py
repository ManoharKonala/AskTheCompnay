import os
import pytest
from src.ingestion.parsers import ConfluenceParser, SlackParser, BaseParser
from src.auth.jwt import get_password_hash, verify_password, create_access_token, decode_access_token

def test_confluence_parser(project_root):
    parser = ConfluenceParser()
    filepath = os.path.join(project_root, "data", "seed", "confluence", "sample_policy.md")

    assert os.path.exists(filepath), "Sample policy file not found"

    # Explicit ACLs are the only source of truth; in-file Allowed Groups headers must be ignored
    chunks = parser.parse(filepath, allowed_groups=["Engineering"])
    assert len(chunks) > 0, "Parser should return at least one chunk"
    for chunk in chunks:
        assert chunk["allowed_groups"] == ["Engineering"]


def test_slack_parser(project_root):
    parser = SlackParser()
    filepath = os.path.join(project_root, "data", "seed", "slack", "slack_export.json")

    assert os.path.exists(filepath), "Slack export file not found"

    chunks = parser.parse(filepath, allowed_groups=["Public"])
    assert len(chunks) == 1, "Should reconstruct 1 thread from the sample data"

    chunk = chunks[0]
    assert "U12345" in chunk["text_content"], "Should contain U12345 message"
    assert "U67890" in chunk["text_content"], "Should contain U67890 message"
    assert chunk["allowed_groups"] == ["Public"]


def test_acl_validation_rejects_empty_and_unknown_groups(project_root):
    from src.ingestion.parsers import ExcelCSVParser, validate_allowed_groups

    with pytest.raises(ValueError):
        validate_allowed_groups(None)
    with pytest.raises(ValueError):
        validate_allowed_groups([])
    with pytest.raises(ValueError):
        validate_allowed_groups(["SuperSecretUnknownGroup"])

    # Filename heuristics ('salary') must be ignored; explicit allowed_groups governs
    excel_parser = ExcelCSVParser()
    csv_path = os.path.join(project_root, "data", "seed", "excel", "employee_salary_bands.csv")
    chunks = excel_parser.parse(csv_path, allowed_groups=["Engineering"])
    assert len(chunks) > 0
    for chunk in chunks:
        assert chunk["allowed_groups"] == ["Engineering"]

def test_jwt_auth():
    password = "secure_password_123"
    hashed = get_password_hash(password)
    
    assert verify_password(password, hashed), "Password verification failed"
    assert not verify_password("wrong_password", hashed), "Incorrect password verified successfully"
    
    data = {"sub": "john_doe", "groups": ["HR"]}
    token = create_access_token(data)
    
    decoded = decode_access_token(token)
    assert decoded.get("sub") == "john_doe", "Sub mismatch"
    assert decoded.get("groups") == ["HR"], "Groups mismatch"


def test_presidio_redacts_pii_and_fails_closed(monkeypatch):
    parser = BaseParser()
    redacted = parser.redact_pii("Contact alice@example.com or 555-123-4567.")
    assert "alice@example.com" not in redacted
    assert "555-123-4567" not in redacted

    # Redaction error must abort chunk (raise), never return raw PII
    def _boom(*args, **kwargs):
        raise RuntimeError("presidio crash")

    monkeypatch.setattr(parser.analyzer, "analyze", _boom)
    with pytest.raises(RuntimeError):
        parser.redact_pii("SSN 123-45-6789")


def test_presidio_refuses_start_when_model_missing(mocker):
    from src.ingestion.parsers import init_presidio
    from src.celery_app import init_worker_pipeline

    with pytest.raises(RuntimeError):
        init_presidio(model_name="nonexistent_spacy_model_xyz", force_reload=True)

    mocker.patch("src.ingestion.pipeline.init_presidio", side_effect=RuntimeError("missing model"))
    with pytest.raises(RuntimeError):
        init_worker_pipeline()


def test_f015_streamlit_escapes_script_payload():
    from src.app import render_answer_card_html, render_chunk_card_html

    ans_html = render_answer_card_html("<script>alert('xss')</script>Answer")
    assert "<script>" not in ans_html
    assert "&lt;script&gt;" in ans_html

    chunk_html = render_chunk_card_html(
        {
            "source_type": "pdf<script>",
            "filename": "<img src=x onerror=alert(1)>.pdf",
            "rerank_score": 0.9,
            "allowed_groups": ["<b>HR</b>"],
            "text": "Hello <script>steal()</script>",
        }
    )
    assert "<script>" not in chunk_html
    assert "<img " not in chunk_html
    assert "<b>HR</b>" not in chunk_html
    assert "&lt;script&gt;" in chunk_html
    assert "&lt;img " in chunk_html


def test_f007_corrupt_file_raises_and_writes_dlq(tmp_path, monkeypatch):
    from unittest.mock import MagicMock, patch
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from src.db.models import Base, FailedIngestion
    from src.ingestion.parsers import PDFParser
    from src.ingestion.pipeline import IngestionPipeline
    import src.celery_app as celery_mod

    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"%PDF-corrupt-garbage")
    pdf_parser = PDFParser()
    with patch("src.ingestion.parsers.partition", side_effect=RuntimeError("corrupt PDF stream")):
        with pytest.raises(RuntimeError, match="corrupt PDF stream"):
            pdf_parser.parse(str(corrupt_pdf), allowed_groups=["Engineering"])

    corrupt_json = tmp_path / "broken_slack.json"
    corrupt_json.write_text("{not valid json", encoding="utf-8")

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    fake_pipeline = IngestionPipeline.__new__(IngestionPipeline)
    fake_pipeline.model = MagicMock()
    from src.ingestion.parsers import SlackParser

    fake_pipeline.parsers = {"slack": SlackParser()}

    monkeypatch.setattr(celery_mod, "_pipeline", fake_pipeline)
    monkeypatch.setattr("src.db.connection.SessionLocal", TestingSession)
    celery_mod.celery_app.conf.task_always_eager = True
    celery_mod.celery_app.conf.task_eager_propagates = True

    res = celery_mod.ingest_file_task.apply(
        args=[str(corrupt_json), "slack", ["Engineering"]],
        retries=celery_mod.ingest_file_task.max_retries,
        throw=False,
    )
    assert res.failed(), "Expected Celery task to fail on corrupt file instead of succeeding"

    check_db = TestingSession()
    try:
        rows = check_db.query(FailedIngestion).all()
        assert len(rows) == 1
        assert rows[0].filepath == str(corrupt_json)
        assert rows[0].status == "FAILED"
        assert rows[0].allowed_groups == ["Engineering"]
    finally:
        check_db.close()
        celery_mod.celery_app.conf.task_always_eager = False
        celery_mod.celery_app.conf.task_eager_propagates = False


def test_f012_alembic_upgrade_head_creates_schema(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect
    import src.db.connection as db_conn

    db_path = tmp_path / "alembic_test.db"
    mig_engine = create_engine(f"sqlite:///{db_path}")
    monkeypatch.setattr(db_conn, "engine", mig_engine)
    try:
        db_conn.init_postgres()
        inspector = inspect(mig_engine)
        tables = set(inspector.get_table_names())
        assert {
            "users",
            "documents",
            "document_chunks",
            "audit_logs",
            "failed_ingestions",
            "alembic_version",
        }.issubset(tables)
    finally:
        mig_engine.dispose()
