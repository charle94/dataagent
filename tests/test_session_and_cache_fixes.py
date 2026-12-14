"""Regression tests for decoupled background runs, Impala cross-DB queries,
qualified table profile cache lookup, and proactive ontology drafting reminders."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest

from dataagent.config import ProjectConfig
from dataagent.data.base import DataConnector, QueryResult
from dataagent.data.profile_cache import TableProfileCache
from dataagent.kernel.llm import LLMProvider
from dataagent.kernel.types import AgentEvent, Message, ToolCall, ToolResult, ToolSpec
from dataagent.runtime import DataAgent
from dataagent.tools.core_tools import ToolRuntime, build_core_tools
from dataagent.web import create_web_app


class _SlowStreamLLM(LLMProvider):
    """Emits reasoning/text events across a controllable asyncio.Event so tests can
    simulate client disconnect (browser refresh), re-attach, and explicit stop."""

    def __init__(self, release_event: asyncio.Event, started_event: asyncio.Event):
        self.release_event = release_event
        self.started_event = started_event

    async def stream_turn(
        self,
        system_prompt: str,
        messages: list[Message],
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent | Message]:
        yield AgentEvent(type="reasoning_delta", data={"delta": "思考第1步"})
        self.started_event.set()
        await self.release_event.wait()
        yield AgentEvent(type="text_delta", data={"delta": "后台任务已顺利完成！"})
        yield Message(role="assistant", content="后台任务已顺利完成！", reasoning_content="思考第1步")

    async def aclose(self) -> None:
        return None


class _FakeImpalaConn(DataConnector):
    """Minimal Impala-dialect fake connector whose default DB only lists `tmp_a`,
    while cross-DB table `dwd.loan_detail` actually exists."""

    dialect = "hive"

    def list_table_names(self) -> list[str]:
        return ["tmp_a"]

    def execute(
        self,
        sql: str,
        max_rows: int = 1000,
        timeout_seconds: float | None = 30.0,
    ) -> QueryResult:
        low = sql.strip().lower()
        if low.startswith("describe") or low.startswith("desc"):
            return QueryResult(
                sql=sql,
                columns=["name", "type", "comment"],
                rows=[
                    ("loan_id", "string", "借据号"),
                    ("amt", "double", "金额"),
                ],
            )
        if "dwd.loan_detail" in low:
            return QueryResult(
                sql=sql,
                columns=["loan_id", "amt"],
                rows=[("L001", 1000.0)],
            )
        return QueryResult(sql=sql, columns=[], rows=[], error=f"Table not found: {sql}")

    def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_background_run_survives_disconnect_and_reattaches(tmp_path: Path) -> None:
    cfg = ProjectConfig(project_dir=str(tmp_path))
    conn = _FakeImpalaConn()
    release = asyncio.Event()
    started = asyncio.Event()
    app = create_web_app(cfg=cfg, conn=conn, llm_factory=lambda _c: _SlowStreamLLM(release, started))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Start stream in a separate task and cancel it mid-flight (simulating browser refresh!)
        async def _initial_client() -> None:
            async with client.stream(
                "POST",
                "/api/chat/stream",
                json={"session_id": "s_bg_1", "mode": "chat", "message": "测试后台运行"},
            ) as resp:
                assert resp.status_code == 200
                async for _line in resp.aiter_lines():
                    pass

        t_init = asyncio.create_task(_initial_client())
        await asyncio.wait_for(started.wait(), timeout=2.0)
        # Simulate browser refresh disconnecting the SSE client
        t_init.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t_init

        # 2. Verify /api/sessions STILL reports s_bg_1 as running: true (did NOT die!)
        r_list = await client.get("/api/sessions")
        assert r_list.status_code == 200
        sess_map = {s["id"]: s for s in r_list.json()["sessions"]}
        assert "s_bg_1" in sess_map
        assert sess_map["s_bg_1"]["running"] is True

        # 3. Verify /api/sessions/s_bg_1 reports running: true
        r_get = await client.get("/api/sessions/s_bg_1")
        assert r_get.status_code == 200
        assert r_get.json()["running"] is True
        assert r_get.json()["active_user_message"] == "测试后台运行"

        # 4. Re-attach via /api/chat/events/s_bg_1, release background LLM, receive replay + turn_end
        replayed_types: list[str] = []
        full_text = ""

        async def _release_soon() -> None:
            await asyncio.sleep(0.05)
            release.set()

        rel_task = asyncio.create_task(_release_soon())
        async with client.stream("GET", "/api/chat/events/s_bg_1") as resp2:
            assert resp2.status_code == 200
            async for line in resp2.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                ev = json.loads(raw)
                replayed_types.append(ev["type"])
                if ev["type"] == "text_delta":
                    full_text += ev["data"].get("delta", "")
        await rel_task

        assert "run_meta" in replayed_types
        assert "reasoning_delta" in replayed_types
        assert "turn_end" in replayed_types
        assert "后台任务已顺利完成" in full_text

        # 5. After completion, session is persisted and running is False
        r_after = await client.get("/api/sessions/s_bg_1")
        assert r_after.json()["running"] is False
        assert any("后台任务已顺利完成" in (m.get("content") or "") for m in r_after.json()["messages"])


@pytest.mark.asyncio
async def test_explicit_stop_cancels_background_run(tmp_path: Path) -> None:
    cfg = ProjectConfig(project_dir=str(tmp_path))
    conn = _FakeImpalaConn()
    release = asyncio.Event()
    started = asyncio.Event()
    app = create_web_app(cfg=cfg, conn=conn, llm_factory=lambda _c: _SlowStreamLLM(release, started))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def _initial_client() -> None:
            async with client.stream(
                "POST",
                "/api/chat/stream",
                json={"session_id": "s_stop_1", "mode": "chat", "message": "测试手动停止"},
            ) as resp:
                async for _line in resp.aiter_lines():
                    pass

        t_init = asyncio.create_task(_initial_client())
        await asyncio.wait_for(started.wait(), timeout=2.0)

        r_stop = await client.post("/api/chat/stop", json={"session_id": "s_stop_1"})
        assert r_stop.status_code == 200
        assert r_stop.json()["stopped"] is True

        await asyncio.wait_for(t_init, timeout=2.0)

        r_get = await client.get("/api/sessions/s_stop_1")
        assert r_get.json()["running"] is False


@pytest.mark.asyncio
async def test_impala_cross_db_table_not_blocked_and_cache_lookup(tmp_path: Path) -> None:
    cfg = ProjectConfig(project_dir=str(tmp_path))
    conn = _FakeImpalaConn()
    rt = ToolRuntime(cfg=cfg, conn=conn)
    tools = {t.name: t for t in build_core_tools(rt)}

    # 1. Cross-DB query on Impala must NOT be falsely rejected even though known_tables only has `tmp_a`
    res_sel = await tools["run_sql"].execute({"sql": "SELECT loan_id, amt FROM dwd.loan_detail LIMIT 5"})
    assert not res_sel.is_error, res_sel.content
    assert "L001" in res_sel.content

    # 2. DESCRIBE with backticks / FORMATTED caches profile and matches both short & full names
    res_desc = await tools["run_sql"].execute({"sql": "DESCRIBE FORMATTED `dwd`.`loan_detail`"})
    assert not res_desc.is_error, res_desc.content
    assert res_desc.meta.get("is_profile") is True

    pc = TableProfileCache(cache_dir=cfg.ontology_path() / "_cache")
    assert pc.get("dwd.loan_detail") is not None
    assert pc.get("loan_detail") is not None

    # 3. Web API /api/status and /api/tables/loan_detail both show cached=True
    app = create_web_app(cfg=cfg, conn=conn, llm_factory=lambda _c: _SlowStreamLLM(asyncio.Event(), asyncio.Event()))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_st = await client.get("/api/status")
        assert r_st.status_code == 200
        st_data = r_st.json()
        assert "loan_detail" in st_data["cached_tables"]
        assert "dwd.loan_detail" in st_data["cached_tables"]
        assert "dwd.loan_detail" in st_data["tables"]

        r_tbl = await client.get("/api/tables/loan_detail")
        assert r_tbl.status_code == 200
        td = r_tbl.json()
        assert td["cached"] is True
        assert td["column_count"] == 2


@pytest.mark.asyncio
async def test_proactive_ontology_reminder_fires_once_for_undocumented_table(tmp_path: Path) -> None:
    cfg = ProjectConfig(project_dir=str(tmp_path))
    conn = _FakeImpalaConn()

    class _DummyLLM(LLMProvider):
        async def stream_turn(self, system_prompt, messages, tools):
            yield Message(role="assistant", content="ok")

        async def aclose(self):
            return None

    agent = DataAgent(cfg=cfg, conn=conn, llm=_DummyLLM(), persist_session=False)
    agent._turn_onto_reminded = set()

    tc = ToolCall(id="c1", name="run_sql", arguments={"sql": "SELECT loan_id FROM dwd.loan_detail LIMIT 5"})
    res1 = ToolResult(content="| loan_id |\n| L001 |", is_error=False, meta={"row_count": 1})
    agent._after_tool_call(tc, res1, {"sql_calls": 1})
    assert "[本体沉淀提示]" in res1.content
    assert "ontology/drafts/table_loan_detail.yaml" in res1.content

    # Second query on the same table in the same turn should NOT repeat the reminder
    res2 = ToolResult(content="| loan_id |\n| L001 |", is_error=False, meta={"row_count": 1})
    agent._after_tool_call(tc, res2, {"sql_calls": 2})
    assert "[本体沉淀提示]" not in res2.content
