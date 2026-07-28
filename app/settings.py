from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel

from app.paths import BASE_DIR


def load_env_file(path: Path | None = None) -> None:
    env_path = path or BASE_DIR / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


class Settings(BaseModel):
    app_name: str = "林草资源报表系统"
    app_env: str = "development"
    sqlite_path: str = "data/ly_project.db"
    db_name: str = "local"
    dictionary_db_name: str = "local"
    output_dir: str = "output"
    upload_dir: str = "uploads"
    max_upload_mb: int = 2048
    auto_create_schema: bool = True
    allow_local_import: bool = False
    allow_database_create: bool = True
    allow_database_delete: bool = True
    allow_table_delete: bool = True
    protected_tables: str = "raw_export_output"

    @property
    def protected_table_names(self) -> set[str]:
        return {
            item.strip().casefold()
            for item in self.protected_tables.split(",")
            if item.strip()
        }

    @property
    def database_url(self) -> str:
        explicit = os.getenv("DATABASE_URL")
        if explicit:
            return explicit

        path = Path(self.sqlite_path)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{path.as_posix()}"


def get_settings() -> Settings:
    load_env_file()
    return Settings(
        app_name=os.getenv("APP_NAME", "林草资源报表系统"),
        app_env=os.getenv("APP_ENV", "development"),
        sqlite_path=os.getenv("SQLITE_PATH", "data/ly_project.db"),
        db_name=os.getenv("DB_NAME", "local"),
        dictionary_db_name=os.getenv("DICTIONARY_DB_NAME", "local"),
        output_dir=os.getenv("OUTPUT_DIR", "output"),
        upload_dir=os.getenv("UPLOAD_DIR", "uploads"),
        max_upload_mb=int(os.getenv("MAX_UPLOAD_MB", "2048")),
        auto_create_schema=os.getenv("AUTO_CREATE_SCHEMA", "true").lower() in {"1", "true", "yes", "on"},
        allow_local_import=os.getenv("ALLOW_LOCAL_IMPORT", "false").lower() in {"1", "true", "yes", "on"},
        allow_database_create=os.getenv("ALLOW_DATABASE_CREATE", "true").lower() in {"1", "true", "yes", "on"},
        allow_database_delete=os.getenv("ALLOW_DATABASE_DELETE", "true").lower() in {"1", "true", "yes", "on"},
        allow_table_delete=os.getenv("ALLOW_TABLE_DELETE", "true").lower() in {"1", "true", "yes", "on"},
        protected_tables=os.getenv("PROTECTED_TABLES", "raw_export_output"),
    )


settings = get_settings()
