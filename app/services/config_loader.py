from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.paths import CONFIG_DIR


class ConfigError(ValueError):
    pass


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件必须是 YAML 对象: {path}")
    return data


@lru_cache
def get_field_config() -> dict[str, Any]:
    return _read_yaml(CONFIG_DIR / "fields.yaml")


def get_dimensions() -> dict[str, dict[str, Any]]:
    return get_field_config().get("dimensions", {})


def get_measures() -> dict[str, dict[str, Any]]:
    return get_field_config().get("measures", {})


def get_field_def(field: str) -> dict[str, Any] | None:
    return get_dimensions().get(field) or get_measures().get(field)
