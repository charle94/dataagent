"""Dataset result cache separating full rows (for export/UI) from LLM preview."""

from __future__ import annotations

import csv
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import QueryResult
from .excel_io import write_excel_file


@dataclass
class CachedDataset:
    dataset_id: str
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool


class DatasetCache:
    """In-memory + CSV/Excel export cache for SQL results."""

    def __init__(self, max_entries: int = 30):
        self._max_entries = max_entries
        self._items: dict[str, CachedDataset] = {}
        self._order: list[str] = []

    def put(self, result: QueryResult) -> str:
        did = f"ds_{uuid.uuid4().hex[:8]}"
        self._items[did] = CachedDataset(
            dataset_id=did,
            sql=result.sql,
            columns=list(result.columns),
            rows=[list(r) for r in result.rows],
            truncated=result.truncated,
        )
        self._order.append(did)
        while len(self._order) > self._max_entries:
            oldest = self._order.pop(0)
            self._items.pop(oldest, None)
        return did

    def get(self, dataset_id: str) -> CachedDataset | None:
        return self._items.get(dataset_id)

    def export_csv(self, dataset_id: str, dest: Path) -> Path:
        ds = self.get(dataset_id)
        if ds is None:
            raise KeyError(f"dataset_id 不存在: {dataset_id}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(ds.columns)
            writer.writerows(ds.rows)
        return dest

    def export_excel(self, dataset_id: str, dest: Path, sheet_name: str = "Result") -> Path:
        ds = self.get(dataset_id)
        if ds is None:
            raise KeyError(f"dataset_id 不存在: {dataset_id}")
        return write_excel_file((ds.columns, ds.rows), dest, sheet_name=sheet_name)
