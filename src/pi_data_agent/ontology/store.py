"""YAML persistence for ontology."""

from __future__ import annotations

from pathlib import Path

import yaml

from .models import Ontology


def load_ontology(path: str | Path) -> Ontology:
    p = Path(path)
    if not p.exists():
        return Ontology()
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return Ontology.model_validate(data)


def save_ontology(ontology: Ontology, path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = ontology.model_dump()
    p.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
