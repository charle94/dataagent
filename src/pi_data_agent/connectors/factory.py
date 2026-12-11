"""Build connectors from config sources."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import ProjectConfig
from .base import DataConnector
from .duckdb_connector import DuckDBConnector


def open_connector(cfg: ProjectConfig) -> DataConnector:
    sources = cfg.sources or []
    if not sources:
        # default: examples/sample_data under project
        sample = Path(cfg.project_dir) / "examples" / "sample_data"
        paths = [str(sample)] if sample.exists() else []
        return DuckDBConnector(paths=paths, read_only=False)

    # Prefer first source; if multiple file sources, merge paths into one DuckDB
    file_paths: list[str] = []
    duckdb_file: str | None = None
    jdbc_sources: list[dict[str, Any]] = []

    for src in sources:
        stype = (src.get("type") or "").lower()
        if stype in {"duckdb", "files", "csv", "parquet", "sqlite"}:
            paths = src.get("paths") or []
            for p in paths:
                pp = Path(p)
                if not pp.is_absolute():
                    pp = Path(cfg.project_dir) / pp
                file_paths.append(str(pp))
            if src.get("database"):
                db = Path(src["database"])
                if not db.is_absolute():
                    db = Path(cfg.project_dir) / db
                duckdb_file = str(db)
        elif stype in {"impala", "jdbc"}:
            jdbc_sources.append(src)
        else:
            raise ValueError(f"Unknown source type: {stype}")

    if jdbc_sources and not file_paths:
        src = jdbc_sources[0]
        from .jdbc_connector import JdbcConnector

        jar = src.get("driver_jar", "drivers/ImpalaJDBC42.jar")
        jar_path = Path(jar)
        if not jar_path.is_absolute():
            jar_path = Path(cfg.project_dir) / jar_path
        extra = []
        for j in src.get("extra_jars") or []:
            jp = Path(j)
            if not jp.is_absolute():
                jp = Path(cfg.project_dir) / jp
            extra.append(str(jp))
        password = None
        env_name = src.get("password_env") or "IMPALA_PASSWORD"
        import os

        password = os.environ.get(env_name)
        java_home = cfg.java_home
        if java_home and not Path(java_home).is_absolute():
            java_home = str(Path(cfg.project_dir) / java_home)
        return JdbcConnector(
            jdbc_url=src["jdbc_url"],
            driver_class=src.get("driver_class") or "com.cloudera.impala.jdbc.Driver",
            driver_jar=str(jar_path),
            user=src.get("user"),
            password=password,
            extra_jars=extra,
            java_home=java_home,
        )

    # File-backed DuckDB (bootstrap needs external access briefly)
    return DuckDBConnector(paths=file_paths, database=duckdb_file, read_only=False)
