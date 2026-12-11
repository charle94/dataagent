"""DuckDB connector for CSV / Parquet / SQLite / DuckDB files with strict isolation & timeout."""

from __future__ import annotations

import csv
import os
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import duckdb

from .base import DataConnector, QueryResult

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SUPPORTED_FILES = {".csv", ".parquet", ".pq", ".sqlite", ".db"}



def _sniff_csv_delim(path: Path) -> str | None:
    """Detect tab-separated files saved with a .csv extension (common in real data lakes)."""
    try:
        with path.open("rb") as f:
            first_line = f.readline(4096).decode("utf-8", errors="ignore").strip()
        if "\t" in first_line and "," not in first_line:
            return "\t"
    except Exception:
        pass
    return None


def _safe_alias(path: Path) -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "_", path.stem)
    if not name or name[0].isdigit():
        name = "t_" + name
    return name.lower()


class DuckDBConnector(DataConnector):
    dialect = "duckdb"

    def __init__(
        self,
        paths: list[str] | None = None,
        database: str | None = None,
        read_only: bool = True,
    ):
        self._paths = [str(Path(p).expanduser().resolve()) for p in (paths or [])]
        config: dict[str, Any] = {}
        if read_only and database:
            config["access_mode"] = "READ_ONLY"
        self._con = duckdb.connect(database or ":memory:", config=config)
        self._attached: dict[str, str] = {}
        self._exec_lock = threading.Lock()
        try:
            self._bootstrap_files()
            # Mandatory defense-in-depth: never silently ignore failure
            self._con.execute("SET enable_external_access=false")
        except Exception:
            self._con.close()
            raise

    def _unique_alias(self, base: str) -> str:
        alias = base
        idx = 2
        while alias in self._attached:
            alias = f"{base}_{idx}"
            idx += 1
        return alias

    def _bootstrap_files(self) -> None:
        for raw in self._paths:
            p = Path(raw)
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_file() and child.suffix.lower() in _SUPPORTED_FILES:
                        self._load_file(child)
            elif p.is_file() and p.suffix.lower() in _SUPPORTED_FILES:
                self._load_file(p)

    def _load_file(self, path: Path) -> None:
        suffix = path.suffix.lower()
        base = _safe_alias(path)
        if suffix in {".sqlite", ".db"}:
            self._import_sqlite(path)
            return
        if base in self._attached:
            return
        alias = self._unique_alias(base)
        path_sql = str(path).replace("'", "''")
        if suffix == ".csv":
            delim = _sniff_csv_delim(path)
            delim_opt = ", delim='\t'" if delim == "\t" else ""
            try:
                self._con.execute(
                    f"CREATE TABLE {self.quote_ident(alias)} AS "
                    f"SELECT * FROM read_csv_auto('{path_sql}', header=true, hive_partitioning=false{delim_opt})"
                )
            except Exception:
                # Fallback for non-UTF-8 (Windows-1252 / GBK / latin-1) or slightly malformed CSVs
                loaded = False
                for enc in ("latin-1", "utf-8"):
                    try:
                        self._con.execute(
                            f"CREATE TABLE {self.quote_ident(alias)} AS "
                            f"SELECT * FROM read_csv_auto('{path_sql}', header=true, hive_partitioning=false{delim_opt}, encoding='{enc}', ignore_errors=true)"
                        )
                        loaded = True
                        break
                    except Exception:
                        continue
                if not loaded:
                    self._con.execute(
                        f"CREATE TABLE {self.quote_ident(alias)} AS "
                        f"SELECT * FROM read_csv_auto('{path_sql}', header=true, hive_partitioning=false{delim_opt}, all_varchar=true, ignore_errors=true)"
                    )
        elif suffix in {".parquet", ".pq"}:
            self._con.execute(
                f"CREATE TABLE {self.quote_ident(alias)} AS SELECT * FROM read_parquet('{path_sql}')"
            )
        self._attached[alias] = str(path)

    def _import_sqlite(self, path: Path) -> None:
        sconn = sqlite3.connect(str(path))
        try:
            tables = sconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for (tname,) in tables:
                base = tname.lower() if _IDENT_RE.match(tname) else _safe_alias(Path(tname))
                alias = self._unique_alias(base)
                escaped_t = tname.replace('"', '""')
                colinfo = sconn.execute(f'PRAGMA table_info("{escaped_t}")').fetchall()
                colnames = [c[1] for c in colinfo]
                if not colnames:
                    continue
                rows = sconn.execute(f'SELECT * FROM "{escaped_t}"').fetchall()
                try:
                    import pyarrow as pa

                    if rows:
                        tbl = pa.Table.from_pylist([dict(zip(colnames, r)) for r in rows])
                    else:
                        tbl = pa.Table.from_arrays([pa.array([]) for _ in colnames], names=colnames)
                    self._con.register("_tmp_sqlite_tbl", tbl)
                    try:
                        self._con.execute(
                            f"CREATE TABLE {self.quote_ident(alias)} AS SELECT * FROM _tmp_sqlite_tbl"
                        )
                    finally:
                        self._con.unregister("_tmp_sqlite_tbl")
                except Exception:
                    fd, tmp = tempfile.mkstemp(suffix=".csv")
                    os.close(fd)
                    try:
                        with open(tmp, "w", encoding="utf-8", newline="") as f:
                            w = csv.writer(f)
                            w.writerow(colnames)
                            w.writerows(rows)
                        tmp_sql = tmp.replace("'", "''")
                        self._con.execute(
                            f"CREATE TABLE {self.quote_ident(alias)} AS SELECT * FROM read_csv_auto('{tmp_sql}', header=true)"
                        )
                    finally:
                        if os.path.exists(tmp):
                            os.unlink(tmp)
                self._attached[alias] = str(path)
        finally:
            sconn.close()

    def list_table_names(self) -> list[str]:
        with self._exec_lock:
            rows = self._con.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'main' AND table_type IN ('BASE TABLE', 'VIEW')
                ORDER BY table_name
                """
            ).fetchall()
        return [str(r[0]) for r in rows]

    def execute(
        self,
        sql: str,
        max_rows: int = 1000,
        timeout_seconds: float | None = 30.0,
    ) -> QueryResult:
        t0 = time.perf_counter()
        timed_out = threading.Event()

        def _interrupt() -> None:
            timed_out.set()
            try:
                self._con.interrupt()
            except Exception:
                pass

        with self._exec_lock:
            timer: threading.Timer | None = None
            if timeout_seconds and timeout_seconds > 0:
                timer = threading.Timer(timeout_seconds, _interrupt)
                timer.daemon = True
                timer.start()
            try:
                cur = self._con.execute(sql)
                desc = cur.description or []
                columns = [str(d[0]) for d in desc]
                rows = cur.fetchmany(max_rows + 1)
                truncated = len(rows) > max_rows
                rows = rows[:max_rows]
                elapsed = (time.perf_counter() - t0) * 1000
                return QueryResult(
                    columns=columns,
                    rows=[list(r) for r in rows],
                    sql=sql,
                    truncated=truncated,
                    elapsed_ms=elapsed,
                )
            except Exception as e:
                elapsed = (time.perf_counter() - t0) * 1000
                msg = (
                    f"查询超过超时限制（{timeout_seconds}s）已中断"
                    if timed_out.is_set()
                    else str(e)
                )
                return QueryResult(columns=[], rows=[], sql=sql, elapsed_ms=elapsed, error=msg)
            finally:
                if timer is not None:
                    timer.cancel()

    def close(self) -> None:
        with self._exec_lock:
            self._con.close()
