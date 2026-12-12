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
