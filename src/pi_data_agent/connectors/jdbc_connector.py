"""JDBC connector (Impala etc.) via JayDeBeApi + JPype. Driver JAR is user-provided."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .base import ColumnInfo, DataConnector, QueryResult, TableInfo


class JdbcConnector(DataConnector):
    dialect = "hive"  # Impala SQL is close enough for sqlglot read

    def __init__(
        self,
        jdbc_url: str,
        driver_class: str,
        driver_jar: str,
        user: str | None = None,
        password: str | None = None,
        extra_jars: list[str] | None = None,
        java_home: str | None = None,
    ):
        if java_home:
            os.environ["JAVA_HOME"] = java_home
            # Prefer bundled JRE binaries on PATH for JPype
            bin_dir = str(Path(java_home) / "bin")
            os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")

        jars = [driver_jar, *(extra_jars or [])]
        missing = [j for j in jars if not Path(j).exists()]
        if missing:
            raise FileNotFoundError(
                "JDBC driver JAR not found: "
                + ", ".join(missing)
                + ". Place the vendor Impala JDBC driver under the configured path "
                + "(see README). It is not redistributed with this package."
            )

        try:
            import jaydebeapi  # type: ignore
        except ImportError as e:
            raise ImportError("Install JDBC extras: pip install 'pi-data-agent[jdbc]'") from e

        self._conn = jaydebeapi.connect(
            driver_class,
            jdbc_url,
            [user or "", password or ""],
            jars,
        )
        self._jdbc_url = jdbc_url

    def list_tables(self) -> list[TableInfo]:
        cur = self._conn.cursor()
        try:
            # Impala / Hive style
            cur.execute("SHOW TABLES")
            names = [r[0] if not isinstance(r[0], tuple) else r[0][0] for r in cur.fetchall()]
        except Exception:  # noqa: BLE001
            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'default'")
            names = [r[0] for r in cur.fetchall()]
        tables: list[TableInfo] = []
        for name in names:
            cols = self._describe(name)
            tables.append(TableInfo(name=str(name), columns=cols))
        cur.close()
        return tables

    def _describe(self, table: str) -> list[ColumnInfo]:
        cur = self._conn.cursor()
        try:
            cur.execute(f"DESCRIBE {table}")
            rows = cur.fetchall()
            cols: list[ColumnInfo] = []
            for row in rows:
                # DESCRIBE typically: name, type, comment
                if not row or row[0] is None:
                    continue
                cname = str(row[0]).strip()
                if not cname or cname.startswith("#"):
                    break
                ctype = str(row[1]) if len(row) > 1 else "string"
                cols.append(ColumnInfo(name=cname, data_type=ctype))
            return cols
        finally:
            cur.close()

    def execute(self, sql: str, max_rows: int = 100, timeout_seconds: float | None = None) -> QueryResult:
        cur = self._conn.cursor()
        try:
            cur.execute(sql)
            if cur.description is None:
                return QueryResult(columns=[], rows=[], sql=sql)
            columns = [d[0] for d in cur.description]
            rows: list[list[Any]] = []
            truncated = False
            while len(rows) < max_rows + 1:
                row = cur.fetchone()
                if row is None:
                    break
                rows.append(list(row))
            if len(rows) > max_rows:
                truncated = True
                rows = rows[:max_rows]
            return QueryResult(columns=columns, rows=rows, truncated=truncated, sql=sql)
        except Exception as e:  # noqa: BLE001
            return QueryResult(columns=[], rows=[], sql=sql, error=str(e))
        finally:
            cur.close()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass
