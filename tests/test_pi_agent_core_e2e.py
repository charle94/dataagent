"""End-to-end tests for pi-agent-core style kernel: multi-turn, hooks, steer, follow_up, JSONL."""

from pathlib import Path

import pytest

from dataagent.config import LimitsConfig, ProjectConfig, SourceConfig
from dataagent.kernel.llm import ScriptedLLM
from dataagent.kernel.session import SessionLog
from dataagent.kernel.types import Message, ToolCall
from dataagent.data.duckdb_conn import DuckDBConnector
from dataagent.runtime import DataAgent

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "examples" / "sample_data"
HISTORY_DIR = Path(__file__).resolve().parents[1] / "examples" / "history_code"


@pytest.mark.asyncio
async def test_progressive_ontology_and_multiturn_e2e(tmp_path: Path):
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)
    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        history_dir=str(HISTORY_DIR),
        skills_dir=str(Path(__file__).resolve().parents[1] / "skills"),
        sources=[SourceConfig(type="files", paths=[str(SAMPLE_DIR)])],
    )

    llm = ScriptedLLM(
        turns=[
            # Turn 1 step 1: search history for 口径
            Message(
                role="assistant",
                reasoning_content="先查历史口径",
                tool_calls=[ToolCall(id="c1", name="rg", arguments={"pattern": "逾期率", "path": "history"}), ToolCall(id="c1b", name="run_sql", arguments={"sql": "DESCRIBE loans"})],
            ),
            # Turn 1 step 2: execute CTE SQL + persist ontology draft
            Message(
                role="assistant",
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="run_sql",
                        arguments={
                            "sql": (
                                "WITH base AS (SELECT * FROM loans) "
                                "SELECT COUNT(*) AS total, "
                                "SUM(CASE WHEN \"贷款状态\" = '逾期' THEN 1 ELSE 0 END) AS overdue "
                                "FROM base"
                            )
                        },
                    ),
                    ToolCall(
                        id="c3",
                        name="write_file",
                        arguments={
                            "path": "ontology/drafts/loans.yaml",
                            "content": "table: loans\nstatus: draft\nmetrics:\n  - name: 贷款逾期率\n",
                        },
                    ),
                ],
            ),
            # Turn 1 final answer
            Message(role="assistant", content="贷款共 10 笔，其中逾期 3 笔，逾期率为 30%。已将口径沉淀为草稿。"),
            # Turn 2 follow-up (multi-turn context preserved!)
            Message(role="assistant", content="结合上一轮结果，正常和结清合计 7 笔。"),
        ]
    )

    agent = DataAgent(cfg, llm=llm, session_id="e2e_test")
    subscribed_events: list[str] = []
    unsub = agent.loop.subscribe(lambda ev: subscribed_events.append(ev.type))
    try:
        r1 = await agent.ask("贷款逾期率是多少？")
        assert "30%" in r1["answer"]
        assert r1["dataset_id"] is not None
        assert (tmp_path / "ontology" / "drafts" / "loans.yaml").exists()
        assert "reasoning_delta" in subscribed_events
        assert "tool_start" in subscribed_events

        # Workspace prompt section dynamically reflects the newly written draft!
        assert "drafts/loans.yaml" in agent._render_prompt()

        # Turn 2 retains Turn 1 messages (NOT cleared!)
        r2 = await agent.ask("那非逾期的有几笔？")
        assert "7 笔" in r2["answer"]
        # LLM received prior turn messages on Turn 2
        assert len(llm.calls[-1]) >= 6
    finally:
        unsub()
        await agent.aclose()

    # Verify JSONL session reload works
    reloaded = SessionLog(path=cfg.sessions_path() / "e2e_test.jsonl")
    assert len(reloaded.messages) >= 6


@pytest.mark.asyncio
async def test_before_tool_call_blocks_excess_sql_and_follow_up_chains(tmp_path: Path):
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)
    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=[str(SAMPLE_DIR)])],
        limits=LimitsConfig(max_sql_calls_per_turn=1),
    )
    llm = ScriptedLLM(
        turns=[
            Message(
                role="assistant",
                tool_calls=[
                    ToolCall(id="s1", name="run_sql", arguments={"sql": "SELECT COUNT(*) FROM loans"}),
                    ToolCall(id="s2", name="run_sql", arguments={"sql": "SELECT COUNT(*) FROM customers"}),
                ],
            ),
            Message(role="assistant", content="第一轮完成"),
            Message(role="assistant", content="自动追问完成"),
        ]
    )
    agent = DataAgent(cfg, llm=llm, persist_session=False)
    try:
        agent.loop.follow_up("请补充总结")
        events: list[str] = []
        answers: list[str] = []
        async for ev in agent.stream("查两张表"):
            events.append(ev.type)
            if ev.type == "turn_end":
                answers.append(ev.data["answer"])
        assert "tool_blocked" in events
        assert answers == ["第一轮完成", "自动追问完成"]
    finally:
        await agent.aclose()


def test_session_non_destructive_compaction(tmp_path: Path):
    log_path = tmp_path / "s.jsonl"
    sess = SessionLog(path=log_path)
    for i in range(15):
        sess.append(Message(role="user", content=f"问题 {i}"))
        sess.append(Message(role="assistant", content=f"回答 {i}"))

    assert sess.compact_if_needed(max_messages=20, keep_recent=6) is True
    assert len(sess.messages) == 7  # 1 summary + 6 recent
    assert "历史对话压缩摘要" in sess.messages[0].content

    # Reloading from append-only JSONL preserves compacted state while keeping full raw log on disk
    reloaded = SessionLog(path=log_path)
    assert len(reloaded.messages) == 7
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 31


def test_deepseek_thinking_echoes_reasoning_content_across_turns() -> None:
    from dataagent.config import ModelConfig
    from dataagent.kernel.llm import OpenAICompatLLM
    from dataagent.kernel.types import Message, ToolCall, ToolSpec

    cfg = ModelConfig(
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        provider_style="deepseek",
        thinking_enabled=True,
        reasoning_effort="max",
    )
    llm = OpenAICompatLLM(cfg)
    tools = [ToolSpec(name="run_sql", description="run sql", parameters={"type": "object"}, execute=None)]  # type: ignore[arg-type]
    msgs = [
        Message(role="user", content="Turn 1"),
        Message(
            role="assistant",
            content="",
            reasoning_content="step 1 think",
            tool_calls=[ToolCall(id="c1", name="run_sql", arguments={"sql": "SELECT 1"})],
        ),
        Message(role="tool", content="1", tool_call_id="c1", tool_name="run_sql"),
        Message(role="assistant", content="Turn 1 final", reasoning_content="step 2 think"),
        Message(role="user", content="Turn 2"),
        Message(role="assistant", content="Legacy msg without rc", reasoning_content=None),
        Message(role="user", content="Turn 3"),
    ]
    payload = llm._build_payload("sys", msgs, tools)
    assert payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "max"
    asst_msgs = [m for m in payload["messages"] if m["role"] == "assistant"]
    assert [m["reasoning_content"] for m in asst_msgs] == ["step 1 think", "step 2 think", ""]


async def test_schema_first_grounding_gate_blocks_blind_query_and_unverified_draft(tmp_path: Path) -> None:
    import shutil
    from dataagent.config import ProjectConfig, SourceConfig
    from dataagent.kernel.llm import ScriptedLLM
    from dataagent.kernel.types import Message, ToolCall
    from dataagent.runtime import DataAgent

    shutil.copytree(SAMPLE_DIR, tmp_path / "data")
    cfg = ProjectConfig(project_dir=str(tmp_path), sources=[SourceConfig(type="files", paths=["data"])])
    llm = ScriptedLLM(
        turns=[
            # 1. Blind SELECT without DESCRIBE -> blocked by Schema-First Gate
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="g1", name="run_sql", arguments={"sql": "SELECT COUNT(*) FROM loans"})],
            ),
            # 2. Blind ontology draft write without DESCRIBE -> blocked by Verification-Before-Drafting Gate
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="g2",
                        name="write_file",
                        arguments={"path": "ontology/drafts/table_loans.yaml", "content": "table: loans\nstatus: draft\nsynonyms: [贷款]\ncolumns:\n  id: 主键\nlessons:\n  - 已抽样验证\n"},
                    )
                ],
            ),
            # 3. DESCRIBE loans -> unlocks loans
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="g3", name="run_sql", arguments={"sql": "DESCRIBE loans"})],
            ),
            # 4. Now SELECT succeeds!
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="g4", name="run_sql", arguments={"sql": "SELECT COUNT(*) AS n FROM loans"})],
            ),
            Message(role="assistant", content="共 10 笔贷款。"),
        ]
    )
    agent = DataAgent(cfg, llm=llm, persist_session=False)
    try:
        res = await agent.ask("统计贷款总数")
        assert "10" in res["answer"]
        assert res["events"].count("tool_blocked") == 2
        assert "loans" in agent.inspected_tables
    finally:
        await agent.aclose()


async def test_empty_thinking_content_triggers_retry_and_describe_exempt_from_sql_cap(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "t1.csv").write_text("id,val\n1,10\n2,20\n", encoding="utf-8")
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)

    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=[str(data_dir)])],
        limits=LimitsConfig(max_sql_calls_per_turn=1),
    )

    # Turn 1: DESCRIBE t1 (metadata, should NOT consume the 1-call SQL budget)
    # Turn 2: SELECT SUM(val) FROM t1 (consumes 1/1 SQL budget)
    # Turn 3: thinking-only empty content (triggers automatic no-tool retry)
    # Turn 4: clean final answer
    scripted = [
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c1", name="run_sql", arguments={"sql": "DESCRIBE t1"})],
        ),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c2", name="run_sql", arguments={"sql": "SELECT SUM(val) AS s FROM t1"})],
        ),
        Message(role="assistant", content="", reasoning_content="spent all tokens thinking..."),
        Message(role="assistant", content="总和为 30。"),
    ]
    llm = ScriptedLLM(scripted)
    agent = DataAgent(cfg=cfg, llm=llm, persist_session=False, enforce_schema_grounding=True)
    try:
        res = await agent.ask("求 t1 的 val 总和")
        assert "30" in res["answer"]
        assert res["turn_state"]["sql_calls"] == 1
        assert res["turn_state"].get("empty_answer_retried") is True
    finally:
        await agent.aclose()


async def test_ontology_draft_schema_lint_and_reserved_write_budget(tmp_path: Path):
    # Directory name with key=value must NOT become a phantom column in DuckDB
    data_dir = tmp_path / "ttl=63d" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "sales.csv").write_text("yr,amt\n2024,100\n2025,200\n", encoding="utf-8")
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)

    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=[str(data_dir)])],
        limits=LimitsConfig(max_tool_calls_per_turn=2, max_sql_calls_per_turn=5),
    )

    # 1. DESCRIBE sales (tool 1/2)
    # 2. SELECT SUM(amt) (tool 2/2 -> main tool cap reached!)
    # 3. write_file missing synonyms/lessons -> blocked by schema lint (ontology_writes=1)
    # 4. write_file valid YAML -> allowed via reserved ontology budget even after main cap reached!
    scripted = [
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="run_sql", arguments={"sql": "DESCRIBE sales"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c2", name="run_sql", arguments={"sql": "SELECT SUM(amt) FROM sales"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c3", name="write_file", arguments={"path": "ontology/drafts/table_sales.yaml", "content": "table: sales\ncolumns:\n  yr: year\n"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c4", name="write_file", arguments={"path": "ontology/drafts/table_sales.yaml", "content": "table: sales\nstatus: draft\nobject_kind: event\ngrain: one row per year\nprimary_key: [yr]\ndescription: 销售汇总表\nsynonyms: [销售]\ncolumns:\n  yr: year\n  amt: amount\ninvariants:\n  - type: domain\n    rule: 已验证无空值\n"})]),
        Message(role="assistant", content="总销售额 300，已沉淀本体。"),
    ]
    agent = DataAgent(cfg=cfg, llm=ScriptedLLM(scripted), persist_session=False, enforce_schema_grounding=True)
    try:
        cols = [r[0] for r in agent.conn.execute("DESCRIBE sales").rows]
        assert "ttl" not in cols, f"Phantom hive partition column leaked: {cols}"
        res = await agent.ask("统计销售总额")
        assert "300" in res["answer"]
        draft = tmp_path / "ontology" / "drafts" / "table_sales.yaml"
        assert draft.exists()
        assert "status: draft" in draft.read_text(encoding="utf-8")
    finally:
        await agent.aclose()


async def test_profile_cache_working_state_and_view_folding_with_rg_recall(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    rows = ["yr,region,acres"] + [f"{2000 + i},Northwest,{1000 * (i + 1)}" for i in range(10)]
    (data_dir / "fires.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)

    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=[str(data_dir)])],
    )
    scripted = [
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="run_sql", arguments={"sql": "DESCRIBE fires"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c2", name="run_sql", arguments={"sql": "SELECT * FROM fires ORDER BY yr"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c3", name="run_sql", arguments={"sql": "SELECT COUNT(*) AS n FROM fires"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c4", name="run_sql", arguments={"sql": "DESCRIBE fires"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c5", name="rg", arguments={"pattern": "2009", "path": "outputs/_cache"})]),
        Message(role="assistant", content="完成验证。"),
    ]
    agent = DataAgent(cfg=cfg, llm=ScriptedLLM(scripted), persist_session=False)
    try:
        res = await agent.ask("测试缓存与折叠")
        assert "完成验证" in res["answer"]
        # 1. Disk cache file created in ontology/_cache/
        cache_file = tmp_path / "ontology" / "_cache" / "table_fires.yaml"
        assert cache_file.exists()
        assert "status: raw" in cache_file.read_text(encoding="utf-8")
        # 2. First DESCRIBE profiled & cached; identical 2nd DESCRIBE in same turn short-circuited, cache file hits on get()
        desc_audits = [a for a in agent.audit_log if a["meta"].get("is_profile")]
        assert len(desc_audits) == 1
        assert desc_audits[0]["meta"]["from_cache"] is False
        cached_prof = agent.tool_rt.profile_cache.get("fires")
        assert cached_prof is not None and cached_prof.from_cache is True
        # 3. WorkingState pinned in system prompt
        rendered = agent._render_prompt()
        assert "<working_state>" in rendered
        assert "fires(" in rendered
        # 4. View-only folding folded old 10-row ds_1 into 1-line handle while raw session kept full content
        view_msgs = agent.session.build_llm_messages(keep_full_recent_turns=2)
        ds1_view = [m for m in view_msgs if m.tool_call_id == "c2"][0]
        assert ds1_view.content.startswith("[folded: ds_") and "| 10行 |" in ds1_view.content
        assert "outputs/_cache/ds_" in ds1_view.content
        # 5. Small 1-row COUNT(*) result (c3) was NOT folded
        cnt_view = [m for m in view_msgs if m.tool_call_id == "c3"][0]
        assert not cnt_view.content.startswith("[folded:")
        # 6. rg successfully retrieved 2009 row from outputs/_cache/ds_1.csv
        rg_msg = [m for m in agent.session.messages if m.tool_call_id == "c5"][0]
        assert "2009,Northwest,10000" in rg_msg.content
    finally:
        await agent.aclose()


async def test_read_file_on_ontology_cache_unlocks_schema_gate_and_pins_working_state(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "orders.csv").write_text("id,amount\n1,50\n2,75\n", encoding="utf-8")
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)

    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=[str(data_dir)])],
    )
    # Pre-warm ontology/_cache/table_orders.yaml via TableProfileCache
    conn = DuckDBConnector(paths=[str(data_dir)])
    try:
        from dataagent.data.profile_cache import TableProfileCache
        pc = TableProfileCache(cache_dir=tmp_path / "ontology" / "_cache")
        pc.get_or_profile(conn, "orders")
    finally:
        conn.close()

    # New session: read_file on ontology/_cache/table_orders.yaml -> immediately SELECT without DESCRIBE!
    scripted = [
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "ontology/_cache/table_orders.yaml"})]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c2", name="run_sql", arguments={"sql": "SELECT SUM(amount) AS total FROM orders"})]),
        Message(role="assistant", content="总额 125。"),
    ]
    agent = DataAgent(cfg=cfg, llm=ScriptedLLM(scripted), persist_session=False, enforce_schema_grounding=True)
    try:
        res = await agent.ask("统计 orders 总额")
        assert "125" in res["answer"]
        assert "orders" in agent.inspected_tables
        assert "orders" in agent.pinned_schemas
        assert not any(a["is_error"] for a in agent.audit_log)
    finally:
        await agent.aclose()
