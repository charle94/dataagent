"""Catalog extraction and column profiling."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..connectors.base import DataConnector


class ColumnProfile(BaseModel):
    name: str
    data_type: str
    nullable: bool | None = None
    row_count: int | None = None
    null_count: int | None = None
    null_rate: float | None = None
    distinct_count: int | None = None
    distinct_rate: float | None = None
    min_value: Any = None
    max_value: Any = None
    samples: list[Any] = Field(default_factory=list)
    is_unique_candidate: bool = False
    likely_pk: bool = False


class TableProfile(BaseModel):
    name: str
    row_count: int | None = None
    columns: list[ColumnProfile] = Field(default_factory=list)


class Catalog(BaseModel):
    tables: list[TableProfile] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)

    def table(self, name: str) -> TableProfile | None:
        key = name.lower()
        for t in self.tables:
            if t.name.lower() == key:
                return t
        return None


def _qi(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def build_catalog(conn: DataConnector, sample_rows: int = 1000) -> Catalog:
    tables: list[TableProfile] = []
    for t in conn.list_tables():
        rc = conn.execute("SELECT COUNT(*) AS c FROM " + _qi(t.name), max_rows=1)
        row_count = int(rc.rows[0][0]) if rc.rows and rc.rows[0][0] is not None else None
        cols: list[ColumnProfile] = []
        for col in t.columns:
            cols.append(
                profile_column(
                    conn, t.name, col.name, col.data_type, row_count, sample_rows, col.nullable
                )
            )
        uniques = [c for c in cols if c.is_unique_candidate]
        if len(uniques) == 1:
            uniques[0].likely_pk = True
        elif uniques:
            uniques.sort(key=lambda c: (c.null_rate or 1.0, -(c.distinct_rate or 0)))
            uniques[0].likely_pk = True
        tables.append(TableProfile(name=t.name, row_count=row_count, columns=cols))
    return Catalog(tables=tables)


def profile_column(
    conn: DataConnector,
    table: str,
    column: str,
    data_type: str,
    row_count: int | None,
    sample_rows: int = 1000,
    nullable: bool | None = None,
) -> ColumnProfile:
    t = _qi(table)
    c = _qi(column)
    stats = conn.execute(
        f"""
        SELECT
          COUNT(*) AS row_count,
          COUNT({c}) AS non_null,
          COUNT(DISTINCT {c}) AS distinct_count,
          MIN({c}) AS min_v,
          MAX({c}) AS max_v
        FROM {t}
        """,
        max_rows=1,
    )
    if stats.error or not stats.rows:
        return ColumnProfile(name=column, data_type=data_type, nullable=nullable)

    rcount, non_null, distinct_count, min_v, max_v = stats.rows[0]
    rcount = int(rcount or 0)
    non_null = int(non_null or 0)
    distinct_count = int(distinct_count or 0)
    null_count = rcount - non_null
    null_rate = (null_count / rcount) if rcount else None
    distinct_rate = (distinct_count / rcount) if rcount else None
    is_unique = bool(rcount and distinct_count == rcount and null_count == 0)

    sample_q = conn.execute(
        f"SELECT DISTINCT {c} AS v FROM {t} WHERE {c} IS NOT NULL LIMIT 10",
        max_rows=10,
    )
    samples = [row[0] for row in sample_q.rows] if not sample_q.error else []

    return ColumnProfile(
        name=column,
        data_type=data_type,
        nullable=nullable,
        row_count=rcount,
        null_count=null_count,
        null_rate=null_rate,
        distinct_count=distinct_count,
        distinct_rate=distinct_rate,
        min_value=min_v,
        max_value=max_v,
        samples=samples,
        is_unique_candidate=is_unique,
    )


def save_catalog(catalog: Catalog, path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(catalog.model_dump(), ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def load_catalog(path: str | Path) -> Catalog:
    p = Path(path)
    if not p.exists():
        return Catalog()
    return Catalog.model_validate(json.loads(p.read_text(encoding="utf-8")))
