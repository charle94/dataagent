from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pi_data_agent.catalog.profile import build_catalog
from pi_data_agent.connectors.duckdb_connector import DuckDBConnector
from pi_data_agent.ontology.models import Concept, Ontology
from pi_data_agent.ontology.progressive import merge_ontology, progressive_infer


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample_data"
HISTORY = ROOT / "examples" / "history_code"


@pytest.fixture
def conn_catalog():
    conn = DuckDBConnector(paths=[str(SAMPLE)], read_only=False)
    catalog = build_catalog(conn)
    yield conn, catalog
    conn.close()


def test_merge_does_not_overwrite_certified():
    base = Ontology(
        concepts=[Concept(name="贷款", description="已确认", synonyms=["loans"], status="certified")]
    )
    incoming = Ontology(
        concepts=[Concept(name="贷款", description="新草稿", synonyms=["loan"], status="draft")]
    )
    merged = merge_ontology(base, incoming)
    c = next(x for x in merged.concepts if x.name == "贷款")
    assert c.status == "certified"
    assert c.description == "已确认"
    assert any("未覆盖" in r.message for r in merged.review_queue)


def test_progressive_infers_only_needed(conn_catalog):
    conn, catalog = conn_catalog
    # seed ontology as if customers already inferred
    base = Ontology(
        concepts=[Concept(name="客户", description="已有", synonyms=["customers"], status="reviewed")],
        meta={"inferred_tables": ["customers"]},
    )
    # fake mapping so customers counted as inferred
    from pi_data_agent.ontology.models import ColumnMapping

    base.mappings.append(
        ColumnMapping(concept="客户", table="customers", column="客户编号", status="reviewed")
    )

    result = asyncio.run(
        progressive_infer(
            conn,
            catalog,
            base,
            question="逾期率怎么算？各贷款状态余额",
            history_dir=HISTORY,
            llm=None,
            algorithm="rrf",
            limit=5,
        )
    )
    assert "loans" in result.newly_inferred_tables or "loans" in result.candidate_tables
    assert "customers" not in result.newly_inferred_tables
    assert result.retrieved_history
    # second call should not re-infer loans
    result2 = asyncio.run(
        progressive_infer(
            conn,
            catalog,
            result.ontology,
            question="贷款余额",
            history_dir=HISTORY,
            llm=None,
            algorithm="bm25",
        )
    )
    assert "loans" not in result2.newly_inferred_tables
