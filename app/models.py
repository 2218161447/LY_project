from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import LONGBLOB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Workspace(Base):
    __tablename__ = "platform_workspaces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    description: Mapped[str | None] = mapped_column(Text)
    database_name: Mapped[str | None] = mapped_column(String(64), index=True)
    database_managed: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class ManagedTable(Base):
    __tablename__ = "platform_managed_tables"
    __table_args__ = (
        UniqueConstraint("database_name", "table_name", name="uq_platform_managed_table"),
        Index("ix_platform_managed_table_workspace", "workspace_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("platform_workspaces.id"), index=True)
    database_name: Mapped[str] = mapped_column(String(64), index=True)
    table_name: Mapped[str] = mapped_column(String(64), index=True)
    display_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    schema_initialized: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class FieldDictionaryBinding(Base):
    __tablename__ = "platform_field_dictionary_bindings"
    __table_args__ = (
        UniqueConstraint(
            "database_name",
            "table_name",
            "field_name",
            name="uq_platform_field_dictionary_binding",
        ),
        Index(
            "ix_platform_field_dictionary_binding_table",
            "database_name",
            "table_name",
            "match_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    database_name: Mapped[str] = mapped_column(String(64), index=True)
    table_name: Mapped[str] = mapped_column(String(64), index=True)
    field_name: Mapped[str] = mapped_column(String(200))
    source_field_name: Mapped[str | None] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(String(255))
    structure_tables: Mapped[list[str]] = mapped_column(JSON, default=list)
    structure_status: Mapped[str] = mapped_column(String(20), default="unmatched")
    dictionary_types: Mapped[list[str]] = mapped_column(JSON, default=list)
    candidate_types: Mapped[list[str]] = mapped_column(JSON, default=list)
    match_status: Mapped[str] = mapped_column(String(20), default="unmatched", index=True)
    match_method: Mapped[str] = mapped_column(String(30), default="automatic")
    manual: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class DataModel(Base):
    __tablename__ = "platform_data_models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class DataModelVersion(Base):
    __tablename__ = "platform_data_model_versions"
    __table_args__ = (
        UniqueConstraint("model_id", "version", name="uq_platform_model_version"),
        Index("ix_platform_model_fingerprint", "fingerprint"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("platform_data_models.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(String(64))
    geometry_type: Mapped[str | None] = mapped_column(String(64))
    source_srid: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="published", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ModelField(Base):
    __tablename__ = "platform_model_fields"
    __table_args__ = (
        UniqueConstraint("model_version_id", "target_name", name="uq_platform_model_target_field"),
        Index("ix_platform_model_source_field", "model_version_id", "source_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_version_id: Mapped[int] = mapped_column(
        ForeignKey("platform_data_model_versions.id"), index=True
    )
    source_name: Mapped[str] = mapped_column(String(200))
    target_name: Mapped[str] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(String(255))
    source_type: Mapped[str] = mapped_column(String(100))
    data_type: Mapped[str] = mapped_column(String(30))
    ordinal: Mapped[int] = mapped_column(Integer)
    length: Mapped[int | None] = mapped_column(Integer)
    precision: Mapped[int | None] = mapped_column(Integer)
    scale: Mapped[int | None] = mapped_column(Integer)
    nullable: Mapped[bool] = mapped_column(Boolean, default=True)
    semantic_key: Mapped[str | None] = mapped_column(String(100), index=True)
    unit: Mapped[str | None] = mapped_column(String(50))
    reportable: Mapped[bool] = mapped_column(Boolean, default=True)
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)


class ImportBatch(Base):
    __tablename__ = "platform_import_batches"
    __table_args__ = (
        Index("ix_platform_batch_workspace_status", "workspace_id", "status"),
        Index("ix_platform_batch_checksum", "sha256"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("platform_workspaces.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    stage_code: Mapped[str] = mapped_column(String(64), default="current", index=True)
    data_period: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(30), default="uploaded", index=True)
    source_file_name: Mapped[str] = mapped_column(String(255))
    source_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    schema_fingerprint: Mapped[str | None] = mapped_column(String(64))
    total_features: Mapped[int] = mapped_column(BigInteger, default=0)
    imported_features: Mapped[int] = mapped_column(BigInteger, default=0)
    failed_features: Mapped[int] = mapped_column(BigInteger, default=0)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class ImportLayer(Base):
    __tablename__ = "platform_import_layers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("platform_import_batches.id"), index=True)
    model_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("platform_data_model_versions.id"), index=True
    )
    source_name: Mapped[str] = mapped_column(String(255))
    geometry_type: Mapped[str | None] = mapped_column(String(64))
    source_srid: Mapped[int | None] = mapped_column(Integer)
    feature_count: Mapped[int] = mapped_column(BigInteger, default=0)
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(30), default="inspected", index=True)
    inspection: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    field_mapping: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    storage_mode: Mapped[str] = mapped_column(String(20), default="legacy", index=True)
    target_database: Mapped[str | None] = mapped_column(String(64))
    target_table: Mapped[str | None] = mapped_column(String(64), index=True)
    target_table_mode: Mapped[str | None] = mapped_column(String(20))
    target_geometry_column: Mapped[str | None] = mapped_column(String(64))
    imported_features: Mapped[int] = mapped_column(BigInteger, default=0)
    failed_features: Mapped[int] = mapped_column(BigInteger, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)


class FeatureRecord(Base):
    __tablename__ = "platform_feature_records"
    __table_args__ = (
        Index("ix_platform_feature_batch_layer", "batch_id", "layer_id", "id"),
        Index("ix_platform_feature_workspace_model", "workspace_id", "model_version_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    workspace_id: Mapped[int] = mapped_column(ForeignKey("platform_workspaces.id"), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("platform_import_batches.id"), index=True)
    layer_id: Mapped[int] = mapped_column(ForeignKey("platform_import_layers.id"), index=True)
    model_version_id: Mapped[int] = mapped_column(
        ForeignKey("platform_data_model_versions.id"), index=True
    )
    source_fid: Mapped[str | None] = mapped_column(String(200))
    properties: Mapped[dict[str, Any]] = mapped_column(JSON)
    geometry_wkb: Mapped[bytes | None] = mapped_column(
        LargeBinary().with_variant(LONGBLOB(), "mysql")
    )
    source_srid: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ImportError(Base):
    __tablename__ = "platform_import_errors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("platform_import_batches.id"), index=True)
    layer_id: Mapped[int | None] = mapped_column(ForeignKey("platform_import_layers.id"), index=True)
    source_fid: Mapped[str | None] = mapped_column(String(200))
    field_name: Mapped[str | None] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ReportTemplate(Base):
    __tablename__ = "platform_report_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(100), default="custom")
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class ReportTemplateVersion(Base):
    __tablename__ = "platform_report_template_versions"
    __table_args__ = (
        UniqueConstraint("template_id", "version", name="uq_platform_report_template_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    template_id: Mapped[int] = mapped_column(ForeignKey("platform_report_templates.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)


class ReportBindingPreset(Base):
    __tablename__ = "platform_report_binding_presets"
    __table_args__ = (
        UniqueConstraint(
            "template_id",
            "version_id",
            "name",
            name="uq_platform_report_binding_preset_name",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    template_id: Mapped[int] = mapped_column(
        ForeignKey("platform_report_templates.id", ondelete="CASCADE"), index=True
    )
    version_id: Mapped[int] = mapped_column(
        ForeignKey("platform_report_template_versions.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    database_name: Mapped[str] = mapped_column(String(64))
    table_name: Mapped[str] = mapped_column(String(64))
    runtime_binding: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utc_now, onupdate=utc_now
    )


class AuditLog(Base):
    __tablename__ = "platform_audit_logs"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    action: Mapped[str] = mapped_column(String(100), index=True)
    entity_type: Mapped[str] = mapped_column(String(100), index=True)
    entity_id: Mapped[str | None] = mapped_column(String(100))
    actor: Mapped[str] = mapped_column(String(100), default="system")
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, index=True)
