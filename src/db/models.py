import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _public_only() -> list[str]:
    return ["Public"]


class Base(DeclarativeBase):
    pass


# Migration 0002 creates this workspace and moves every pre-existing row into it.
DEFAULT_WORKSPACE_ID = 1


class Workspace(Base):
    """A tenant: users, documents, query logs and admin events are all scoped to one workspace."""

    __tablename__ = "workspaces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, default=_utcnow)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String, nullable=False)
    workspace_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True, default=DEFAULT_WORKSPACE_ID
    )
    groups: Mapped[Any] = mapped_column(JSON, nullable=False, default=list)  # e.g. ["HR", "Management", "Engineering"]
    created_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, default=_utcnow)

    logs = relationship("AuditLog", back_populates="user")

class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    filename: Mapped[str] = mapped_column(String, nullable=False)
    source_type: Mapped[str] = mapped_column(String, nullable=False)  # "confluence", "slack", "excel", "pdf"
    workspace_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True, default=DEFAULT_WORKSPACE_ID
    )
    filepath: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_active: Mapped[int] = mapped_column(Integer, default=1, nullable=False) # 1 for active, 0 for archived/deleted
    created_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, default=_utcnow)

    chunks = relationship("DocumentChunk", back_populates="document", cascade="all, delete-orphan")

class DocumentChunk(Base):
    __tablename__ = "document_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    document_id: Mapped[int] = mapped_column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text_content: Mapped[str] = mapped_column(Text, nullable=False)
    # e.g. ["HR", "Management"] or ["Public"]
    allowed_groups: Mapped[Any] = mapped_column(JSON, nullable=False, default=_public_only)

    document = relationship("Document", back_populates="chunks")

class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # The name from the login. SSO users have no row in `users`, and this also outlives a deleted account.
    username: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    workspace_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True, default=DEFAULT_WORKSPACE_ID
    )
    query: Mapped[str] = mapped_column(Text, nullable=False)
    response: Mapped[str] = mapped_column(Text, nullable=False)
    retrieved_chunks: Mapped[Any] = mapped_column(JSON, nullable=True)  # List of chunk IDs and document names
    timestamp: Mapped[datetime.datetime | None] = mapped_column(DateTime, default=_utcnow)

    user = relationship("User", back_populates="logs")

class FailedIngestion(Base):
    __tablename__ = "failed_ingestions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    filepath: Mapped[str] = mapped_column(String, nullable=False)
    source_type: Mapped[str] = mapped_column(String, nullable=False)
    workspace_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True, default=DEFAULT_WORKSPACE_ID
    )
    allowed_groups: Mapped[Any] = mapped_column(JSON, nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String, default="FAILED", nullable=False)  # "FAILED", "RETRIED", "RESOLVED"
    created_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, default=_utcnow)


class AdminEvent(Base):
    """Who did what to the corpus or to accounts: uploads, seed ingestion, DLQ retries, group changes.

    Kept separately from query audit logs and not purged by the query-log retention job.
    """

    __tablename__ = "admin_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True, default=DEFAULT_WORKSPACE_ID
    )
    actor: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False, index=True)
    target: Mapped[str | None] = mapped_column(String, nullable=True)
    details: Mapped[Any] = mapped_column(JSON, nullable=True)
    timestamp: Mapped[datetime.datetime | None] = mapped_column(DateTime, default=_utcnow, index=True)
