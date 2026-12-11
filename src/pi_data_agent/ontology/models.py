"""Ontology data models (YAML-friendly)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


Status = Literal["draft", "reviewed", "certified"]


class Concept(BaseModel):
    name: str
    description: str = ""
    synonyms: list[str] = Field(default_factory=list)
    status: Status = "draft"
    source: str = "auto"  # auto | rule | human


class ColumnMapping(BaseModel):
    concept: str
    table: str
    column: str
    description: str = ""
    datatype: str | None = None
    status: Status = "draft"


class Relationship(BaseModel):
    name: str
    left_table: str
    left_column: str
    right_table: str
    right_column: str
    cardinality: str = "unknown"  # 1:1 | 1:N | N:1 | N:M | unknown
    evidence: dict[str, Any] = Field(default_factory=dict)
    status: Status = "draft"
    source: str = "inferred"  # declared | inferred | human


class Metric(BaseModel):
    name: str
    concept: str | None = None
    description: str = ""
    sql: str
    status: Status = "draft"


class ReviewItem(BaseModel):
    kind: str  # concept | mapping | relationship | metric
    target: str
    message: str
    status: Status = "draft"


class Ontology(BaseModel):
    version: str = "0.1"
    name: str = "default"
    description: str = ""
    concepts: list[Concept] = Field(default_factory=list)
    mappings: list[ColumnMapping] = Field(default_factory=list)
    relationships: list[Relationship] = Field(default_factory=list)
    metrics: list[Metric] = Field(default_factory=list)
    review_queue: list[ReviewItem] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)

    def concept_by_name(self, name: str) -> Concept | None:
        key = name.strip().lower()
        for c in self.concepts:
            if c.name.lower() == key:
                return c
            if any(s.lower() == key for s in c.synonyms):
                return c
        return None
