"""Abstract DataConnector interface with dialect-aware quoting and timeout support."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    sql: str
    truncated: bool = False
    elapsed_ms: float = 0.0
    error: str | None = None

    def to_markdown(self, max_rows: int = 20) -> str:
        if self.error:
            return f"ERROR: {self.error}"
        if not self.columns:
            return "(空结果集)"
        shown = self.rows[:max_rows]
        header = "| " + " | ".join(str(c).replace("|", "\\|") for c in self.columns) + " |"
        sep = "| " + " | ".join("---" for _ in self.columns) + " |"
        lines = [header, sep]
        for row in shown:
            cells = [
                "" if v is None else str(v).replace("\n", " ").replace("|", "\\|")[:120]
                for v in row
            ]
            lines.append("| " + " | ".join(cells) + " |")
        if len(self.rows) > max_rows or self.truncated:
            lines.append(f"\n*(仅预览前 {len(shown)} 行，共获取 {len(self.rows)} 行{'，结果集已按上限截断' if self.truncated else ''})*")
        return "\n".join(lines)


class DataConnector(ABC):
    dialect: str = "duckdb"

    def quote_ident(self, name: str) -> str:
        if self.dialect in {"hive", "impala", "spark", "mysql"}:
            return "`" + name.replace("`", "``") + "`"
        return '"' + name.replace('"', '""') + '"'

    @abstractmethod
    def list_table_names(self) -> list[str]: ...

    @abstractmethod
    def execute(
        self,
        sql: str,
        max_rows: int = 1000,
        timeout_seconds: float | None = 30.0,
    ) -> QueryResult: ...

    @abstractmethod
    def close(self) -> None: ...

    def show_partitions(
        self,
        table_name: str,
        limit: int = 30,
        timeout_seconds: float = 15.0,
    ) -> list[str]:
        """Return recent partition values via metadata (no-op for non-partitioned connectors)."""
        return []
