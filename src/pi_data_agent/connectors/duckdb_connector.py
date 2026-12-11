"""DuckDB connector for CSV / Parquet / SQLite / DuckDB files."""

from __future__ import annotations

import csv
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import duckdb

from .base import ColumnInfo, DataConnector, QueryResult, TableInfo


_IDENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def _safe_alias(path: Path) -> str:
    name = path.stem
    name = re.sub(r'[^A-Za-z0-9_]', '_', name)
    if not name or name[0].isdigit():
        name = 't_' + name
    return name.lower()


class DuckDBConnector(DataConnector):
    dialect = 'duckdb'

    def __init__(self, paths: list[str] | None = None, database: str | None = None, read_only: bool = True):
        self._paths = [str(Path(p).expanduser().resolve()) for p in (paths or [])]
        self._database = database
        config: dict[str, Any] = {}
        if read_only and database:
            config['access_mode'] = 'READ_ONLY'
        db_path = database or ':memory:'
        self._con = duckdb.connect(db_path, config=config)
        self._attached: dict[str, str] = {}
        self._bootstrap_files()
        try:
            self._con.execute('SET enable_external_access=false')
        except Exception:  # noqa: BLE001
            pass

    def _bootstrap_files(self) -> None:
        for raw in self._paths:
            p = Path(raw)
            if p.is_dir():
                for child in sorted(p.rglob('*')):
                    if child.suffix.lower() in {'.csv', '.parquet', '.pq', '.sqlite', '.db', '.duckdb'}:
                        self._attach_file(child)
            elif p.exists():
                self._attach_file(p)

    def _unique_alias(self, base: str) -> str:
        alias = base
        i = 2
        while alias in self._attached:
            alias = '%s_%d' % (base, i)
            i += 1
        return alias

    def _materialize_from_csv_file(self, alias: str, csv_path: str) -> None:
        path_sql = csv_path.replace("'", "''")
        self._con.execute(
            "CREATE TABLE %s AS SELECT * FROM read_csv_auto('%s', header=true)" % (alias, path_sql)
        )

    def _attach_file(self, path: Path) -> None:
        base = _safe_alias(path)
        if base in self._attached and path.suffix.lower() not in {'.sqlite', '.db'}:
            return
        alias = self._unique_alias(base)
        suffix = path.suffix.lower()
        path_sql = str(path).replace("'", "''")
        if suffix == '.csv':
            self._materialize_from_csv_file(alias, str(path))
            self._attached[alias] = str(path)
        elif suffix in {'.parquet', '.pq'}:
            self._con.execute("CREATE TABLE %s AS SELECT * FROM read_parquet('%s')" % (alias, path_sql))
            self._attached[alias] = str(path)
        elif suffix in {'.sqlite', '.db'}:
            self._import_sqlite(path)
        elif suffix == '.duckdb':
            return

    def _import_sqlite(self, path: Path) -> None:
        sconn = sqlite3.connect(str(path))
        try:
            tables = sconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for (tname,) in tables:
                view = tname.lower()
                if not _IDENT.match(view):
                    view = _safe_alias(Path(tname))
                view = self._unique_alias(view)
                colinfo = sconn.execute('PRAGMA table_info("%s")' % tname.replace('"', '""')).fetchall()
                colnames = [c[1] for c in colinfo]
                if not colnames:
                    continue
                rows = sconn.execute('SELECT * FROM "%s"' % tname.replace('"', '""')).fetchall()
                try:
                    import pyarrow as pa

                    if rows:
                        table = pa.Table.from_pylist([dict(zip(colnames, r)) for r in rows])
                    else:
                        table = pa.Table.from_arrays([pa.array([]) for _ in colnames], names=colnames)
                    self._con.register('_tmp_sqlite_import', table)
                    self._con.execute('CREATE TABLE %s AS SELECT * FROM _tmp_sqlite_import' % view)
                    self._con.unregister('_tmp_sqlite_import')
                except Exception:
                    fd, tmp = tempfile.mkstemp(suffix='.csv')
                    os.close(fd)
                    try:
                        with open(tmp, 'w', encoding='utf-8', newline='') as f:
                            w = csv.writer(f)
                            w.writerow(colnames)
                            w.writerows(rows)
                        self._materialize_from_csv_file(view, tmp)
                    finally:
                        os.unlink(tmp)
                self._attached[view] = str(path)
        finally:
            sconn.close()

    def list_tables(self) -> list[TableInfo]:
        rows = self._con.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'main' AND table_type IN ('BASE TABLE', 'VIEW')
            ORDER BY table_name
            """
        ).fetchall()
        tables: list[TableInfo] = []
        for (name,) in rows:
            cols = self._con.execute(
                """
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema='main' AND table_name=?
                ORDER BY ordinal_position
                """,
                [name],
            ).fetchall()
            tables.append(
                TableInfo(
                    name=name,
                    columns=[
                        ColumnInfo(name=c, data_type=dt, nullable=(n == 'YES'))
                        for c, dt, n in cols
                    ],
                )
            )
        return tables

    def execute(self, sql: str, max_rows: int = 100, timeout_seconds: float | None = None) -> QueryResult:
        # Defense in depth beyond sql_guard
        low = (sql or '').strip().lower()
        soft_block = ('attach ', 'detach ', 'pragma ', 'copy ', 'install ', 'load ', 'export ')
        if any(low.startswith(p) or ('; '+p) in (' '+low) for p in soft_block) or 'read_csv' in low or 'read_parquet' in low:
            return QueryResult(columns=[], rows=[], sql=sql, error='Blocked by DuckDB connector policy: potentially unsafe statement')
        try:
            cur = self._con.execute(sql)
            description = cur.description or []
            columns = [d[0] for d in description]
            rows = cur.fetchmany(max_rows + 1)
            truncated = len(rows) > max_rows
            rows = rows[:max_rows]
            return QueryResult(columns=columns, rows=[list(r) for r in rows], truncated=truncated, sql=sql)
        except Exception as e:  # noqa: BLE001
            return QueryResult(columns=[], rows=[], sql=sql, error=str(e))

    def close(self) -> None:
        self._con.close()
