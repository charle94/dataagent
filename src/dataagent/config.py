"""Configuration models and loader for dataagent (zero hardcoded system paths)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

DEFAULT_CONFIG_NAME = "dataagent.yaml"


class ModelConfig(BaseModel):
    base_url: str = "https://api.deepseek.com/v1"
    api_key_env: str = "DEEPSEEK_API_KEY"
    api_key: str | None = None
    model: str = "deepseek-chat"
    temperature: float = 0.1
    max_tokens: int = 8192
    timeout_seconds: float = 300.0
    stream: bool = True
    # Only sent when provider_style == "deepseek" (avoids 400 on standard OpenAI/vLLM/Ollama)
    provider_style: Literal["openai", "deepseek"] = "openai"
    thinking_enabled: bool = False
    reasoning_effort: Literal["low", "medium", "high", "max"] | None = None

    def resolve_api_key(self) -> str | None:
        if self.api_key:
            return self.api_key
        return (
            os.environ.get(self.api_key_env)
            or os.environ.get("DATAAGENT_API_KEY")
            or os.environ.get("DEEPSEEK_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
        )


class LimitsConfig(BaseModel):
    max_sql_rows: int = 1000
    preview_rows: int = 20
    sql_timeout_seconds: float = 30.0
    max_tool_calls_per_turn: int = 40
    max_sql_calls_per_turn: int = 25
    compaction_enabled: bool = True
    context_window: int = 256_000
    reserve_tokens: int = 16_384
    keep_recent_tokens: int = 32_000
    max_context_messages: int = 200
    compact_keep_recent: int = 32
    enable_python: bool = True
    python_timeout_seconds: float = 60.0
    max_python_calls_per_turn: int = 15


class KerberosConfig(BaseModel):
    krb5_conf: str | None = None  # e.g. drivers/krb5.conf
    keytab: str | None = None  # e.g. drivers/user.keytab
    principal: str | None = None  # e.g. user@REALM.COM
    jaas_conf: str | None = None  # optional; auto-generated if keytab+principal provided
    jaas_entry: str = "Client"  # Cloudera JDBC commonly uses 'Client' or 'com.sun.security.jgss.initiate'
    use_ticket_cache: bool = False
    use_subject_creds_only: bool = False


class SourceConfig(BaseModel):
    type: Literal["files", "duckdb", "impala", "jdbc"] = "files"
    paths: list[str] = Field(default_factory=list)
    database: str | None = None
    # JDBC / Impala fields
    jdbc_url: str | None = None
    driver_class: str = "com.cloudera.impala.jdbc.Driver"
    driver_jar: str = "drivers/ImpalaJDBC42.jar"
    extra_jars: list[str] = Field(default_factory=list)
    auth_mech: Literal["none", "user_password", "kerberos"] = "none"
    user: str | None = None
    password_env: str = "IMPALA_PASSWORD"
    kerberos: KerberosConfig | None = None
    jvm_args: list[str] = Field(default_factory=list)


class ProjectConfig(BaseModel):
    project_dir: str = "."
    ontology_dir: str = "ontology"
    history_dir: str | None = "history"
    skills_dir: str | None = "skills"
    outputs_dir: str = "outputs"
    sessions_dir: str = ".dataagent/sessions"
    model: ModelConfig = Field(default_factory=ModelConfig)
    sources: list[SourceConfig] = Field(default_factory=list)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    java_home: str | None = None

    def root_path(self) -> Path:
        return Path(self.project_dir).expanduser().resolve()

    def resolve_path(self, rel_or_abs: str | None) -> Path | None:
        if not rel_or_abs:
            return None
        p = Path(rel_or_abs).expanduser()
        if p.is_absolute():
            return p.resolve()
        return (self.root_path() / p).resolve()

    def ontology_path(self) -> Path:
        return self.resolve_path(self.ontology_dir) or (self.root_path() / "ontology")

    def history_path(self) -> Path | None:
        return self.resolve_path(self.history_dir)

    def skills_path(self) -> Path | None:
        return self.resolve_path(self.skills_dir)

    def outputs_path(self) -> Path:
        return self.resolve_path(self.outputs_dir) or (self.root_path() / "outputs")

    def sessions_path(self) -> Path:
        return self.resolve_path(self.sessions_dir) or (self.root_path() / ".dataagent" / "sessions")


def load_config(path: str | Path | None = None, project_dir: str | Path | None = None) -> ProjectConfig:
    cfg_path = Path(path).expanduser() if path else None
    if cfg_path is None:
        base = Path(project_dir).expanduser() if project_dir else Path.cwd()
        candidate = base / DEFAULT_CONFIG_NAME
        if candidate.exists():
            cfg_path = candidate
        else:
            cfg = ProjectConfig(project_dir=str(base.resolve()))
            load_local_secrets(cfg.root_path())
            return cfg

    raw: dict[str, Any] = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if project_dir is not None:
        raw["project_dir"] = str(Path(project_dir).expanduser().resolve())
    elif "project_dir" not in raw:
        raw["project_dir"] = str(cfg_path.resolve().parent)
    cfg = ProjectConfig.model_validate(raw)
    load_local_secrets(cfg.root_path())
    return cfg


def save_config(cfg: ProjectConfig, path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    dump = cfg.model_dump()
    dump["model"]["api_key"] = None  # Never persist secrets to disk
    p.write_text(yaml.safe_dump(dump, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _secrets_file(project_dir: Path) -> Path:
    return project_dir.expanduser().resolve() / ".dataagent" / "secrets.json"


def load_local_secrets(project_dir: Path) -> dict[str, str]:
    """Load local persisted secrets from .dataagent/secrets.json into os.environ (env takes precedence)."""
    sf = _secrets_file(project_dir)
    if not sf.is_file():
        return {}
    try:
        data = json.loads(sf.read_text(encoding="utf-8"))
    except Exception:
        return {}
    loaded: dict[str, str] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                loaded[k] = v.strip()
                os.environ.setdefault(k, v.strip())
    return loaded


def save_local_secret(project_dir: Path, env_name: str, value: str) -> Path:
    """Persist an API key into .dataagent/secrets.json (outside dataagent.yaml) and set in os.environ."""
    sf = _secrets_file(project_dir)
    sf.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, str] = {}
    if sf.is_file():
        try:
            raw = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
        except Exception:
            existing = {}
    clean = value.strip()
    existing[env_name] = clean
    existing["DATAAGENT_API_KEY"] = clean
    sf.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    os.environ[env_name] = clean
    os.environ["DATAAGENT_API_KEY"] = clean
    return sf
