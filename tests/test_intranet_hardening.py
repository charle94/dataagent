"""Regression tests for intranet Impala hardening, SHOW PARTITIONS, strict ontology lint, and IDF-ranked rg."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from dataagent.config import ProjectConfig
from dataagent.data.base import DataConnector, QueryResult
from dataagent.data.impala_conn import ImpalaJdbcConnector
from dataagent.data.sql_guard import validate_readonly_sql
from dataagent.ontology import OntologyStore, OntologyValidationError
from dataagent.tools.core_tools import ToolRuntime, build_core_tools
from dataagent.tools.rg_engine import run_rg
from dataagent.tools.sandbox import NamedRoot


def test_sql_guard_allows_show_partitions_and_blocks_bare_show_tables_in_impala():
    ok_part = validate_readonly_sql("SHOW PARTITIONS dws.dws_f01_crdt_appl_s_d", dialect="hive")
    assert ok_part.ok is True
    assert ok_part.is_metadata_query is True

    ok_db_tables = validate_readonly_sql("SHOW TABLES IN dws", dialect="hive")
    assert ok_db_tables.ok is True
    assert ok_db_tables.is_metadata_query is True

    bad_bare = validate_readonly_sql("SHOW TABLES", dialect="hive")
    assert bad_bare.ok is False
    assert "SHOW TABLES IN" in (bad_bare.error or "")

    bad_like = validate_readonly_sql("SHOW TABLES LIKE '*rate*'", dialect="hive")
    assert bad_like.ok is False

    # DuckDB still allows bare SHOW TABLES
    ok_duck = validate_readonly_sql("SHOW TABLES", dialect="duckdb")
    assert ok_duck.ok is True


@pytest.mark.asyncio
async def test_run_sql_show_partitions_surfaces_latest_tail_partitions(tmp_path: Path):
    class _FakeImpalaPartitionsConn(DataConnector):
        dialect = "hive"

        def list_table_names(self) -> list[str]:
            return []

        def execute(self, sql: str, max_rows: int = 1000, timeout_seconds: float | None = 30.0) -> QueryResult:
            rows = [[f"2026{m:02d}{d:02d}", 1000, "10MB"] for m in range(1, 13) for d in range(1, 15)]
            rows.append(["Total", 168000, "1.6GB"])
            return QueryResult(columns=["dt", "#Rows", "Size"], rows=rows[:max_rows], sql=sql, elapsed_ms=120.0)

        def close(self) -> None:
            pass

    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)
    cfg = ProjectConfig(project_dir=str(tmp_path))
    rt = ToolRuntime(cfg=cfg, conn=_FakeImpalaPartitionsConn())
    tools = {t.name: t for t in build_core_tools(rt)}

    res = await tools["run_sql"].execute({"sql": "SHOW PARTITIONS dws.dws_f01_crdt_appl_s_d"})
    assert not res.is_error
    assert "共检测到 168 个分区" in res.content
    assert "最早: `20260101`" in res.content
    assert "最新: `20261214`" in res.content
    assert "20261214" in res.content


def test_impala_connector_serializes_concurrent_calls_and_enforces_jdbc_timeout():
    events: list[str] = []
    timeouts_seen: list[int] = []

    class _FakeMeta:
        def getColumnCount(self) -> int:
            return 1

        def getColumnLabel(self, _idx: int) -> str:
            return "c"

    class _FakeRS:
        def __init__(self) -> None:
            self._done = False

        def getMetaData(self) -> _FakeMeta:
            return _FakeMeta()

        def next(self) -> bool:
            if not self._done:
                self._done = True
                return True
            return False

        def getObject(self, _idx: int) -> Any:
            return 42

        def close(self) -> None:
            pass

    class _FakeStmt:
        def setQueryTimeout(self, sec: int) -> None:
            timeouts_seen.append(sec)

        def execute(self, sql: str) -> bool:
            events.append(f"start:{sql}")
            time.sleep(0.08)
            events.append(f"end:{sql}")
            return True

        def getResultSet(self) -> _FakeRS:
            return _FakeRS()

        def close(self) -> None:
            pass

    class _FakeJConn:
        def createStatement(self) -> _FakeStmt:
            return _FakeStmt()

    class _FakeWrapperConn:
        jconn = _FakeJConn()

    conn = ImpalaJdbcConnector.__new__(ImpalaJdbcConnector)
    conn._conn = _FakeWrapperConn()
    conn._exec_lock = threading.Lock()
    conn._generated_jaas = None

    t1 = threading.Thread(target=lambda: conn.execute("q1", timeout_seconds=30.0))
    t2 = threading.Thread(target=lambda: conn.execute("q2", timeout_seconds=25.0))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # Must strictly serialize: first query finishes before second starts
    assert events[0].startswith("start:")
    assert events[1] == "end:" + events[0].split(":")[1]
    assert events[2].startswith("start:")
    assert events[3] == "end:" + events[2].split(":")[1]
    assert sorted(timeouts_seen) == [25, 30]


def test_ontology_strict_anti_data_pollution_lint(tmp_path):
    store = OntologyStore(tmp_path / "ontology")

    # 1. Forbidden snapshot key rejected
    bad_key_yaml = (
        "metric: pass_rate\nstatus: draft\nentity: loan\ngrain: month\naggregability: non_additive\n"
        "population: all apps\ntables: [dws_loan]\nformula_hint: 'COUNT(*)'\n"
        "invariants: [{type: domain, rule: ok}]\nreference_results_2026: {total: 100}\n"
    )
    with pytest.raises(OntologyValidationError, match="非标准顶层字段"):
        store.upsert_draft("ontology/drafts/metric_pass_rate.yaml", bad_key_yaml)

    # 2. Hardcoded 8-digit partition date in formula_hint rejected
    bad_dt_yaml = (
        "metric: pass_rate\nstatus: draft\nentity: loan\ngrain: month\naggregability: non_additive\n"
        "population: all apps\ntables: [dws_loan]\n"
        "formula_hint: \"SELECT COUNT(*) FROM dws_loan WHERE dt='20261213'\"\n"
        "invariants: [{type: temporal, rule: must lock partition}]\n"
    )
    with pytest.raises(OntologyValidationError, match="硬编码"):
        store.upsert_draft("ontology/drafts/metric_pass_rate.yaml", bad_dt_yaml)

    # 3. Large formatted snapshot count rejected
    bad_count_yaml = (
        "metric: pass_rate\nstatus: draft\nentity: loan\ngrain: month\naggregability: non_additive\n"
        "population: all apps\ntables: [dws_loan]\nformula_hint: 'COUNT(*)'\n"
        "invariants: [{type: domain, rule: '总放款 113,258 笔'}]\n"
    )
    with pytest.raises(OntologyValidationError, match="快照数字"):
        store.upsert_draft("ontology/drafts/metric_pass_rate.yaml", bad_count_yaml)

    # 4. DEPRECATED zombie draft rejected
    bad_dep_yaml = (
        "metric: DEPRECATED_old_metric\nstatus: draft\nentity: loan\ngrain: month\naggregability: additive\n"
        "population: all\ntables: [dws_loan]\nformula_hint: 'SUM(amt)'\n"
        "invariants: [{type: lineage, rule: replaced}]\n"
    )
    with pytest.raises(OntologyValidationError, match="DEPRECATED"):
        store.upsert_draft("ontology/drafts/metric_old.yaml", bad_dep_yaml)

    # 5. Statistical/ML methodology pollution rejected (belongs in skills/, not ontology/)
    bad_meth_yaml = (
        "metric: suppression_eff\nstatus: draft\nentity: fire\ngrain: incident\naggregability: non_additive\n"
        "population: all fires\ntables: [noaa_wildfires]\n"
        "formula_hint: 'OLS(LN(duration) ~ treatment) + IPW propensity matching'\n"
        "invariants: [{type: domain, rule: 'check p-value < 0.05'}]\n"
    )
    with pytest.raises(OntologyValidationError, match="skills/"):
        store.upsert_draft("ontology/drafts/metric_suppression_eff.yaml", bad_meth_yaml)

    # 6. Clean strict formal ontology metric accepted
    clean_yaml = (
        "metric: pass_rate\nname_cn: 审批通过率\nstatus: draft\nentity: loan_application\n"
        "grain: month\naggregability: non_additive\npopulation: 有效进件（剔除测试单）\n"
        "tables: [dws_loan]\nformula_hint: \"SUM(CASE WHEN status='PASS' THEN 1 ELSE 0 END) / COUNT(*)\"\n"
        "source_refs: [history/code/pass_rate.sql]\n"
        "invariants:\n  - type: temporal\n    rule: 查询时必须按 dt 锁定最新单分区\n"
    )
    path_ok, _ = store.upsert_draft("ontology/drafts/metric_pass_rate.yaml", clean_yaml)
    assert path_ok.is_file()


def test_rg_idf_ranking_skips_cache_and_surfaces_high_signal_lines_across_files(tmp_path: Path):
    onto = tmp_path / "ontology"
    (onto / "_cache").mkdir(parents=True)
    (onto / "certified").mkdir(parents=True)
    hist = tmp_path / "history"
    (hist / "code" / "knowledge_base").mkdir(parents=True)
    (hist / "code" / "20250401").mkdir(parents=True)
    (hist / "code" / "20261207").mkdir(parents=True)

    # Noisy cache file with 30 mentions
    (onto / "_cache" / "table_noisy.yaml").write_text("\n".join(["# 自营 rate"] * 30), encoding="utf-8")
    # Old noisy 2025 file with 25 generic mentions of 'rate'
    (hist / "code" / "20250401" / "old_bi.sql").write_text("\n".join(["-- SELECT rate FROM t"] * 25), encoding="utf-8")
    # High-signal glossary + 2026 script with rare specific term 'loanrate' + '自营'
    (hist / "code" / "knowledge_base" / "01_glossary.md").write_text(
        "## 自营口径定义\n自营产品必须使用 prod_mode_name='用户自营'。\n",
        encoding="utf-8",
    )
    (hist / "code" / "20261207" / "自营定价.sql").write_text(
        "SELECT loanrate FROM dwd_risk.dwd_thrd_fico_decis_info_zy_i WHERE flowid='10002' -- 自营授信定价\n",
        encoding="utf-8",
    )

    roots = [NamedRoot("ontology", onto), NamedRoot("history", hist)]
    ok, out, total = run_rg(roots, "自营|loanrate|rate", max_matches=6)
    assert ok is True
    assert "ontology/_cache/" not in out
    assert "高相关命中文件 Top" in out
    assert "01_glossary.md" in out
    assert "自营定价.sql" in out
    # High-signal 2026/glossary files must rank ahead of old_bi.sql
    assert out.find("自营定价.sql") < out.find("old_bi.sql")


@pytest.mark.asyncio
async def test_history_first_grounding_gate_blocks_blind_select_until_rg(tmp_path: Path):
    from dataagent.config import SourceConfig
    from dataagent.kernel.llm import ScriptedLLM
    from dataagent.kernel.types import Message, ToolCall
    from dataagent.runtime import DataAgent

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "loans.csv").write_text("id,prod_mode,apprv\n1,用户自营,997\n2,平台自营,997\n", encoding="utf-8")
    hist_dir = tmp_path / "history"
    hist_dir.mkdir()
    (hist_dir / "glossary.md").write_text("自营口径必须使用 prod_mode='用户自营'\n", encoding="utf-8")

    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        history_dir="history",
        sources=[SourceConfig(type="files", paths=[str(data_dir)])],
    )
    scripted = [
        # 1. DESCRIBE loans (metadata -> always allowed)
        Message(role="assistant", content="", tool_calls=[ToolCall(id="h1", name="run_sql", arguments={"sql": "DESCRIBE loans"})]),
        # 2. Blind SELECT before rg -> blocked by History-First Grounding Gate!
        Message(role="assistant", content="", tool_calls=[ToolCall(id="h2", name="run_sql", arguments={"sql": "SELECT COUNT(*) FROM loans"})]),
        # 3. Call rg on history -> unlocks History-First Gate
        Message(role="assistant", content="", tool_calls=[ToolCall(id="h3", name="rg", arguments={"pattern": "自营"})]),
        # 4. Now SELECT succeeds!
        Message(role="assistant", content="", tool_calls=[ToolCall(id="h4", name="run_sql", arguments={"sql": "SELECT COUNT(*) AS n FROM loans WHERE prod_mode='用户自营'"})]),
        Message(role="assistant", content="用户自营共 1 笔。"),
    ]
    agent = DataAgent(cfg=cfg, llm=ScriptedLLM(scripted), persist_session=False, enforce_schema_grounding=True)
    try:
        events = [ev async for ev in agent.stream("查一下自营笔数")]
        assert any(m.role == "tool" and "口径收敛门禁" in (m.content or "") for m in agent.session.messages)
        assert "1 笔" in (agent.session.messages[-1].content or "")
    finally:
        agent.conn.close()


def test_pi_style_token_budget_compaction_and_structured_checkpoint():
    from dataagent.kernel.session import SessionLog
    from dataagent.kernel.types import Message, ToolCall

    sess = SessionLog(path=None)
    # 50 short messages (~2,000 tokens total) must NOT compact under 256K window
    for i in range(25):
        sess.append(Message(role="user", content=f"问题 {i}"))
        sess.append(Message(role="assistant", content=f"回答 {i}"))
    assert sess.compact_if_needed(
        max_messages=200, keep_recent=32, enabled=True, context_window=256_000, reserve_tokens=16_384, keep_recent_tokens=32_000
    ) is False

    # Disabled compaction never compacts even under tiny window
    assert sess.compact_if_needed(enabled=False, context_window=500, reserve_tokens=100, keep_recent_tokens=100) is False

    # When token budget IS exceeded, produces structured checkpoint keeping read_file + dataset_id
    sess2 = SessionLog(path=None)
    sess2.append(Message(role="user", content="查询自营通过率"))
    sess2.append(Message(role="assistant", content="", tool_calls=[ToolCall(id="t1", name="read_file", arguments={"path": "history/glossary.md"})]))
    sess2.append(Message(role="tool", tool_call_id="t1", tool_name="read_file", content="自营=用户自营 " * 400))
    sess2.append(Message(role="assistant", content="", tool_calls=[ToolCall(id="t2", name="run_sql", arguments={"sql": "SELECT 1"})]))
    sess2.append(Message(role="tool", tool_call_id="t2", tool_name="run_sql", content="ok", meta={"dataset_id": "ds_abc123", "row_count": 6}))
    for i in range(6):
        sess2.append(Message(role="user", content=f"后续追问 {i} " + "x" * 200))
        sess2.append(Message(role="assistant", content=f"后续回复 {i} " + "y" * 200))

    did_compact = sess2.compact_if_needed(
        max_messages=200, keep_recent=4, enabled=True, context_window=2000, reserve_tokens=500, keep_recent_tokens=400
    )
    assert did_compact is True
    summary = sess2.messages[0].content
    assert "history/glossary.md" in summary
    assert "ds_abc123" in summary
    assert "查询自营通过率" in summary


def test_excel_write_auto_versions_on_permission_error(tmp_path: Path, monkeypatch):
    import openpyxl
    from dataagent.data.excel_io import write_excel_file

    target = tmp_path / "report.xlsx"
    orig_save = openpyxl.Workbook.save

    def _flaky_save(self, filename):
        if str(filename) == str(target):
            raise PermissionError("Locked by Excel")
        return orig_save(self, filename)

    monkeypatch.setattr(openpyxl.Workbook, "save", _flaky_save)
    saved = write_excel_file((["a", "b"], [[1, 2]]), target)
    assert saved.name == "report_v2.xlsx"
    assert saved.is_file()


def test_strict_formal_ontology_schema_and_fanout_and_dedup(tmp_path):
    from dataagent.data.profile_cache import TableProfile, TableProfileCache
    from dataagent.data.sql_guard import detect_join_fanout_risk
    from dataagent.ontology.store import OntologyStore, OntologyValidationError

    store = OntologyStore(tmp_path / "ontology")

    # 1. Legacy `lessons` key strictly rejected
    legacy = (
        "table: t1\nstatus: draft\nobject_kind: event\ngrain: row\nprimary_key: [id]\n"
        "description: 订单表\nsynonyms: [a]\ncolumns:\n  id: 主键\nlessons:\n  - old\n"
    )
    with pytest.raises(OntologyValidationError, match="invariants"):
        store.validate_draft_yaml("ontology/drafts/table_t1.yaml", legacy)

    # 2. Invalid object_kind rejected
    bad_kind = (
        "table: t1\nstatus: draft\nobject_kind: messy\ngrain: row\nprimary_key: [id]\n"
        "description: 订单表\nsynonyms: [a]\ncolumns:\n  id: 主键\ninvariants:\n  - {type: key, rule: id唯一}\n"
    )
    with pytest.raises(OntologyValidationError, match="object_kind"):
        store.validate_draft_yaml("ontology/drafts/table_t1.yaml", bad_kind)

    # 3. Description > 240 chars rejected
    long_desc = (
        "table: t1\nstatus: draft\nobject_kind: event\ngrain: row\nprimary_key: [id]\n"
        f"description: {'长' * 250}\nsynonyms: [a]\ncolumns:\n  id: 主键\ninvariants:\n  - {{type: key, rule: id唯一}}\n"
    )
    with pytest.raises(OntologyValidationError, match="240"):
        store.validate_draft_yaml("ontology/drafts/table_t1.yaml", long_desc)

    # 4. Fake slash-merged column key rejected
    slash_col = (
        "table: t1\nstatus: draft\nobject_kind: event\ngrain: row\nprimary_key: [id]\n"
        "description: 订单表\nsynonyms: [a]\ncolumns:\n  'col_a / col_b': 拼接列\ninvariants:\n  - {type: key, rule: id唯一}\n"
    )
    with pytest.raises(OntologyValidationError, match="拼接列名"):
        store.validate_draft_yaml("ontology/drafts/table_t1.yaml", slash_col)

    # 5. Relationship missing cardinality rejected
    bad_rel = (
        "table: t1\nstatus: draft\nobject_kind: event\ngrain: row\nprimary_key: [id]\n"
        "description: 订单表\nsynonyms: [a]\ncolumns:\n  id: 主键\n"
        "relationships:\n  - {target: t2, join: 't1.id = t2.id'}\n"
        "invariants:\n  - {type: key, rule: id唯一}\n"
    )
    with pytest.raises(OntologyValidationError, match="cardinality"):
        store.validate_draft_yaml("ontology/drafts/table_t1.yaml", bad_rel)

    # 6. Bounded merge caps invariants at 8
    d1 = (
        "table: t1\nstatus: draft\nobject_kind: event\ngrain: row\nprimary_key: [id]\n"
        "description: 订单表\nsynonyms: [a]\ncolumns:\n  id: 主键\ninvariants:\n"
        + "".join(f"  - {{type: domain, rule: 'old_rule_{i}'}}\n" for i in range(6))
    )
    d2 = (
        "table: t1\nstatus: draft\nobject_kind: event\ngrain: row\nprimary_key: [id]\n"
        "description: 订单表\nsynonyms: [b]\ncolumns:\n  id: 主键\ninvariants:\n"
        + "".join(f"  - {{type: domain, rule: 'new_rule_{i}'}}\n" for i in range(5))
    )
    store.upsert_draft("ontology/drafts/table_t1.yaml", d1)
    _, meta = store.upsert_draft("ontology/drafts/table_t1.yaml", d2)
    assert meta["total_invariants"] == 8

    # 7. NVIDIA-inspired JOIN Fanout detector flags non-unique right join key under SUM()
    pc = TableProfileCache(tmp_path / "ontology" / "_cache")
    pc.save(TableProfile(table="orders", columns=[("order_id", "BIGINT"), ("amt", "DOUBLE")], cached_at=1e12, distinct_ratios={"order_id": 1.0}))
    pc.save(TableProfile(table="payments", columns=[("order_id", "BIGINT"), ("paid", "DOUBLE")], cached_at=1e12, distinct_ratios={"order_id": 0.45}))
    risk = detect_join_fanout_risk(
        "SELECT SUM(o.amt) FROM orders o JOIN payments p ON o.order_id = p.order_id",
        dialect="duckdb",
        profile_cache=pc,
    )
    assert risk is not None
    assert risk[0] == "payments" and risk[1] == "order_id" and risk[2] == 0.45

    # Unique right join key passes cleanly
    pc.save(TableProfile(table="customers", columns=[("cust_id", "BIGINT")], cached_at=1e12, distinct_ratios={"cust_id": 1.0}))
    assert detect_join_fanout_risk(
        "SELECT SUM(o.amt) FROM orders o JOIN customers c ON o.order_id = c.cust_id",
        dialect="duckdb",
        profile_cache=pc,
    ) is None


def test_ontology_index_projects_strict_invariants_and_metric_alias(tmp_path):
    from dataagent.ontology import OntologyIndex, OntologyStore, project_ontology_context

    onto_root = tmp_path / "ontology"
    store = OntologyStore(onto_root)
    store.upsert_draft(
        "ontology/drafts/metric_m3_dpd.yaml",
        (
            "metric: m3_dpd_rate\nname_cn: M3逾期率\nmetric_alias: [90天逾期率]\nstatus: draft\n"
            "entity: loan\ntables: [dws_loan]\ngrain: month\naggregability: non_additive\n"
            "population: 在贷有效借据\nformula_hint: 'SUM(ovd_bal) / SUM(bal)'\n"
            "invariants:\n  - {type: temporal, rule: 必须锁单分区}\n"
        ),
    )
    idx = OntologyIndex(onto_root)
    lines, _ = project_ontology_context(idx, "查一下90天逾期率", set(), {})
    joined = "\n".join(lines)
    assert "non_additive" in joined
    assert "在贷有效借据" in joined
    assert "[temporal] 必须锁单分区" in joined
