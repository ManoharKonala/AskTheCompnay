import datetime
import logging

from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_init

from config import Config
from src.ingestion.parsers import DocumentConflictError, validate_allowed_groups

logger = logging.getLogger(__name__)

# Initialize Celery
# Note: we use redis for both broker and backend
celery_app = Celery(
    "askthecompany_tasks",
    broker=Config.REDIS_URL,
    backend=Config.REDIS_URL,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # Run by the celery-beat service in docker-compose.yml.
    beat_schedule={
        "purge-expired-audit-logs": {
            "task": "purge_expired_audit_logs",
            "schedule": crontab(hour=3, minute=15),
        },
    },
)

# Worker-level singleton: the heavy BGE-M3 model is loaded ONCE per worker
# process at boot time, not per task.
_pipeline = None

@worker_init.connect
def init_worker_pipeline(**kwargs):
    global _pipeline
    Config.validate_runtime_secrets()
    from src.ingestion.pipeline import IngestionPipeline
    logger.info("Loading IngestionPipeline (BGE-M3) for Celery worker...")
    _pipeline = IngestionPipeline()
    logger.info("IngestionPipeline ready.")

@celery_app.task(
    name="ingest_file_task",
    bind=True,
    max_retries=3,
    default_retry_delay=5,
    autoretry_for=(Exception,),
    dont_autoretry_for=(DocumentConflictError,),  # trying again cannot help
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True,
)
def ingest_file_task(
    self,
    filepath: str,
    source_type: str,
    allowed_groups: list[str] | None = None,
    workspace_id: int | None = None,
    replace: bool = False,
):
    global _pipeline
    from src.db.models import DEFAULT_WORKSPACE_ID

    # Tasks queued before workspaces existed carry no workspace and belong to the default one.
    workspace = workspace_id if workspace_id is not None else DEFAULT_WORKSPACE_ID
    validated_groups = validate_allowed_groups(allowed_groups)
    logger.info(f"Starting async ingestion for {filepath} (attempt {self.request.retries + 1}/{self.max_retries + 1})")
    from src.db.connection import SessionLocal
    from src.db.models import FailedIngestion

    # Lazy-init fallback if signal didn't fire (e.g., eager mode in tests)
    if _pipeline is None:
        from src.ingestion.pipeline import IngestionPipeline
        _pipeline = IngestionPipeline()

    db = SessionLocal()
    try:
        _pipeline.ingest_file(
            db, filepath, source_type, allowed_groups=validated_groups, workspace_id=workspace, replace=replace
        )
        return {"status": "success", "filepath": filepath, "retries": self.request.retries}
    except Exception as exc:
        logger.error(f"Error during ingestion of {filepath} (retry {self.request.retries}/{self.max_retries}): {exc}")
        db.rollback()
        if isinstance(exc, DocumentConflictError) or self.request.retries >= self.max_retries:
            # Nothing left to try: write to Dead Letter Queue (FailedIngestion table)
            try:
                failed_record = FailedIngestion(
                    filepath=filepath,
                    source_type=source_type,
                    workspace_id=workspace,
                    allowed_groups=validated_groups,
                    error_message=str(exc),
                    retry_count=self.request.retries,
                    status="FAILED"
                )
                db.add(failed_record)
                db.commit()
                logger.critical(f"DLQ: Recorded permanent ingestion failure for {filepath} into database.")
            except Exception as db_err:
                logger.error(f"Failed to record DLQ failure in DB: {db_err}")
        raise exc
    finally:
        db.close()


@celery_app.task(name="purge_expired_audit_logs")
def purge_expired_audit_logs() -> int:
    """Deletes query audit logs older than AUDIT_RETENTION_DAYS (0 keeps them). Returns rows deleted.

    Admin events (uploads, group changes, DLQ retries) are a separate record and are not purged.
    """
    from src.db import connection as db_connection
    from src.db.models import AuditLog

    if Config.AUDIT_RETENTION_DAYS <= 0:
        return 0
    cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=Config.AUDIT_RETENTION_DAYS)
    db = db_connection.SessionLocal()
    try:
        deleted = db.query(AuditLog).filter(AuditLog.timestamp < cutoff).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    logger.info("Audit retention: deleted %s query logs older than %s days.", deleted, Config.AUDIT_RETENTION_DAYS)
    return deleted
