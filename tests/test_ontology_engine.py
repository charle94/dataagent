"""Tests for the Progressive Ontology Subsystem (OntologyStore, OntologyIndex, WorkingStateProjector, Web Governance)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from dataagent.config import LimitsConfig, ModelConfig, ProjectConfig
from dataagent.data.duckdb_conn import DuckDBConnector
from dataagent.data.profile_cache import TableProfileCache
from dataagent.kernel.llm import ScriptedLLM
from dataagent.kernel.types import Message, ToolCall, ToolSpec
from dataagent.ontology import (
    OntologyIndex,
    OntologyStore,
    OntologyValidationError,
    project_ontology_context,
)
from dataagent.runtime import DataAgent
from dataagent.web import create_web_app


class _ScriptedLLM(ScriptedLLM):
    def __init__(self, turns: list[Message]):
        super().__init__(turns=turns)
        self.seen_system_prompts: list[str] = []

    async def stream_turn(self, system_prompt: str, messages: list[Message], tools: list[ToolSpec]):
        self.seen_system_prompts.append(system_prompt)
        async for ev in super().stream_turn(system_prompt, messages, tools):
            yield ev


def _make_cfg(tmp_path: Path) -> ProjectConfig:
    return ProjectConfig(
        project_dir=str(tmp_path),
        model=ModelConfig(base_url="http://localhost:8000/v1", model="mock", api_key="k"),
        limits=LimitsConfig(max_tool_calls_per_turn=10, max_sql_calls_per_turn=10),
    )


def test_store_merge_on_write_preserves_lessons_and_validates_formula_sql(tmp_path: Path) -> None:
    store = OntologyStore(tmp_path / "ontology", dialect="duckdb")

    v1 = yaml.safe_dump(
        {
            "table": "loans",
            "status": "draft",
            "object_kind": "event",
            "grain": "one row per loan contract",
            "primary_key": ["loan_id"],
            "description": "贷款主表，一行代表一笔放款借据。",
            "synonyms": ["放款表", "借据"],
            "columns": {"loan_id": "借据号", "dpd": "逾期天数"},
            "relationships": [{"target": "customers", "cardinality": "N:1", "join": "loans.cust_id = customers.cust_id"}],
            "invariants": [{"type": "domain", "rule": "dpd > 90 口径不含核销借据"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    p1, m1 = store.upsert_draft("ontology/drafts/table_loans.yaml", v1)
    assert p1.is_file()
    assert m1["merged"] is False

    # Second write only mentions a new lesson and a new column -> old lesson/synonym/column MUST survive
    v2 = yaml.safe_dump(
        {
            "table": "loans",
            "status": "draft",
            "object_kind": "event",
            "grain": "one row per loan contract",
            "primary_key": ["loan_id"],
            "description": "贷款主表，一行代表一笔放款借据。",
            "synonyms": ["贷款台账"],
            "columns": {"principal": "放款本金（元）"},
            "invariants": [{"type": "domain", "rule": "principal 单位为元而非万元"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    p2, m2 = store.upsert_draft("ontology/drafts/table_loans.yaml", v2)
    assert m2["merged"] is True
    assert m2["invariants_preserved"] == 1
    assert m2["total_invariants"] == 2

    merged = yaml.safe_load(p2.read_text(encoding="utf-8"))
    inv_rules = [x["rule"] for x in merged["invariants"]]
    assert "dpd > 90 口径不含核销借据" in inv_rules
    assert "principal 单位为元而非万元" in inv_rules
    assert set(merged["synonyms"]) == {"放款表", "借据", "贷款台账"}
    assert "loan_id" in merged["columns"] and "principal" in merged["columns"]
    assert len(merged["relationships"]) == 1

    # Unsafe SQL in formula_hint must be rejected
    bad_metric = yaml.safe_dump(
        {
            "metric": "bad_rate",
            "status": "draft",
            "entity": "loan",
            "grain": "month",
            "aggregability": "non_additive",
            "population": "all active loans",
            "tables": ["loans"],
            "formula_hint": "DROP TABLE loans",
            "invariants": [{"type": "domain", "rule": "禁止写操作"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    with pytest.raises(OntologyValidationError):
        store.upsert_draft("ontology/drafts/metric_bad_rate.yaml", bad_metric)

    # Valid SELECT SQL in formula_hint is accepted
    good_metric = yaml.safe_dump(
        {
            "metric": "m3_rate",
            "status": "draft",
            "entity": "loan",
            "grain": "month",
            "aggregability": "non_additive",
            "population": "non-test active loans",
            "tables": ["loans"],
            "formula_hint": "SELECT SUM(CASE WHEN dpd > 90 THEN principal ELSE 0 END) / SUM(principal) FROM loans",
            "invariants": [{"type": "domain", "rule": "分子分母均需剔除测试单"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    pm, _ = store.upsert_draft("ontology/drafts/metric_m3_rate.yaml", good_metric)
    assert pm.is_file()


def test_promote_to_certified_precedence_and_schema_drift(tmp_path: Path) -> None:
    onto_root = tmp_path / "ontology"
    store = OntologyStore(onto_root, dialect="duckdb")
    idx = OntologyIndex(onto_root)

    draft_yaml = yaml.safe_dump(
        {
            "table": "orders",
            "status": "draft",
            "object_kind": "event",
            "grain": "one row per order",
            "primary_key": ["order_id"],
            "description": "订单表",
            "synonyms": ["交易流水"],
            "columns": {"order_id": "订单号", "amount": "金额", "legacy_col": "历史字段"},
            "invariants": [{"type": "domain", "rule": "退款单 status='REFUND' 需剔除"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    store.upsert_draft("ontology/drafts/table_orders.yaml", draft_yaml)

    dest, meta = store.promote_to_certified(
        "drafts/table_orders.yaml",
        physical_columns=["order_id", "amount", "legacy_col"],
    )
    assert dest.is_file()
    assert not (onto_root / "drafts" / "table_orders.yaml").exists()
    assert meta["status"] == "certified"
    assert meta["certified_at"].endswith("Z")
    assert len(meta["schema_fingerprint"]) == 16

    # Even if a draft with the same table name appears later, certified MUST win
    shadow_draft = yaml.safe_dump(
        {
            "table": "orders",
            "status": "draft",
            "object_kind": "event",
            "grain": "one row per order",
            "primary_key": ["order_id"],
            "description": "草稿覆盖尝试",
            "synonyms": ["草稿同义词"],
            "columns": {"order_id": "id"},
            "invariants": [{"type": "key", "rule": "order_id 唯一"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    store.upsert_draft("ontology/drafts/table_orders.yaml", shadow_draft)

    entry = idx.get_table("orders")
    assert entry is not None
    assert entry.status == "certified"
    assert entry.description == "订单表"

    # Detect schema drift when physical table adds `channel` and drops `legacy_col`
    drift = idx.detect_drift("orders", ["order_id", "amount", "channel"])
    assert drift is not None
    assert "channel" in drift.added_columns
    assert "legacy_col" in drift.missing_columns
    assert "Schema Drift" in drift.format_line()

    # Coverage stats
    cov = idx.coverage_stats({"orders", "customers"})
    assert cov["certified_tables"] == 1
    assert cov["total_tables"] == 2
    assert cov["certified_coverage_pct"] == 50.0

    # Budget-capped context projection includes [CERTIFIED] and [Schema Drift]
    lines, hits = project_ontology_context(
        index=idx,
        user_query="查一下交易流水总额",
        inspected_tables={"orders"},
        physical_columns_by_table={"orders": ["order_id", "amount", "channel"]},
    )
    joined = "\n".join(lines)
    assert hits == 1
    assert "[CERTIFIED]" in joined
    assert "Schema Drift" in joined


@pytest.mark.asyncio
async def test_runtime_projects_certified_ontology_and_merges_drafts(tmp_path: Path) -> None:
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "ontology" / "certified").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)

    # Pre-seed a certified metric
    (tmp_path / "ontology" / "certified" / "metric_gmv.yaml").write_text(
        yaml.safe_dump(
            {
                "metric": "gmv",
                "status": "certified",
                "description": "有效成交总额",
                "synonyms": ["成交额", "流水"],
                "tables": ["sales"],
                "formula_hint": "SELECT SUM(amt) FROM sales WHERE status = 'PAID'",
                "lessons": ["必须过滤 status = 'PAID'"],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "sales.csv").write_text("id,amt,status\n1,100.0,PAID\n2,50.0,CANCELLED\n", encoding="utf-8")
    conn = DuckDBConnector(paths=[str(data_dir)])

    draft_v1 = yaml.safe_dump(
        {
            "table": "sales",
            "status": "draft",
            "object_kind": "event",
            "grain": "one row per order",
            "primary_key": ["id"],
            "description": "销售订单表",
            "synonyms": ["销售表"],
            "columns": {"id": "主键", "amt": "金额"},
            "invariants": [{"type": "domain", "rule": "经验1：amt 单位为元"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    draft_v2 = yaml.safe_dump(
        {
            "table": "sales",
            "status": "draft",
            "object_kind": "event",
            "grain": "one row per order",
            "primary_key": ["id"],
            "description": "销售订单表",
            "synonyms": ["订单明细"],
            "columns": {"status": "状态"},
            "invariants": [{"type": "domain", "rule": "经验2：仅 PAID 计入成交"}],
        },
        allow_unicode=True,
        sort_keys=False,
    )

    llm = _ScriptedLLM(
        [
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="run_sql", arguments={"sql": "DESCRIBE sales"})],
            ),
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="write_file",
                        arguments={"path": "ontology/drafts/table_sales.yaml", "content": draft_v1},
                    )
                ],
            ),
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="write_file",
                        arguments={"path": "ontology/drafts/table_sales.yaml", "content": draft_v2},
                    )
                ],
            ),
            Message(role="assistant", content="已完成统计与本体沉淀。"),
        ]
    )

    agent = DataAgent(cfg=_make_cfg(tmp_path), conn=conn, llm=llm, persist_session=False)
    try:
        res = await agent.ask("统计一下成交额 GMV")
        assert "已完成" in res["answer"]
        assert agent.certified_hits >= 1
        # System prompt seen by LLM must have injected the [CERTIFIED] metric gmv into <working_state>
        assert any("[CERTIFIED]" in sp and "必须过滤 status = 'PAID'" in sp for sp in llm.seen_system_prompts)

        # Verify monotonic merge on table_sales.yaml
        merged = yaml.safe_load((tmp_path / "ontology" / "drafts" / "table_sales.yaml").read_text(encoding="utf-8"))
        inv_rules = [x["rule"] for x in merged["invariants"]]
        assert "经验1：amt 单位为元" in inv_rules
        assert "经验2：仅 PAID 计入成交" in inv_rules
        assert set(merged["synonyms"]) == {"销售表", "订单明细"}
    finally:
        await agent.aclose()


def test_web_api_ontology_save_and_certify(tmp_path: Path) -> None:
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "ontology" / "certified").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)

    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "loans.csv").write_text("loan_id,principal\n1,1000.0\n", encoding="utf-8")
    conn = DuckDBConnector(paths=[str(data_dir)])

    # Populate _cache so certify attaches schema_fingerprint automatically
    pc = TableProfileCache(cache_dir=tmp_path / "ontology" / "_cache")
    pc.get_or_profile(conn, "loans")

    draft_path = tmp_path / "ontology" / "drafts" / "table_loans.yaml"
    draft_path.write_text(
        yaml.safe_dump(
            {
                "table": "loans",
                "status": "draft",
                "synonyms": ["贷款"],
                "columns": {"loan_id": "借据号", "principal": "本金"},
                "lessons": ["已抽样核验"],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    app = create_web_app(
        cfg=_make_cfg(tmp_path),
        conn=conn,
        llm_factory=lambda _c: _ScriptedLLM([]),
    )
    with TestClient(app) as client:
        # 1. Reject invalid YAML on /api/ontology/save
        r_bad = client.post(
            "/api/ontology/save",
            json={"path": "drafts/table_loans.yaml", "content": "not: [valid: yaml"},
        )
        assert r_bad.status_code == 400

        # 2. Save valid edit
        updated_yaml = draft_path.read_text(encoding="utf-8") + "description: 经业务方修订的贷款主表\n"
        r_save = client.post(
            "/api/ontology/save",
            json={"path": "drafts/table_loans.yaml", "content": updated_yaml},
        )
        assert r_save.status_code == 200
        assert r_save.json()["ok"] is True

        # 3. Promote to certified
        r_cert = client.post(
            "/api/ontology/certify",
            json={"path": "drafts/table_loans.yaml", "content": updated_yaml},
        )
        assert r_cert.status_code == 200
        cdata = r_cert.json()
        assert cdata["ok"] is True
        assert cdata["status"] == "certified"
        assert len(cdata["schema_fingerprint"]) == 16
        assert not draft_path.exists()
        assert (tmp_path / "ontology" / "certified" / "table_loans.yaml").is_file()

        # 4. /api/status reflects 100% certified coverage
        st = client.get("/api/status").json()
        cov = st["ontology"]["coverage"]
        assert cov["certified_tables"] == 1
        assert cov["total_tables"] == 1
        assert cov["certified_coverage_pct"] == 100.0


@pytest.mark.asyncio
async def test_certified_ontology_auto_grounds_cached_table_with_zero_gate_blocks(tmp_path: Path) -> None:
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "ontology" / "certified").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "sales.csv").write_text("id,amt,status\n1,100.0,PAID\n2,50.0,CANCELLED\n", encoding="utf-8")
    conn = DuckDBConnector(paths=[str(data_dir)])

    # Pre-warm _cache and seed certified metric
    pc = TableProfileCache(cache_dir=tmp_path / "ontology" / "_cache")
    pc.get_or_profile(conn, "sales")
    (tmp_path / "ontology" / "certified" / "metric_gmv.yaml").write_text(
        yaml.safe_dump(
            {
                "metric": "gmv",
                "status": "certified",
                "description": "有效成交总额",
                "synonyms": ["成交额"],
                "tables": ["sales"],
                "formula_hint": "SELECT SUM(amt) FROM sales WHERE status = 'PAID'",
                "lessons": ["仅计入 PAID"],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    # First step directly runs SELECT without DESCRIBE -> MUST succeed with 0 gate blocks!
    llm = _ScriptedLLM(
        [
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="run_sql",
                        arguments={"sql": "SELECT SUM(amt) AS gmv FROM sales WHERE status = 'PAID'"},
                    )
                ],
            ),
            Message(role="assistant", content="GMV 为 100。"),
        ]
    )
    agent = DataAgent(cfg=_make_cfg(tmp_path), conn=conn, llm=llm, persist_session=False, enforce_schema_grounding=True)
    try:
        res = await agent.ask("统计一下成交额 GMV")
        assert "100" in res["answer"]
        assert "tool_blocked" not in res["events"]
        assert "sales" in agent.inspected_tables
        assert "sales" in agent.pinned_schemas
    finally:
        await agent.aclose()
