"""Connector interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool = False
    sql: str = ""
    error: str | None = None

    def as_dicts(self, limit: int | None = None) -> list[dict[str, Any]]:
        rows = self.rows if limit is None else self.rows[:limit]
        return [dict(zip(self.columns, row, strict=False)) for row in rows]

    def to_text(self, max_rows: int = 20) -> str:
        if self.error:
            return f"ERROR: {self.error}"
        if not self.columns:
            return "(no columns)"
        lines = [" | ".join(self.columns), "-+-".join("-" * max(3, len(c)) for c in self.columns)]
        for row in self.rows[:max_rows]:
            lines.append(" | ".join("" if v is None else str(v) for v in row))
        if self.truncated or len(self.rows) > max_rows:
            lines.append(f"... truncated (showing {min(max_rows, len(self.rows))} rows)")
        return "\n".join(lines)


@dataclass
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool | None = None


@dataclass
class TableInfo:
    name: str
    columns: list[ColumnInfo] = field(default_factory=list)
    schema_name: str | None = None
    estimated_rows: int | None = None


class DataConnector(ABC):
    dialect: str = "duckdb"

    @abstractmethod
    def list_tables(self) -> list[TableInfo]:
        raise NotImplementedError

    @abstractmethod
    def execute(self, sql: str, max_rows: int = 100, timeout_seconds: float | None = None) -> QueryResult:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    def __enter__(self) -> DataConnector:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
