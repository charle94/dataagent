"""Tests for deterministic Join Graph (history SQL AST, Impala comments, sample overlap, dictionary linking)."""

from __future__ import annotations

from pathlib import Path

from dataagent.config import ProjectConfig, SourceConfig
from dataagent.data.base import DataConnector, QueryResult
from dataagent.data.join_graph import (
    discover_sample_joins,
    extract_history_joins,
    find_dictionary_tables,
)
from dataagent.data.profile_cache import TableProfile, TableProfileCache
from dataagent.runtime import DataAgent


class _FakeImpalaConn(DataConnector):
    dialect = "hive"

    def list_table_names(self) -> list[str]:
        return ["dwd_loans", "dim_customer"]

    def execute(self, sql: str, max_rows: int = 1000, timeout_seconds: float = 30.0) -> QueryResult:
        if sql.upper().startswith("DESCRIBE"):
            return QueryResult(
                sql=sql,
                columns=["name", "type", "comment"],
                rows=[
                    ["loan_id", "bigint", "贷款流水号"],
                    ["cust_no", "string", "客户编号(6位补零，关联dim_customer.cid)"],
                ],
                elapsed_ms=2.0,
            )
        return QueryResult(
            sql=sql,
            columns=["loan_id", "cust_no"],
            rows=[[10001, "045421"], [10002, "045422"]],
            elapsed_ms=2.0,
        )

    def close(self) -> None:
        pass


def test_extract_history_joins_parses_aliases_and_lpad_to_cache(tmp_path: Path):
    hist = tmp_path / "history"
    hist.mkdir()
    (hist / "risk_join.sql").write_text(
        """
        SELECT l.loan_id, c.cust_name
        FROM dwd_loans l
        LEFT JOIN dim_customer c
          ON LPAD(CAST(l.cust_id AS STRING), 6, '0') = c.customer_no
        WHERE l.dt = '2026-12-01';
        """,
        encoding="utf-8",
    )
    cache_dir = tmp_path / "ontology" / "_cache"
    edges = extract_history_joins(hist, cache_dir, dialect="hive")
    assert len(edges) == 1
    e = edges[0]
    assert e.left_table == "dwd_loans" and e.left_col == "cust_id"
    assert e.right_table == "dim_customer" and e.right_col == "customer_no"
    assert "LPAD" in e.on_expr.upper()
    assert (cache_dir / "join_graph.yaml").exists()

    # Second call hits disk cache cleanly
    edges2 = extract_history_joins(hist, cache_dir, dialect="hive")
    assert len(edges2) == 1
    assert edges2[0].on_expr == e.on_expr


def test_impala_describe_preserves_column_comments(tmp_path: Path):
    pc = TableProfileCache(cache_dir=tmp_path / "ontology" / "_cache")
    prof, err = pc.get_or_profile(_FakeImpalaConn(), "dwd_loans")
    assert err is None and prof is not None
    assert prof.comments["loan_id"] == "贷款流水号"
    assert "客户编号" in prof.comments["cust_no"]
    assert "贷款流水号" in prof.to_markdown()
    assert "贷款流水号" in prof.to_compact_signature()

    # Reload from disk preserves comments
    pc2 = TableProfileCache(cache_dir=tmp_path / "ontology" / "_cache")
    prof2 = pc2.get("dwd_loans")
    assert prof2 is not None and prof2.comments["loan_id"] == "贷款流水号"


def test_sample_overlap_detects_leading_zero_mismatch_and_dictionary_table():
    p1 = TableProfile(
        table="noaa_wildfires",
        columns=[("station_verified_in_psa", "BIGINT")],
        samples={"station_verified_in_psa": ["45421", "42603"]},
        sample_pool={"station_verified_in_psa": ["45421", "42603", "45440"]},
    )
    p2 = TableProfile(
        table="publicview_raws",
        columns=[("NWS ID", "VARCHAR")],
        samples={"NWS ID": ["045421", "042603"]},
        sample_pool={"NWS ID": ["045421", "042603", "227701"]},
    )
    edges = discover_sample_joins({"noaa_wildfires": p1, "publicview_raws": p2}, {"publicview_raws"})
    assert len(edges) == 1
    assert edges[0].left_col == "station_verified_in_psa" or edges[0].right_col == "station_verified_in_psa"
    assert "前导零" in edges[0].on_expr

    dicts = find_dictionary_tables(
        {"noaa_wildfires"},
        {"noaa_wildfires": "noaa_wildfires", "noaa_wildfires_variabledescrip": "noaa_wildfires_variabledescrip"},
    )
    assert dicts == [("noaa_wildfires", "noaa_wildfires_variabledescrip")]


def test_runtime_projects_history_joins_into_working_state(tmp_path: Path):
    hist = tmp_path / "history"
    hist.mkdir()
    (hist / "etl.sql").write_text(
        "SELECT * FROM dwd_loans a JOIN dim_customer b ON a.cust_no = b.cid",
        encoding="utf-8",
    )
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    cfg = ProjectConfig(project_dir=str(tmp_path), history_dir="history")
    agent = DataAgent(cfg=cfg, conn=_FakeImpalaConn(), persist_session=False)
    agent.inspected_tables.add("dwd_loans")
    rendered = agent._render_prompt()
    assert "<working_state>" in rendered
    assert "dwd_loans.cust_no = dim_customer.cid" in rendered
    assert "history/etl.sql" in rendered
