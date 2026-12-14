"""Tests for Progressive Skill Registry, /skill activation, zip install, and Web APIs."""

from __future__ import annotations

import asyncio
import base64
import io
import zipfile
from pathlib import Path
from typing import AsyncIterator

from starlette.testclient import TestClient

from dataagent.config import ProjectConfig
from dataagent.kernel.types import AgentEvent, Message, ToolSpec
from dataagent.runtime import DataAgent
from dataagent.skills import SkillRegistry
from dataagent.web import create_web_app


class _CapturePromptLLM:
    def __init__(self) -> None:
        self.last_system_prompt = ""

    async def stream_turn(
        self,
        system_prompt: str,
        messages: list[Message],
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent | Message]:
        self.last_system_prompt = system_prompt
        yield AgentEvent(type="text_delta", data={"delta": "按策略 SOP 完成分析"})
        yield Message(role="assistant", content="按策略 SOP 完成分析")

    async def aclose(self) -> None:
        return None


def test_builtin_skills_include_strategy_swap_and_three_analytics_skills():
    repo_root = Path(__file__).resolve().parent.parent
    reg = SkillRegistry(repo_root / "skills", repo_root)
    names = {s.name for s in reg.list_skills()}
    assert "strategy-swap-analysis" in names
    assert "vintage-cohort" in names
    assert "root-cause-drilldown" in names
    assert "scorecard-ml" in names
    assert "init_setup" not in names


def test_slash_skill_injection_and_toggle(tmp_path: Path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "loans.csv").write_text("id,old_pass,new_pass,bad\n1,1,0,1\n", encoding="utf-8")
    sk_dir = tmp_path / "skills" / "strategy-swap-analysis"
    sk_dir.mkdir(parents=True)
    (sk_dir / "SKILL.md").write_text(
        "---\nname: strategy-swap-analysis\ndescription: Swap-In/Swap-Out 策略评估\n---\n\n# Swap SOP\n必须计算 Swap-In 和 Swap-Out。\n",
        encoding="utf-8",
    )

    cfg = ProjectConfig(project_dir=str(tmp_path))
    llm = _CapturePromptLLM()
    agent = DataAgent(cfg=cfg, llm=llm, persist_session=False)

    async def _run():
        events = []
        async for ev in agent.stream("/strategy-swap-analysis 评估新规则替换效果"):
            events.append(ev)
        await agent.aclose()
        return events

    events = asyncio.run(_run())
    assert '<active_skill name="strategy-swap-analysis"' in llm.last_system_prompt
    assert "必须计算 Swap-In 和 Swap-Out" in llm.last_system_prompt
    turn_end = [e for e in events if e.type == "turn_end"][-1]
    assert turn_end.data["active_skill"]["name"] == "strategy-swap-analysis"

    # Disable skill and verify it no longer matches slash command or catalog
    reg = SkillRegistry(tmp_path / "skills", tmp_path)
    reg.set_enabled("strategy-swap-analysis", False)
    spec, _ = reg.parse_slash_command("/strategy-swap-analysis test")
    assert spec is None
    assert reg.render_catalog_lines() == []


def test_web_skills_api_and_zip_upload_install(tmp_path: Path):
    (tmp_path / "data").mkdir()
    (tmp_path / "skills").mkdir()
    cfg = ProjectConfig(project_dir=str(tmp_path))
    app = create_web_app(cfg)

    # Build a valid standard SKILL.md zip package in memory
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "fraud-check/SKILL.md",
            "---\nname: fraud-check\ndescription: 反欺诈规则排查 SOP\n---\n\n# Fraud Check\n先查设备指纹聚集。\n",
        )
        zf.writestr("fraud-check/references/rules.md", "Rule 1: device_cnt > 5")
    zip_b64 = base64.b64encode(buf.getvalue()).decode()

    with TestClient(app) as client:
        # Install via /api/data/upload
        up = client.post(
            "/api/data/upload",
            json={"files": [{"name": "fraud-check.zip", "content_base64": zip_b64}]},
        )
        assert up.status_code == 200, up.text
        assert "fraud-check" in up.json()["installed_skills"]

        # List skills
        lst = client.get("/api/skills").json()["skills"]
        match = [s for s in lst if s["name"] == "fraud-check"]
        assert len(match) == 1
        assert match[0]["is_package"] is True
        assert match[0]["enabled"] is True
        assert "fraud-check/references/rules.md" in match[0]["references"]

        # Toggle off & back on
        t_off = client.post("/api/skills/toggle", json={"name": "fraud-check", "enabled": False})
        assert t_off.status_code == 200
        assert t_off.json()["skill"]["enabled"] is False

        # Save edit
        sv = client.post(
            "/api/skills/save",
            json={
                "path": "fraud-check/SKILL.md",
                "content": "---\nname: fraud-check\ndescription: 更新后的反欺诈 SOP\n---\n\n# Updated\n",
            },
        )
        assert sv.status_code == 200
        rd = client.get("/api/skills/file", params={"path": "fraud-check/SKILL.md"})
        assert "更新后的反欺诈 SOP" in rd.json()["content"]


def test_index_html_all_dom_ids_exist_before_script_and_backslash_skill_works():
    import re
    repo_root = Path(__file__).resolve().parent.parent
    html = (repo_root / "src" / "dataagent" / "static" / "index.html").read_text(encoding="utf-8")
    script_pos = html.find("<script>")
    assert script_pos > 0
    dom_ids = set(re.findall(r'id="([^"]+)"', html[:script_pos]))
    js_refs = set(re.findall(r"\$\('([^']+)'\)", html[script_pos:]))
    missing = sorted(js_refs - dom_ids)
    assert not missing, f"DOM IDs referenced in <script> before declaration: {missing}"

    reg = SkillRegistry(repo_root / "skills", repo_root)
    spec_f, _ = reg.parse_slash_command("/strategy-swap-analysis test")
    spec_b, _ = reg.parse_slash_command("\\strategy-swap-analysis test")
    assert spec_f is not None and spec_f.name == "strategy-swap-analysis"
    assert spec_b is not None and spec_b.name == "strategy-swap-analysis"


def test_table_detail_strictly_cache_only_no_live_db_query(tmp_path: Path, monkeypatch):
    import time
    import yaml
    from dataagent.data.duckdb_conn import DuckDBConnector

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "loans.csv").write_text("loan_id,amt,status\n1,1000,GOOD\n2,2500,BAD\n", encoding="utf-8")
    (data_dir / "users.csv").write_text("user_id,city\n10,BJ\n", encoding="utf-8")

    cfg = ProjectConfig(project_dir=str(tmp_path))
    app = create_web_app(cfg)

    with TestClient(app) as client:
        # Block any live SQL execution to prove /api/tables/{name} never touches the DB
        def _forbid_execute(*args, **kwargs):
            raise AssertionError("GET /api/tables/{name} must NEVER execute live SQL!")

        monkeypatch.setattr(DuckDBConnector, "execute", _forbid_execute)

        # 1. Uncached table returns cached=False and empty columns without querying DB
        r_uncached = client.get("/api/tables/loans")
        assert r_uncached.status_code == 200, r_uncached.text
        body_u = r_uncached.json()
        assert body_u["cached"] is False
        assert body_u["columns"] == []
        assert "不" in body_u["message"] or "缓存" in body_u["message"]

        st_before = client.get("/api/status").json()
        assert st_before["cached_tables"] == []

        # 2. Populate local ontology/_cache/table_loans.yaml (simulating prior agent query)
        cache_dir = cfg.ontology_path() / "_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "table_loans.yaml").write_text(
            yaml.safe_dump(
                {
                    "status": "raw",
                    "table": "loans",
                    "cached_at": time.time(),
                    "columns": [
                        {"name": "loan_id", "type": "BIGINT", "comment": "借据号"},
                        {"name": "amt", "type": "DOUBLE", "comment": "放款金额"},
                    ],
                    "samples": {"loan_id": ["1", "2"], "amt": ["1000", "2500"]},
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )

        # 3. Cached table returns columns/samples from disk cache only, still zero live SQL
        r_cached = client.get("/api/tables/loans")
        assert r_cached.status_code == 200, r_cached.text
        body_c = r_cached.json()
        assert body_c["cached"] is True
        assert body_c["column_count"] == 2
        assert body_c["columns"][0]["name"] == "loan_id"
        assert body_c["columns"][0]["comment"] == "借据号"
        assert body_c["columns"][0]["samples"] == "1, 2"

        # 4. /api/status reports cached_tables accurately
        st_after = client.get("/api/status").json()
        assert "loans" in st_after["cached_tables"]
        assert "users" not in st_after["cached_tables"]
