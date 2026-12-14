"""Deterministic O(1) table profiler and disk cache (ontology/_cache/table_<name>.yaml)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .base import DataConnector

_DUCKDB_NULL_FLAGS = {"YES", "NO"}


def _compact_val(val: Any, max_len: int = 24) -> str:
    s = str(val).replace("\n", " ").replace("\r", " ").strip()
    if len(s) > max_len:
        s = s[: max_len - 1] + "…"
    return s


@dataclass
class TableProfile:
    table: str
    columns: list[tuple[str, str]]
    comments: dict[str, str] = field(default_factory=dict)
    samples: dict[str, list[str]] = field(default_factory=dict)
    sample_pool: dict[str, list[str]] = field(default_factory=dict)
    cached_at: float = 0.0
    from_cache: bool = False
    recent_partitions: list[str] = field(default_factory=list)
    distinct_ratios: dict[str, float] = field(default_factory=dict)

    def to_markdown(self) -> str:
        tag = "（命中本地缓存 0ms）" if self.from_cache else "（已自动缓存至 ontology/_cache/）"
        has_comments = bool(self.comments)
        lines = [
            f"表 `{self.table}` 结构与抽样画像（共 {len(self.columns)} 列）{tag}",
            "",
        ]
        if has_comments:
            lines.append("| column_name | type | comment | sample_values |")
            lines.append("| --- | --- | --- | --- |")
        else:
            lines.append("| column_name | type | sample_values |")
            lines.append("| --- | --- | --- |")
        for col, ctype in self.columns:
            vals = self.samples.get(col) or []
            sample_str = ", ".join(vals) if vals else "(all null/empty)"
            if has_comments:
                cmt = self.comments.get(col, "")
                lines.append(f"| {col} | {ctype} | {cmt} | {sample_str} |")
            else:
                lines.append(f"| {col} | {ctype} | {sample_str} |")
        if self.recent_partitions:
            lines.append("")
            lines.append(f"最近分区参考（SHOW PARTITIONS 实时元数据，非静态本体）: `{', '.join(self.recent_partitions[-3:])}`")
        return "\n".join(lines)

    def to_compact_signature(self, max_cols: int = 40) -> str:
        parts: list[str] = []
        for col, ctype in self.columns[:max_cols]:
            vals = self.samples.get(col) or []
            cmt = self.comments.get(col)
            piece = f"{col}:{ctype}"
            if cmt:
                piece += f"({cmt[:5]})"
            if vals:
                ex = ",".join(vals[:2])
                piece += f"[{ex}]"
            parts.append(piece)
        if len(self.columns) > max_cols:
            parts.append(f"…(+{len(self.columns) - max_cols}列)")
        return f"{self.table}(" + ", ".join(parts) + ")"


class TableProfileCache:
    """Two-level (memory + ontology/_cache YAML) deterministic O(1) table schema & sample cache."""

    def __init__(self, cache_dir: Path, ttl_seconds: float = 86400.0):
        self.cache_dir = cache_dir
        self.ttl_seconds = ttl_seconds
        self._mem: dict[str, TableProfile] = {}

    def _cache_file(self, table_name: str) -> Path:
        safe = table_name.strip().lower().replace(".", "_")
        return self.cache_dir / f"table_{safe}.yaml"

    def _is_fresh(self, cached_at: float) -> bool:
        if self.ttl_seconds <= 0:
            return False
        return (time.time() - cached_at) <= self.ttl_seconds

    def _load_file(self, path: Path, fallback_name: str = "") -> TableProfile | None:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("status") == "raw":
                cached_at = float(data.get("cached_at") or 0.0)
                if self._is_fresh(cached_at):
                    raw_cols = data.get("columns") or []
                    cols = [(str(c["name"]), str(c["type"])) for c in raw_cols if isinstance(c, dict)]
                    comments = {
                        str(c["name"]): str(c["comment"])
                        for c in raw_cols
                        if isinstance(c, dict) and c.get("comment")
                    }
                    samples = {
                        str(k): [str(x) for x in v]
                        for k, v in (data.get("samples") or {}).items()
                        if isinstance(v, list)
                    }
                    sample_pool = {
                        str(k): [str(x) for x in v]
                        for k, v in (data.get("sample_pool") or {}).items()
                        if isinstance(v, list)
                    }
                    distinct_ratios = {
                        str(k): float(v)
                        for k, v in (data.get("distinct_ratios") or {}).items()
                        if isinstance(v, (int, float))
                    }
                    if cols:
                        return TableProfile(
                            table=str(data.get("table") or fallback_name),
                            columns=cols,
                            comments=comments,
                            samples=samples,
                            sample_pool=sample_pool or samples,
                            cached_at=cached_at,
                            from_cache=True,
                            distinct_ratios=distinct_ratios,
                        )
        except Exception:
            pass
        return None

    def get(self, table_name: str) -> TableProfile | None:
        key = table_name.strip().lower()
        prof = self._mem.get(key)
        if prof is not None and self._is_fresh(prof.cached_at):
            return TableProfile(
                table=prof.table,
                columns=list(prof.columns),
                comments=dict(prof.comments),
                samples={k: list(v) for k, v in prof.samples.items()},
                sample_pool={k: list(v) for k, v in prof.sample_pool.items()},
                cached_at=prof.cached_at,
                from_cache=True,
                distinct_ratios=dict(prof.distinct_ratios),
            )

        path = self._cache_file(key)
        if path.exists():
            loaded = self._load_file(path, fallback_name=table_name)
            if loaded is not None:
                self._mem[key] = loaded
                return loaded
        # Fallback: match qualified db.table cache entries by short table name (or vice versa)
        short_key = key.split(".")[-1]
        if self.cache_dir.is_dir():
            for p in sorted(self.cache_dir.glob("table_*.yaml")):
                loaded = self._load_file(p, fallback_name=p.stem[len("table_"):])
                if loaded is None:
                    continue
                lt = loaded.table.strip().lower()
                if lt == key or lt.split(".")[-1] == short_key:
                    self._mem[key] = loaded
                    self._mem[lt] = loaded
                    return loaded
        return None

    def load_all_cached(self) -> dict[str, TableProfile]:
        """Load all fresh cached TableProfiles from disk into memory for fast in-memory join discovery."""
        out: dict[str, TableProfile] = dict(self._mem)
        if self.cache_dir.is_dir():
            for p in sorted(self.cache_dir.glob("table_*.yaml")):
                key = p.stem[len("table_"):].lower()
                if key in out and self._is_fresh(out[key].cached_at):
                    continue
                loaded = self._load_file(p, fallback_name=key)
                if loaded is not None:
                    self._mem[loaded.table.lower()] = loaded
                    out[loaded.table.lower()] = loaded
        return out

    def save(self, prof: TableProfile) -> None:
        key = prof.table.strip().lower()
        self._mem[key] = prof
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            col_entries = []
            for c, t in prof.columns:
                entry: dict[str, Any] = {"name": c, "type": t}
                if prof.comments.get(c):
                    entry["comment"] = prof.comments[c]
                col_entries.append(entry)
            payload: dict[str, Any] = {
                "table": prof.table,
                "status": "raw",
                "cached_at": round(prof.cached_at, 2),
                "columns": col_entries,
                "samples": prof.samples,
            }
            if prof.sample_pool:
                payload["sample_pool"] = prof.sample_pool
            if prof.distinct_ratios:
                payload["distinct_ratios"] = prof.distinct_ratios
            self._cache_file(key).write_text(
                yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def get_or_profile(
        self,
        conn: DataConnector,
        table_name: str,
        timeout_seconds: float = 30.0,
    ) -> tuple[TableProfile | None, str | None]:
        cached = self.get(table_name)
        if cached is not None:
            return cached, None

        quoted = conn.quote_ident(table_name) if "." not in table_name else table_name
        desc_res = conn.execute(f"DESCRIBE {quoted}", max_rows=500, timeout_seconds=timeout_seconds)
        if desc_res.error:
            return None, desc_res.error

        columns: list[tuple[str, str]] = []
        comments: dict[str, str] = {}
        # Detect if 3rd column is Impala/Hive 'comment' (vs DuckDB 'null' = YES/NO)
        col3_header = desc_res.columns[2].lower() if len(desc_res.columns) > 2 else ""
        is_comment_col = "comment" in col3_header or (conn.dialect == "hive" and len(desc_res.columns) > 2)

        for row in desc_res.rows:
            if not row:
                continue
            cname = str(row[0]).strip()
            ctype = str(row[1]).strip() if len(row) > 1 else "UNKNOWN"
            if cname and not cname.startswith("#"):
                columns.append((cname, ctype))
                if is_comment_col and len(row) > 2 and row[2] is not None:
                    cmt = str(row[2]).strip()
                    if cmt and cmt.upper() not in _DUCKDB_NULL_FLAGS and cmt.lower() != "none":
                        comments[cname] = cmt[:120]

        samples: dict[str, list[str]] = {}
        sample_pool: dict[str, list[str]] = {}
        distinct_ratios: dict[str, float] = {}
        try:
            # Safe O(1) LIMIT 20 sample: show 2 samples to LLM, keep up to 20 locally for join discovery
            samp_res = conn.execute(f"SELECT * FROM {quoted} LIMIT 20", max_rows=20, timeout_seconds=timeout_seconds)
            if not samp_res.error and samp_res.columns and samp_res.rows:
                for col_idx, col_name in enumerate(samp_res.columns):
                    seen: list[str] = []
                    non_null_cnt = 0
                    uniq_raw: set[str] = set()
                    for r in samp_res.rows:
                        if col_idx < len(r) and r[col_idx] is not None:
                            raw_s = str(r[col_idx]).strip()
                            if raw_s:
                                non_null_cnt += 1
                                uniq_raw.add(raw_s)
                            v = _compact_val(r[col_idx])
                            if v and v not in seen:
                                seen.append(v)
                    if non_null_cnt >= 5:
                        distinct_ratios[str(col_name)] = round(len(uniq_raw) / non_null_cnt, 3)
                    if seen:
                        samples[str(col_name)] = seen[:2]
                        sample_pool[str(col_name)] = seen
        except Exception:
            pass

        prof = TableProfile(
            table=table_name,
            columns=columns,
            comments=comments,
            samples=samples,
            sample_pool=sample_pool,
            cached_at=time.time(),
            from_cache=False,
            distinct_ratios=distinct_ratios,
        )
        self.save(prof)
        if conn.dialect == "hive" and not prof.recent_partitions:
            col_names_low = {c.lower() for c, _ in prof.columns}
            if col_names_low & {"dt", "pt", "stat_dt", "biz_date", "part_dt"}:
                try:
                    prof.recent_partitions = conn.show_partitions(table_name, limit=5, timeout_seconds=10.0)
                except Exception:
                    pass
        return prof, None
