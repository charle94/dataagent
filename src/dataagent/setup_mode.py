"""Interactive setup mode powered by the same pi-agent-core AgentLoop + init_setup skill."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import yaml

from .config import (
    DEFAULT_CONFIG_NAME,
    ProjectConfig,
    load_config,
    save_config,
)
from .kernel.llm import LLMProvider, OpenAICompatLLM
from .kernel.loop import AgentLoop
from .kernel.session import SessionLog
from .kernel.types import ToolResult, ToolSpec


def normalize_base_url(url: str) -> str:
    """Normalize an OpenAI-compatible API base URL (strip trailing /chat/completions or /models)."""
    clean = url.strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if clean.endswith(suffix):
            clean = clean[: -len(suffix)].rstrip("/")
    return clean


def fetch_available_models(
    base_url: str,
    api_key: str | None = None,
    timeout: float = 15.0,
    transport: httpx.BaseTransport | None = None,
) -> list[str]:
    """Fetch available model IDs from an OpenAI-compatible endpoint (/models or /v1/models)."""
    base = normalize_base_url(base_url)
    if not base:
        raise RuntimeError("模型接口地址不能为空")

    candidates = [f"{base}/models"]
    if not base.endswith("/v1"):
        candidates.append(f"{base}/v1/models")

    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    last_err = "未知错误"
    with httpx.Client(timeout=timeout, transport=transport) as client:
        for url in candidates:
            try:
                resp = client.get(url, headers=headers)
            except httpx.HTTPError as e:
                last_err = f"{url} 请求异常: {e}"
                continue
            if resp.status_code == 200:
                try:
                    payload = resp.json()
                except ValueError as e:
                    last_err = f"{url} 返回非 JSON: {e}"
                    continue
                items = payload.get("data") if isinstance(payload, dict) else payload
                if isinstance(items, list):
                    seen: set[str] = set()
                    models: list[str] = []
                    for item in items:
                        mid = item.get("id") if isinstance(item, dict) else str(item)
                        if isinstance(mid, str) and mid.strip() and mid not in seen:
                            seen.add(mid)
                            models.append(mid.strip())
                    if models:
                        return models
                last_err = f"{url} 返回的模型列表为空"
            else:
                last_err = f"{url} 返回 HTTP {resp.status_code}: {resp.text[:200]}"
    raise RuntimeError(last_err)


def infer_model_settings(base_url: str, model_id: str) -> dict[str, Any]:
    """Infer provider_style and thinking settings from base_url and chosen model ID."""
    b = base_url.lower()
    m = model_id.lower()
    is_deepseek = ("deepseek" in b) or ("deepseek" in m)
    if is_deepseek:
        is_thinking = any(tok in m for tok in ("flash", "reasoner", "r1", "v4"))
        return {
            "provider_style": "deepseek",
            "thinking_enabled": is_thinking,
            "reasoning_effort": "max" if is_thinking else None,
            "api_key_env": "DEEPSEEK_API_KEY" if "deepseek.com" in b else "DATAAGENT_API_KEY",
        }
    return {
        "provider_style": "openai",
        "thinking_enabled": False,
        "reasoning_effort": None,
        "api_key_env": "DATAAGENT_API_KEY",
    }


def _scan_dir(root: Path, sub: str, limit: int = 50) -> list[str]:
    target = root / sub
    if not target.is_dir():
        return []
    out: list[str] = []
    for p in sorted(target.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            out.append(p.relative_to(root).as_posix())
            if len(out) >= limit:
                break
    return out


def build_setup_agent(
    project_dir: Path,
    cfg: ProjectConfig,
    llm: LLMProvider | None = None,
) -> AgentLoop:
    """Create a setup-mode AgentLoop that needs no DB connection and guides dataagent.yaml creation."""
    root = project_dir.resolve()
    cfg_path = root / DEFAULT_CONFIG_NAME
    skill_file = (cfg.skills_path() or (root / "skills")) / "init_setup.md"
    skill_text = (
        skill_file.read_text(encoding="utf-8")
        if skill_file.is_file()
        else "你是初始化配置助手，请扫描项目目录并帮用户完善 dataagent.yaml。"
    )

    async def exec_scan_workspace(args: dict[str, Any]) -> ToolResult:
        def _do() -> dict[str, Any]:
            current_cfg = (
                yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
                if cfg_path.is_file()
                else cfg.model_dump()
            )
            if isinstance(current_cfg, dict) and isinstance(current_cfg.get("model"), dict):
                current_cfg["model"]["api_key"] = None
            return {
                "project_dir": str(root),
                "config_exists": cfg_path.is_file(),
                "drivers_files": _scan_dir(root, "drivers"),
                "history_files_count": len(_scan_dir(root, "history", limit=500)),
                "history_sample": _scan_dir(root, "history", limit=10),
                "data_files": _scan_dir(root, "data", limit=30),
                "ontology_files": _scan_dir(root, "ontology", limit=20),
                "current_config": current_cfg,
            }

        info = await asyncio.to_thread(_do)
        return ToolResult(content=json.dumps(info, ensure_ascii=False, indent=2))

    async def exec_apply_config(args: dict[str, Any]) -> ToolResult:
        config_dict = args.get("config")
        if not isinstance(config_dict, dict):
            return ToolResult(content="config 参数必须是 JSON 对象", is_error=True)

        def _save() -> str:
            # Merge with current config so omitted fields keep sensible defaults
            base = (
                load_config(path=cfg_path, project_dir=root).model_dump()
                if cfg_path.is_file()
                else cfg.model_dump()
            )
            merged = {**base, **config_dict}
            # Deep-merge model dict so partial updates preserve base_url / model selected in bootstrap
            if isinstance(base.get("model"), dict) and isinstance(config_dict.get("model"), dict):
                merged["model"] = {**base["model"], **config_dict["model"]}
            merged["project_dir"] = "."  # Keep portable relative project_dir
            if isinstance(merged.get("model"), dict):
                merged["model"]["api_key"] = None  # Never persist secrets
            validated = ProjectConfig.model_validate(merged)
            save_config(validated, cfg_path)
            return cfg_path.read_text(encoding="utf-8")

        try:
            saved_yaml = await asyncio.to_thread(_save)
        except Exception as e:
            return ToolResult(content=f"配置校验失败，未写入: {e}", is_error=True)

        return ToolResult(
            content=f"已成功写入并通过 Pydantic 校验 `{DEFAULT_CONFIG_NAME}`：\n```yaml\n{saved_yaml}```",
            meta={"path": str(cfg_path)},
        )

    tools = [
        ToolSpec(
            name="scan_workspace",
            description="扫描当前项目目录（drivers/、history/、data/、ontology/ 及现有 dataagent.yaml）。",
            parameters={"type": "object", "properties": {}, "required": []},
            execute=exec_scan_workspace,
        ),
        ToolSpec(
            name="apply_config",
            description=(
                "校验并写入 dataagent.yaml。传入完整或局部 config 对象（会自动与默认配置合并并做 Pydantic 校验，"
                "自动剥离 api_key 确保不落盘）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "config": {
                        "type": "object",
                        "description": "符合 ProjectConfig 结构的配置字典（含 java_home、model、sources 等）",
                    }
                },
                "required": ["config"],
            },
            execute=exec_apply_config,
        ),
    ]

    return AgentLoop(
        llm=llm or OpenAICompatLLM(cfg.model),
        tools=tools,
        system_prompt_fn=lambda: skill_text,
        session=SessionLog(path=None),
        max_tool_calls_per_turn=10,
    )
