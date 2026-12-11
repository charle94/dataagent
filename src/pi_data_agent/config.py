"""Configuration loading for pi-data-agent."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


class ModelConfig(BaseModel):
    base_url: str = "http://127.0.0.1:8000/v1"
    api_key_env: str = "OPENAI_API_KEY"
    api_key: str | None = None
    model: str = "local-model"
    temperature: float = 0.1
    max_tokens: int = 65536
    timeout_seconds: float = 600.0
    # DeepSeek thinking / other OpenAI-compat reasoning controls
    reasoning_effort: Literal["low", "high", "max"] | None = "max"
    thinking_enabled: bool = True

    def resolve_api_key(self) -> str | None:
        if self.api_key:
            return self.api_key
        return (
            os.environ.get(self.api_key_env)
            or os.environ.get("PI_DATA_AGENT_API_KEY")
            or os.environ.get("DEEPSEEK_API_KEY")
        )


class AgentLimits(BaseModel):
    max_sql_rows: int = 100
    sql_timeout_seconds: float = 30.0
    max_tool_calls: int = 24
    max_run_sql_per_question: int = 10
    profile_sample_rows: int = 1000


class ProjectConfig(BaseModel):
    project_dir: str = "."
    ontology_path: str = "ontology/ontology.yaml"
    catalog_path: str = "ontology/catalog.json"
    history_code_dir: str | None = None  # absolute or relative to project_dir
    retrieval_algorithm: str = "rrf"  # literal | bm25 | tfidf | rrf
    model: ModelConfig = Field(default_factory=ModelConfig)
    sources: list[dict[str, Any]] = Field(default_factory=list)
    limits: AgentLimits = Field(default_factory=AgentLimits)
    java_home: str | None = None

    def ontology_file(self) -> Path:
        return Path(self.project_dir) / self.ontology_path

    def catalog_file(self) -> Path:
        return Path(self.project_dir) / self.catalog_path

    def history_dir(self) -> Path | None:
        if not self.history_code_dir:
            return None
        p = Path(self.history_code_dir)
        if p.is_absolute():
            return p
        return Path(self.project_dir) / p


DEFAULT_CONFIG_NAME = "pi-data-agent.yaml"


def load_config(path: str | Path | None = None, project_dir: str | Path | None = None) -> ProjectConfig:
    cfg_path = Path(path) if path else None
    if cfg_path is None:
        base = Path(project_dir) if project_dir else Path.cwd()
        candidate = base / DEFAULT_CONFIG_NAME
        if candidate.exists():
            cfg_path = candidate
        else:
            return ProjectConfig(project_dir=str(base))

    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if project_dir:
        data["project_dir"] = str(project_dir)
    elif "project_dir" not in data:
        data["project_dir"] = str(cfg_path.parent)
    return ProjectConfig.model_validate(data)


def save_config(cfg: ProjectConfig, path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    dump = cfg.model_dump()
    dump["model"]["api_key"] = None
    p.write_text(yaml.safe_dump(dump, allow_unicode=True, sort_keys=False), encoding="utf-8")
