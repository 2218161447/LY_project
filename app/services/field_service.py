from __future__ import annotations

from app.services.config_loader import get_dimensions, get_measures


def list_fields() -> dict[str, object]:
    dimensions = []
    for key, cfg in get_dimensions().items():
        dimensions.append(
            {
                "key": key,
                "label": cfg.get("label", key),
                "column": cfg.get("column"),
                "type": cfg.get("type", "dimension"),
                "filter": bool(cfg.get("filter", False)),
                "export": bool(cfg.get("export", True)),
            }
        )

    measures = []
    for key, cfg in get_measures().items():
        measures.append(
            {
                "key": key,
                "label": cfg.get("label", key),
                "column": cfg.get("column"),
                "default_unit": cfg.get("default_unit"),
                "units": cfg.get("units", {}),
                "export": bool(cfg.get("export", True)),
            }
        )

    return {"dimensions": dimensions, "measures": measures}

