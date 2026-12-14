"""Impala / Hive JDBC connector with Kerberos file authentication (krb5.conf + keytab + JAAS)."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import DataConnector, QueryResult


@dataclass
class KerberosFiles:
    krb5_conf: Path | None = None
    keytab: Path | None = None
    principal: str | None = None
    jaas_conf: Path | None = None
    jaas_entry: str = "Client"
    use_ticket_cache: bool = False
    use_subject_creds_only: bool = False


def render_jaas_content(krb: KerberosFiles) -> str:
    """Render a standard Krb5LoginModule JAAS config (compatible with JDK 8 & Cloudera Impala JDBC)."""
    opts: list[str] = ["  com.sun.security.auth.module.Krb5LoginModule required"]
    if krb.keytab is not None:
        # Forward slashes work reliably in Java JAAS on Windows 10 and Linux
        kt = krb.keytab.resolve().as_posix()
        opts.append("  useKeyTab=true")
        opts.append(f'  keyTab="{kt}"')
        opts.append("  storeKey=true")
    if krb.principal:
        opts.append(f'  principal="{krb.principal}"')
    opts.append(f"  useTicketCache={'true' if krb.use_ticket_cache else 'false'}")
    opts.append("  doNotPrompt=true;")
    body = "\n".join(opts)

    entries = [krb.jaas_entry]
    if "com.sun.security.jgss.initiate" not in entries:
        entries.append("com.sun.security.jgss.initiate")
    return "\n\n".join(f"{name} {{\n{body}\n}};" for name in entries) + "\n"


def build_kerberos_jvm_args(
    krb: KerberosFiles,
    runtime_dir: Path | None = None,
) -> tuple[list[str], Path | None]:
    """Validate Kerberos files and build JVM -D properties. Returns (jvm_args, generated_jaas_path)."""
    args: list[str] = []
    generated_jaas: Path | None = None

    if krb.krb5_conf is not None:
        if not krb.krb5_conf.is_file():
            raise FileNotFoundError(f"未找到 krb5.conf 文件: {krb.krb5_conf}")
        args.append(f"-Djava.security.krb5.conf={krb.krb5_conf.resolve().as_posix()}")

    if krb.keytab is not None and not krb.keytab.is_file():
        raise FileNotFoundError(f"未找到 keytab 文件: {krb.keytab}")

    if krb.jaas_conf is not None:
        if not krb.jaas_conf.is_file():
            raise FileNotFoundError(f"未找到 jaas.conf 文件: {krb.jaas_conf}")
        jaas_path = krb.jaas_conf.resolve()
    elif krb.keytab is not None or krb.use_ticket_cache:
        if krb.keytab is not None and not krb.principal:
            raise ValueError("使用 keytab 认证时必须配置 kerberos.principal（例如 user@REALM.COM）")
        jaas_text = render_jaas_content(krb)
        if runtime_dir is not None:
            runtime_dir.mkdir(parents=True, exist_ok=True)
            jaas_path = (runtime_dir / "impala_jaas.conf").resolve()
            jaas_path.write_text(jaas_text, encoding="utf-8")
        else:
            fd, tmp = tempfile.mkstemp(prefix="dataagent_jaas_", suffix=".conf")
            os.close(fd)
            jaas_path = Path(tmp).resolve()
            jaas_path.write_text(jaas_text, encoding="utf-8")
            generated_jaas = jaas_path
    else:
        jaas_path = None

    if jaas_path is not None:
        args.append(f"-Djava.security.auth.login.config={jaas_path.as_posix()}")

    args.append(
        f"-Djavax.security.auth.useSubjectCredsOnly={'true' if krb.use_subject_creds_only else 'false'}"
    )
    return args, generated_jaas


class ImpalaJdbcConnector(DataConnector):
    dialect = "hive"

    def __init__(
        self,
        jdbc_url: str,
        driver_class: str,
        driver_jar: str,
        user: str | None = None,
        password: str | None = None,
        extra_jars: list[str] | None = None,
        java_home: str | None = None,
        kerberos: KerberosFiles | None = None,
        jvm_args: list[str] | None = None,
        runtime_dir: Path | None = None,
    ):
        self._generated_jaas: Path | None = None

        if java_home:
            os.environ["JAVA_HOME"] = java_home
            bin_dir = str(Path(java_home) / "bin")
            os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")

        jars = [driver_jar, *(extra_jars or [])]
        missing = [j for j in jars if not Path(j).exists()]
        if missing:
            raise FileNotFoundError(
                "未找到 JDBC 驱动 JAR: "
                + ", ".join(missing)
                + "。请将厂商 Impala JDBC 驱动放至 drivers/ 目录（不随包分发）。"
            )

        all_jvm_args = list(jvm_args or [])
        if kerberos is not None:
            krb_args, self._generated_jaas = build_kerberos_jvm_args(kerberos, runtime_dir=runtime_dir)
            all_jvm_args.extend(krb_args)

        try:
            import jpype  # type: ignore[import-untyped]
            import jaydebeapi  # type: ignore[import-untyped]
        except ImportError as e:
            raise ImportError("请安装 JDBC 依赖: pip install 'dataagent[jdbc]'") from e

        # Start JVM explicitly with Kerberos -D properties & classpath BEFORE jaydebeapi connects
        if not jpype.isJVMStarted():
            jpype.startJVM(
                jpype.getDefaultJVMPath(),
                *all_jvm_args,
                classpath=[str(Path(j).resolve()) for j in jars],
                convertStrings=True,
            )

        creds = None if kerberos is not None else [user or "", password or ""]
        self._conn = jaydebeapi.connect(
            driver_class,
            jdbc_url,
            creds,
            jars,
        )
        # Serialize queries on this Impala JDBC connection so concurrent LLM tool calls
        # never flood Admission Control pools (e.g. root.risk_group).
        self._exec_lock = threading.Lock()

    def list_table_names(self) -> list[str]:
        res = self.execute("SHOW TABLES", max_rows=500, timeout_seconds=15.0)
        if res.error:
            return []
        return [str(r[0]) for r in res.rows if r and r[0] is not None]

    def show_partitions(
        self,
        table_name: str,
        limit: int = 30,
        timeout_seconds: float = 15.0,
    ) -> list[str]:
        """Fetch partition values via Impala metadata-only SHOW PARTITIONS (zero table scan)."""
        tbl = table_name.strip().strip("`")
        if not tbl:
            return []
        res = self.execute(f"SHOW PARTITIONS {tbl}", max_rows=5000, timeout_seconds=timeout_seconds)
        if res.error or not res.rows:
            return []
        vals: list[str] = []
        for row in res.rows:
            if not row or row[0] is None:
                continue
            v = str(row[0]).strip()
            if not v or v.lower() == "total":
                continue
            vals.append(v)
        return vals[-limit:] if limit > 0 else vals

    def execute(
        self,
        sql: str,
        max_rows: int = 1000,
        timeout_seconds: float | None = 30.0,
    ) -> QueryResult:
        lock = getattr(self, "_exec_lock", None)
        if lock is not None:
            lock.acquire()
        t0 = time.perf_counter()
        jconn = getattr(self._conn, "jconn", None)
        try:
            # Prefer native JDBC Statement so setQueryTimeout() is enforced BEFORE execute()
            if jconn is not None and hasattr(jconn, "createStatement"):
                stmt = jconn.createStatement()
                rs = None
                try:
                    if timeout_seconds and timeout_seconds > 0:
                        try:
                            stmt.setQueryTimeout(max(1, int(timeout_seconds)))
                        except Exception:
                            pass
                    timed_out = threading.Event()
                    watchdog: threading.Timer | None = None
                    if timeout_seconds and timeout_seconds > 0 and hasattr(stmt, "cancel"):
                        def _cancel_on_timeout() -> None:
                            timed_out.set()
                            try:
                                stmt.cancel()
                            except Exception:
                                pass
                        watchdog = threading.Timer(float(timeout_seconds), _cancel_on_timeout)
                        watchdog.daemon = True
                        watchdog.start()
                    try:
                        has_rs = stmt.execute(sql)
                    except Exception as _exec_exc:
                        if timed_out.is_set():
                            raise TimeoutError(
                                f"SQL 超过 {int(timeout_seconds or 30)}s 未返回，客户端看门狗已触发 stmt.cancel() 释放资源"
                            ) from _exec_exc
                        raise
                    finally:
                        if watchdog is not None:
                            watchdog.cancel()
                    if not has_rs:
                        return QueryResult(columns=[], rows=[], sql=sql, elapsed_ms=(time.perf_counter() - t0) * 1000)
                    rs = stmt.getResultSet()
                    if rs is None:
                        return QueryResult(columns=[], rows=[], sql=sql, elapsed_ms=(time.perf_counter() - t0) * 1000)
                    meta = rs.getMetaData()
                    col_cnt = int(meta.getColumnCount())
                    columns = [str(meta.getColumnLabel(i) or meta.getColumnName(i)) for i in range(1, col_cnt + 1)]
                    rows: list[list[Any]] = []
                    truncated = False
                    while len(rows) < max_rows + 1 and rs.next():
                        row_vals: list[Any] = []
                        for i in range(1, col_cnt + 1):
                            val = rs.getObject(i)
                            if val is not None and not isinstance(val, (int, float, bool, str)):
                                val = str(val)
                            row_vals.append(val)
                        rows.append(row_vals)
                    if len(rows) > max_rows:
                        truncated = True
                        rows = rows[:max_rows]
                    return QueryResult(
                        columns=columns,
                        rows=rows,
                        sql=sql,
                        truncated=truncated,
                        elapsed_ms=(time.perf_counter() - t0) * 1000,
                    )
                finally:
                    if rs is not None:
                        try:
                            rs.close()
                        except Exception:
                            pass
                    try:
                        stmt.close()
                    except Exception:
                        pass

            # Fallback to DB-API cursor (e.g. unit-test mocks without jconn)
            cur = self._conn.cursor()
            try:
                if timeout_seconds and timeout_seconds > 0:
                    stmt = getattr(cur, "_prep", None)
                    if stmt is not None and hasattr(stmt, "setQueryTimeout"):
                        try:
                            stmt.setQueryTimeout(max(1, int(timeout_seconds)))
                        except Exception:
                            pass
                cur.execute(sql)
                if cur.description is None:
                    return QueryResult(columns=[], rows=[], sql=sql, elapsed_ms=(time.perf_counter() - t0) * 1000)
                columns = [str(d[0]) for d in cur.description]
                rows = []
                truncated = False
                while len(rows) < max_rows + 1:
                    row = cur.fetchone()
                    if row is None:
                        break
                    rows.append(list(row))
                if len(rows) > max_rows:
                    truncated = True
                    rows = rows[:max_rows]
                return QueryResult(
                    columns=columns,
                    rows=rows,
                    sql=sql,
                    truncated=truncated,
                    elapsed_ms=(time.perf_counter() - t0) * 1000,
                )
            finally:
                try:
                    cur.close()
                except Exception:
                    pass
        except Exception as e:
            return QueryResult(
                columns=[],
                rows=[],
                sql=sql,
                elapsed_ms=(time.perf_counter() - t0) * 1000,
                error=str(e),
            )
        finally:
            if lock is not None:
                lock.release()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
        if self._generated_jaas and self._generated_jaas.exists():
            try:
                self._generated_jaas.unlink()
            except OSError:
                pass
