from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from app.settings import settings


# The C extension bundled with mysql-connector-python can be unstable on some
# Windows Python distributions. The pure-Python implementation is portable and
# sufficient for this reporting workload.
engine: Engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False, "timeout": 30},
    future=True,
)


@event.listens_for(engine, "connect")
def _configure_sqlite(dbapi_connection, _):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()
SessionFactory = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


@contextmanager
def get_connection() -> Iterator[Connection]:
    with engine.connect() as connection:
        yield connection


@contextmanager
def get_session() -> Iterator[Session]:
    with SessionFactory() as session:
        yield session


def init_platform_schema() -> None:
    from app.models import Base

    Base.metadata.create_all(engine)
    _migrate_platform_schema()
    from app.sqlite_bootstrap import initialize_dictionary, initialize_local_workspace
    initialize_dictionary()
    initialize_local_workspace()


def _migrate_platform_schema() -> None:
    """Add nullable routing columns for installations created before v0.3."""
    if engine.dialect.name != "mysql":
        return
    inspector = inspect(engine)
    migrations = {
        "platform_workspaces": {
            "database_name": "VARCHAR(64) NULL",
            "database_managed": "BOOLEAN NOT NULL DEFAULT 0",
        },
        "platform_import_layers": {
            "storage_mode": "VARCHAR(20) NOT NULL DEFAULT 'legacy'",
            "target_database": "VARCHAR(64) NULL",
            "target_table": "VARCHAR(64) NULL",
            "target_table_mode": "VARCHAR(20) NULL",
            "target_geometry_column": "VARCHAR(64) NULL",
        },
        "platform_field_dictionary_bindings": {
            "structure_tables": "JSON NULL",
            "structure_status": "VARCHAR(20) NOT NULL DEFAULT 'unmatched'",
        },
    }
    with engine.begin() as connection:
        for table_name, definitions in migrations.items():
            if not inspector.has_table(table_name):
                continue
            existing = {item["name"] for item in inspector.get_columns(table_name)}
            for column_name, definition in definitions.items():
                if column_name in existing:
                    continue
                connection.exec_driver_sql(
                    f"ALTER TABLE `{table_name}` ADD COLUMN `{column_name}` {definition}"
                )

        template_table = "platform_report_templates"
        if inspector.has_table(template_table):
            template_ids = connection.exec_driver_sql(
                "SELECT id FROM platform_report_templates "
                "WHERE code = 'E1' AND category = 'builtin'"
            ).scalars().all()
            if template_ids:
                placeholders = ", ".join(["%s"] * len(template_ids))
                params = tuple(template_ids)
                if inspector.has_table("platform_report_binding_presets"):
                    connection.exec_driver_sql(
                        f"DELETE FROM platform_report_binding_presets WHERE template_id IN ({placeholders})",
                        params,
                    )
                if inspector.has_table("platform_report_template_versions"):
                    connection.exec_driver_sql(
                        f"DELETE FROM platform_report_template_versions WHERE template_id IN ({placeholders})",
                        params,
                    )
                connection.exec_driver_sql(
                    f"DELETE FROM platform_report_templates WHERE id IN ({placeholders})",
                    params,
                )

            template_columns = {
                item["name"] for item in inspector.get_columns(template_table)
            }
            if "builtin" in template_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE platform_report_templates DROP COLUMN builtin"
                )
