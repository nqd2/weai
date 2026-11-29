from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from weai.internal.db import Base, JSONField


def now() -> datetime:
    return datetime.now(timezone.utc)


class Document(Base):
    __tablename__ = 'ar_document'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String, index=True)
    filename: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(255))
    folder_id: Mapped[str | None] = mapped_column(ForeignKey('ar_folder.id'), index=True)
    description: Mapped[str | None] = mapped_column(Text)
    description_status: Mapped[str] = mapped_column(String(24), default='pending')
    description_error: Mapped[str | None] = mapped_column(Text)
    description_attempts: Mapped[int] = mapped_column(Integer, default=0)
    description_next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    source_file_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    current_revision: Mapped[int] = mapped_column(Integer, default=1)
    drive_file_id: Mapped[str | None] = mapped_column(String(255))
    drive_mime_type: Mapped[str | None] = mapped_column(String(255))
    drive_version: Mapped[str | None] = mapped_column(String(255))
    office_companion_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Folder(Base):
    __tablename__ = 'ar_folder'
    __table_args__ = (
        Index('uq_ar_doc_folder_personal_root', 'owner_id', unique=True,
              postgresql_where=text('is_personal_root = true'), sqlite_where=text('is_personal_root = 1')),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String, index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey('ar_folder.id'), index=True)
    name: Mapped[str] = mapped_column(String(255))
    is_personal_root: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChatResource(Base):
    __tablename__ = 'ar_chat_resource'
    __table_args__ = (UniqueConstraint('chat_id', 'document_id'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(255), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id'), index=True)
    granted_by: Mapped[str] = mapped_column(String, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Revision(Base):
    __tablename__ = 'ar_revision'
    __table_args__ = (
        UniqueConstraint('document_id', 'number'),
        UniqueConstraint('preview_id'),
        UniqueConstraint('idempotency_key', name='uq_ar_revision_idempotency_key'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id'), index=True)
    number: Mapped[int] = mapped_column(Integer)
    object_key: Mapped[str] = mapped_column(String(1024))
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    preview_id: Mapped[str | None] = mapped_column(String(36))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    operations: Mapped[list | None] = mapped_column(JSONField)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DocumentChunk(Base):
    """Versioned searchable text with stable source coordinates."""
    __tablename__ = 'ar_document_chunk'
    __table_args__ = (UniqueConstraint('document_id', 'revision', 'ordinal'),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id'), index=True)
    revision: Mapped[int] = mapped_column(Integer, index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    source_kind: Mapped[str] = mapped_column(String(24), default='text')
    section: Mapped[str | None] = mapped_column(String(512))
    page: Mapped[int | None] = mapped_column(Integer)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[dict | None] = mapped_column(JSONField)


class ResourceIndexJob(Base):
    """Durable, idempotent indexing request for one immutable document revision."""
    __tablename__ = 'ar_resource_index_job'
    __table_args__ = (
        UniqueConstraint('document_id', 'revision', name='uq_ar_resource_index_document_revision'),
        Index('ix_ar_resource_index_status_next_attempt', 'status', 'next_attempt_at'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id'), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default='pending', index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class ResourceTask(Base):
    """Durable checkpoint for long resource operations handled by the existing worker."""
    __tablename__ = 'ar_resource_task'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id'), index=True)
    owner_id: Mapped[str] = mapped_column(String, index=True)
    chat_id: Mapped[str | None] = mapped_column(String(255), index=True)
    logical_model_id: Mapped[str | None] = mapped_column(String(32))
    revision: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32), default='summary')
    status: Mapped[str] = mapped_column(String(24), default='pending', index=True)
    phase: Mapped[str] = mapped_column(String(24), default='chunks')
    next_ordinal: Mapped[int] = mapped_column(Integer, default=0)
    next_group: Mapped[int] = mapped_column(Integer, default=0)
    level: Mapped[int] = mapped_column(Integer, default=0)
    completed_units: Mapped[int] = mapped_column(Integer, default=0)
    total_units: Mapped[int] = mapped_column(Integer, default=0)
    checkpoint: Mapped[dict | None] = mapped_column(JSONField)
    result: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class ResourceAnalysis(Base):
    __tablename__ = 'ar_resource_analysis'
    task_id: Mapped[str] = mapped_column(ForeignKey('ar_resource_task.id', ondelete='CASCADE'), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(64), unique=True)
    message_id: Mapped[str] = mapped_column(String(255))
    prompt: Mapped[str] = mapped_column(Text)
    profile: Mapped[dict | None] = mapped_column(JSONField)
    gaps: Mapped[list | None] = mapped_column(JSONField)


class ResourceAnalysisEvidence(Base):
    __tablename__ = 'ar_resource_analysis_evidence'
    task_id: Mapped[str] = mapped_column(ForeignKey('ar_resource_analysis.task_id', ondelete='CASCADE'), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    unit: Mapped[dict] = mapped_column(JSONField)


class ResourceAnalysisTrace(Base):
    __tablename__ = 'ar_resource_analysis_trace'
    task_id: Mapped[str] = mapped_column(ForeignKey('ar_resource_analysis.task_id', ondelete='CASCADE'), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    step_id: Mapped[str] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict] = mapped_column(JSONField)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Preview(Base):
    __tablename__ = 'ar_preview'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id'), index=True)
    owner_id: Mapped[str] = mapped_column(String)
    base_revision: Mapped[int] = mapped_column(Integer)
    base_sha256: Mapped[str | None] = mapped_column(String(64))
    artifact_sha256: Mapped[str | None] = mapped_column(String(64))
    patch_hash: Mapped[str | None] = mapped_column(String(64))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    drive_version: Mapped[str | None] = mapped_column(String(255))
    workspace_binding: Mapped[dict | None] = mapped_column(JSONField)
    operations: Mapped[list] = mapped_column(JSONField)
    status: Mapped[str] = mapped_column(String(24), default='pending')
    preview_key: Mapped[str | None] = mapped_column(String(1024))
    diff: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RevisionApproval(Base):
    """Authenticated approval bound to one resource revision precondition and patch."""

    __tablename__ = 'ar_revision_approval'
    __table_args__ = (
        UniqueConstraint('idempotency_key', name='uq_ar_revision_approval_idempotency'),
        CheckConstraint('expires_at > created_at', name='ck_ar_revision_approval_expiration'),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    preview_id: Mapped[str | None] = mapped_column(ForeignKey('ar_preview.id', ondelete='SET NULL'), index=True)
    user_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id', ondelete='CASCADE'), index=True)
    base_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    patch_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=now)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RevisionOutbox(Base):
    """Durable post-commit notification recorded in the revision publication transaction."""

    __tablename__ = 'ar_revision_outbox'
    __table_args__ = (
        UniqueConstraint('event_key', name='uq_ar_revision_outbox_event_key'),
        Index('ix_ar_revision_outbox_dispatch', 'published_at', 'lease_until', 'created_at'),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(255), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id', ondelete='CASCADE'), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey('ar_revision.id', ondelete='CASCADE'), index=True)
    event_type: Mapped[str] = mapped_column(String(96), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONField, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=now)


class SyncJob(Base):
    __tablename__ = 'ar_sync_job'
    __table_args__ = (UniqueConstraint('revision_id'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('ar_document.id'), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey('ar_revision.id'))
    workspace_binding: Mapped[dict | None] = mapped_column(JSONField)
    write_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(24), default='pending')
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
