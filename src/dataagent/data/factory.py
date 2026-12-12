"""Factory to construct DataConnector from ProjectConfig."""

from __future__ import annotations

import os

from ..config import ProjectConfig
from .base import DataConnector
from .duckdb_conn import DuckDBConnector


def open_connector(cfg: ProjectConfig) -> DataConnector:
    root = cfg.root_path()
    if not cfg.sources:
        paths: list[str] = []
        data_dir = root / "data"
        if data_dir.exists():
            paths.append(str(data_dir))
        sample = root / "examples" / "sample_data"
        if sample.exists():
            paths.append(str(sample))
        return DuckDBConnector(paths=paths, read_only=False)

    file_paths: list[str] = []
    duckdb_file: str | None = None
    jdbc_src = None

    for src in cfg.sources:
        if src.type in {"files", "duckdb"}:
            for p in src.paths:
                resolved = cfg.resolve_path(p)
                if resolved is not None:
                    file_paths.append(str(resolved))
            if src.database:
                db = cfg.resolve_path(src.database)
                if db is not None:
                    duckdb_file = str(db)
        elif src.type in {"impala", "jdbc"}:
            jdbc_src = src

    if jdbc_src is not None:
        from .impala_conn import ImpalaJdbcConnector, KerberosFiles

        if not jdbc_src.jdbc_url:
            raise ValueError("Impala/JDBC 数据源缺少 jdbc_url")
        jar = cfg.resolve_path(jdbc_src.driver_jar)
        extra = [str(cfg.resolve_path(j)) for j in jdbc_src.extra_jars if cfg.resolve_path(j)]
        java_home = str(cfg.resolve_path(cfg.java_home)) if cfg.java_home else None

        krb_files: KerberosFiles | None = None
        if jdbc_src.auth_mech == "kerberos" or jdbc_src.kerberos is not None:
            kc = jdbc_src.kerberos
            if kc is None:
                raise ValueError("auth_mech=kerberos 时必须提供 kerberos 配置段")
            krb_files = KerberosFiles(
                krb5_conf=cfg.resolve_path(kc.krb5_conf),
                keytab=cfg.resolve_path(kc.keytab),
                principal=kc.principal,
                jaas_conf=cfg.resolve_path(kc.jaas_conf),
                jaas_entry=kc.jaas_entry,
                use_ticket_cache=kc.use_ticket_cache,
                use_subject_creds_only=kc.use_subject_creds_only,
            )

        return ImpalaJdbcConnector(
            jdbc_url=jdbc_src.jdbc_url,
            driver_class=jdbc_src.driver_class,
            driver_jar=str(jar),
            user=jdbc_src.user,
            password=os.environ.get(jdbc_src.password_env),
            extra_jars=extra,
            java_home=java_home,
            kerberos=krb_files,
            jvm_args=jdbc_src.jvm_args,
            runtime_dir=cfg.root_path() / ".dataagent",
        )

    return DuckDBConnector(
        paths=file_paths,
        database=duckdb_file,
        read_only=bool(duckdb_file and not file_paths),
    )
