"""Impala / Hive JDBC connector with Kerberos file authentication (krb5.conf + keytab + JAAS)."""

from __future__ import annotations

import os
import tempfile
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

    def list_table_names(self) -> list[str]:
        res = self.execute("SHOW TABLES", max_rows=500, timeout_seconds=15.0)
        if res.error:
            return []
        return [str(r[0]) for r in res.rows if r and r[0] is not None]

    def execute(
        self,
        sql: str,
        max_rows: int = 1000,
        timeout_seconds: float | None = 30.0,
    ) -> QueryResult:
        t0 = time.perf_counter()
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
            return QueryResult(
                columns=columns,
                rows=rows,
                sql=sql,
                truncated=truncated,
                elapsed_ms=(time.perf_counter() - t0) * 1000,
            )
        except Exception as e:
            return QueryResult(
                columns=[],
                rows=[],
                sql=sql,
                elapsed_ms=(time.perf_counter() - t0) * 1000,
                error=str(e),
            )
        finally:
            try:
                cur.close()
            except Exception:
                pass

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
