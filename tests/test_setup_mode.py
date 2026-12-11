"""Tests for interactive setup mode (skills/init_setup.md)."""

from pathlib import Path

import pytest

from dataagent.config import ProjectConfig, load_config
from dataagent.kernel.llm import ScriptedLLM
from dataagent.kernel.types import Message, ToolCall
from dataagent.setup_mode import build_setup_agent


@pytest.mark.asyncio
async def test_setup_agent_scans_drivers_and_writes_kerberos_config(tmp_path: Path):
    (tmp_path / "drivers").mkdir()
    (tmp_path / "history").mkdir()
    (tmp_path / "drivers" / "ImpalaJDBC42.jar").write_bytes(b"jar")
    (tmp_path / "drivers" / "krb5.conf").write_text("[libdefaults]\n", encoding="utf-8")
    (tmp_path / "drivers" / "alice.keytab").write_bytes(b"kt")
    (tmp_path / "history" / "q1.sql").write_text("SELECT 1;", encoding="utf-8")

    llm = ScriptedLLM(
        turns=[
            Message(
                role="assistant",
                tool_calls=[ToolCall(id="t1", name="scan_workspace", arguments={})],
            ),
            Message(
                role="assistant",
                tool_calls=[
                    ToolCall(
                        id="t2",
                        name="apply_config",
                        arguments={
                            "config": {
                                "java_home": "C:/Program Files/Java/jdk1.8.0_361",
                                "model": {
                                    "base_url": "https://api.deepseek.com",
                                    "api_key_env": "DEEPSEEK_API_KEY",
                                    "api_key": "sk-should-be-stripped",
                                    "model": "deepseek-flash",
                                    "provider_style": "deepseek",
                                    "thinking_enabled": True,
                                    "reasoning_effort": "max",
                                },
                                "sources": [
                                    {
                                        "type": "impala",
                                        "jdbc_url": "jdbc:impala://impala.corp:21050/default;AuthMech=1",
                                        "driver_jar": "drivers/ImpalaJDBC42.jar",
                                        "auth_mech": "kerberos",
                                        "kerberos": {
                                            "krb5_conf": "drivers/krb5.conf",
                                            "keytab": "drivers/alice.keytab",
                                            "principal": "alice@CORP.LOCAL",
                                        },
                                    }
                                ],
                            }
                        },
                    )
                ],
            ),
            Message(role="assistant", content="已写入 dataagent.yaml"),
        ]
    )

    cfg = ProjectConfig(project_dir=str(tmp_path), skills_dir=str(Path(__file__).resolve().parents[1] / "skills"))
    loop = build_setup_agent(tmp_path, cfg, llm=llm)
    answers = []
    async for ev in loop.run_turn("帮我初始化 Impala Kerberos 配置"):
        if ev.type == "turn_end":
            answers.append(ev.data["answer"])

    assert answers == ["已写入 dataagent.yaml"]
    cfg_file = tmp_path / "dataagent.yaml"
    assert cfg_file.exists()
    raw_yaml = cfg_file.read_text(encoding="utf-8")
    assert "sk-should-be-stripped" not in raw_yaml  # secret stripped!
    loaded = load_config(path=cfg_file, project_dir=tmp_path)
    assert loaded.sources[0].auth_mech == "kerberos"
    assert loaded.sources[0].kerberos is not None
    assert loaded.sources[0].kerberos.principal == "alice@CORP.LOCAL"


def test_fetch_available_models_and_v1_fallback() -> None:
    import httpx
    from dataagent.setup_mode import fetch_available_models, infer_model_settings, normalize_base_url

    assert normalize_base_url("http://10.0.0.8:8000/v1/chat/completions") == "http://10.0.0.8:8000/v1"
    assert normalize_base_url("https://api.deepseek.com/") == "https://api.deepseek.com"

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        assert request.headers.get("Authorization") == "Bearer test-token"
        if str(request.url).endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen2.5-72b"}, {"id": "deepseek-flash"}]})
        return httpx.Response(404, text="not found")

    models = fetch_available_models(
        "http://intranet-llm:8000",
        api_key="test-token",
        transport=httpx.MockTransport(handler),
    )
    assert models == ["qwen2.5-72b", "deepseek-flash"]
    assert seen_urls == ["http://intranet-llm:8000/models", "http://intranet-llm:8000/v1/models"]

    ds = infer_model_settings("https://api.deepseek.com", "deepseek-flash")
    assert ds["provider_style"] == "deepseek"
    assert ds["thinking_enabled"] is True
    assert ds["reasoning_effort"] == "max"

    oa = infer_model_settings("http://10.0.0.8:8000/v1", "qwen2.5-72b-instruct")
    assert oa["provider_style"] == "openai"
    assert oa["thinking_enabled"] is False
    assert oa["api_key_env"] == "DATAAGENT_API_KEY"
