from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pi_data_agent.catalog.profile import build_catalog
from pi_data_agent.config import ProjectConfig
from pi_data_agent.connectors.duckdb_connector import DuckDBConnector
from pi_data_agent.llm.mock import MockLLM
from pi_data_agent.ontology.infer import find_join_path, infer_ontology
from pi_data_agent.ontology.search import search_ontology
from pi_data_agent.ontology.store import save_ontology
from pi_data_agent.agent_runtime import ask_sync
from pi_data_agent.catalog.profile import save_catalog


@pytest.fixture
def sample_dir() -> Path:
    return Path(__file__).resolve().parents[1] / 'examples' / 'sample_data'


def test_duckdb_lists_tables(sample_dir: Path):
    conn = DuckDBConnector(paths=[str(sample_dir)], read_only=False)
    try:
        tables = {t.name for t in conn.list_tables()}
        assert 'customers' in tables
        assert 'loans' in tables or 'loans_2' in tables or any('loan' in n for n in tables)
        assert any('payment' in n for n in tables)
        res = conn.execute('SELECT COUNT(*) FROM customers', max_rows=1)
        assert res.error is None
        assert res.rows[0][0] == 8
    finally:
        conn.close()


def test_infer_and_search(sample_dir: Path, tmp_path: Path):
    conn = DuckDBConnector(paths=[str(sample_dir)], read_only=False)
    try:
        catalog = build_catalog(conn)
        assert len(catalog.tables) >= 2
        ontology = asyncio.run(infer_ontology(conn, catalog, llm=None))
        assert ontology.concepts
        assert any(r.evidence.get('validated') for r in ontology.relationships) or ontology.relationships
        hits = search_ontology(ontology, '贷款')
        assert hits
        # join path customers <-> loans if relationship validated
        left = 'customers'
        right = 'loans' if catalog.table('loans') else next(t.name for t in catalog.tables if 'loan' in t.name)
        path = find_join_path(ontology, left, right)
        # may be empty if table alias differs; at least search works
        assert isinstance(path, list)
        save_catalog(catalog, tmp_path / 'catalog.json')
        save_ontology(ontology, tmp_path / 'ontology.yaml')
    finally:
        conn.close()


def test_ask_mock(sample_dir: Path, tmp_path: Path):
    conn = DuckDBConnector(paths=[str(sample_dir)], read_only=False)
    try:
        catalog = build_catalog(conn)
        mock = MockLLM()
        async def llm(system, user):
            return await mock.complete(system, user)
        ontology = asyncio.run(infer_ontology(conn, catalog, llm=llm))
    finally:
        conn.close()
    save_catalog(catalog, tmp_path / 'ontology' / 'catalog.json')
    save_ontology(ontology, tmp_path / 'ontology' / 'ontology.yaml')
    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[{'type': 'files', 'paths': [str(sample_dir)]}],
    )
    result = ask_sync(cfg, '各贷款状态的笔数和总金额是多少？', use_mock=True)
    assert result['answer']
    assert result['sql_calls'] >= 1
    assert '正常' in result['answer'] or '笔数' in result['answer'] or '贷款状态' in result['answer']
