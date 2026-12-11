"""End-to-end tests for the Starlette Web UI backend (SSE streaming, model switch, sessions, ontology)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from starlette.testclient import TestClient

from dataagent.config import ProjectConfig, SourceConfig, save_config
from dataagent.kernel.llm import ScriptedLLM
from dataagent.kernel.types import Message, ToolCall
from dataagent.web import create_web_app

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_web_app_status_streaming_sessions_and_ontology(tmp_path: Path) -> None:
    shutil.copytree(REPO_ROOT / "examples" / "sample_data", tmp_path / "data")
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "ontology" / "certified").mkdir(parents=True)
    (tmp_path / "ontology" / "drafts" / "table_loans.yaml").write_text("name: loans\nstatus: draft\n", encoding="utf-8")

    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=["data"])],
    )
    save_config(cfg, tmp_path / "dataagent.yaml")

    def fake_llm_factory(_cfg: ProjectConfig) -> ScriptedLLM:
        return ScriptedLLM(
            turns=[
                Message(
                    role="assistant",
                    content="",
                    reasoning_content="先查询 loans 表的记录数",
                    tool_calls=[
                        ToolCall(id="call_w0", name="run_sql", arguments={"sql": "DESCRIBE loans"}), ToolCall(id="call_w1", name="run_sql", arguments={"sql": "SELECT COUNT(*) AS cnt FROM loans"})
                    ],
                ),
                Message(
                    role="assistant",
                    reasoning_content="已经拿到记录数，整理表格回复。",
                    content="## 统计结果\n\n| 表名 | 记录数 |\n|---|---|\n| loans | 10 |\n",
                ),
            ]
        )

    app = create_web_app(cfg, llm_factory=fake_llm_factory)
    with TestClient(app) as client:
        # 1. Index HTML
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "DataAgent" in r_idx.text

        # 2. Status
        r_st = client.get("/api/status")
        assert r_st.status_code == 200
        st = r_st.json()
        assert st["dialect"] == "duckdb"
        assert "loans" in st["tables"]
        assert st["ontology"]["drafts_count"] == 1

        # 3. SSE streaming turn
        r_chat = client.post(
            "/api/chat/stream",
            json={"session_id": "web_test_1", "message": "查一下 loans 表有多少条记录"},
        )
        assert r_chat.status_code == 200
        events = []
        for line in r_chat.text.splitlines():
            if line.startswith("data: "):
                payload = line[6:].strip()
                if payload != "[DONE]":
                    events.append(json.loads(payload))
        ev_types = [e["type"] for e in events]
        assert "reasoning_delta" in ev_types
        assert "tool_start" in ev_types
        assert "tool_end" in ev_types
        assert "text_delta" in ev_types
        assert "turn_end" in ev_types
        tool_end_ev = [e for e in events if e["type"] == "tool_end"][-1]
        assert "10" in tool_end_ev["data"]["preview"]

        # 4. Session history persisted
        r_sess = client.get("/api/sessions/web_test_1")
        assert r_sess.status_code == 200
        assert len(r_sess.json()["messages"]) >= 3

        # 5. Ontology preview & path traversal block
        r_onto = client.get("/api/ontology/file", params={"path": "drafts/table_loans.yaml"})
        assert r_onto.status_code == 200
        assert "name: loans" in r_onto.json()["content"]
        r_bad = client.get("/api/ontology/file", params={"path": "../dataagent.yaml"})
        assert r_bad.status_code == 404

        # 6. Model config update strips api_key from disk
        r_upd = client.post(
            "/api/config/model",
            json={
                "base_url": "http://10.0.0.9:8000/v1",
                "api_key": "sk-memory-only-secret",
                "model": "qwen2.5-72b",
                "provider_style": "openai",
                "thinking_enabled": False,
            },
        )
        assert r_upd.status_code == 200
        saved_yaml = (tmp_path / "dataagent.yaml").read_text(encoding="utf-8")
        assert "sk-memory-only-secret" not in saved_yaml
        assert "qwen2.5-72b" in saved_yaml


def test_web_setup_mode_has_apply_config_and_persists_local_secret(tmp_path: Path, monkeypatch) -> None:
    import os
    from dataagent.config import load_config

    (tmp_path / "drivers").mkdir(parents=True)
    (tmp_path / "drivers" / "ImpalaJDBC42.jar").write_bytes(b"jar")
    (tmp_path / "drivers" / "krb5.conf").write_text("[libdefaults]\n", encoding="utf-8")
    (tmp_path / "drivers" / "alice.keytab").write_bytes(b"kt")
    (tmp_path / "data").mkdir(parents=True)

    cfg = ProjectConfig(project_dir=str(tmp_path), sources=[SourceConfig(type="files", paths=["data"])])
    save_config(cfg, tmp_path / "dataagent.yaml")

    def fake_llm_factory(_cfg: ProjectConfig) -> ScriptedLLM:
        return ScriptedLLM(
            turns=[
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[ToolCall(id="s1", name="scan_workspace", arguments={})],
                ),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="s2",
                            name="apply_config",
                            arguments={
                                "config": {
                                    "java_home": "C:/Java/jdk1.8",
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
                Message(role="assistant", content="已完成 Impala 配置写入！"),
            ]
        )

    app = create_web_app(cfg, llm_factory=fake_llm_factory)
    with TestClient(app) as client:
        # 1. Save model + key via Web UI
        monkeypatch.delenv("DATAAGENT_API_KEY", raising=False)
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        r_save = client.post(
            "/api/config/model",
            json={
                "base_url": "http://10.0.0.9:8000/v1",
                "api_key": "sk-persisted-local-key",
                "model": "qwen2.5-72b",
                "provider_style": "openai",
                "thinking_enabled": False,
            },
        )
        assert r_save.status_code == 200
        assert (tmp_path / ".dataagent" / "secrets.json").is_file()
        assert "sk-persisted-local-key" not in (tmp_path / "dataagent.yaml").read_text(encoding="utf-8")

        # Simulate next process restart: clear env and reload config -> key should auto-load
        monkeypatch.delenv("DATAAGENT_API_KEY", raising=False)
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        reloaded = load_config(project_dir=tmp_path)
        assert reloaded.model.resolve_api_key() == "sk-persisted-local-key"

        # 2. Setup mode in Web chat supports scan_workspace & apply_config
        r_setup = client.post(
            "/api/chat/stream",
            json={"session_id": "setup_1", "mode": "setup", "message": "帮我配置 impala"},
        )
        assert r_setup.status_code == 200
        assert "apply_config" in r_setup.text
        assert "已完成 Impala 配置写入" in r_setup.text
        yaml_text = (tmp_path / "dataagent.yaml").read_text(encoding="utf-8")
        assert "alice@CORP.LOCAL" in yaml_text
