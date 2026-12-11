"""Tests for the 4 minimalist atomic tools and sandbox confinement."""

from pathlib import Path

import pytest

from dataagent.config import LimitsConfig, ProjectConfig, SourceConfig
from dataagent.data.duckdb_conn import DuckDBConnector
from dataagent.tools.core_tools import ToolRuntime, build_core_tools

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "examples" / "sample_data"
HISTORY_DIR = Path(__file__).resolve().parents[1] / "examples" / "history_code"


def _make_tools(tmp_path: Path):
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)
    (tmp_path / "ontology" / "certified").mkdir(parents=True)
    (tmp_path / "outputs").mkdir(parents=True)
    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        history_dir=str(HISTORY_DIR),
        skills_dir=str(Path(__file__).resolve().parents[1] / "skills"),
        sources=[SourceConfig(type="files", paths=[str(SAMPLE_DIR)])],
    )
    conn = DuckDBConnector(paths=[str(SAMPLE_DIR)], read_only=False)
    rt = ToolRuntime(cfg=cfg, conn=conn)
    tools = {t.name: t for t in build_core_tools(rt)}
    return cfg, conn, rt, tools


@pytest.mark.asyncio
async def test_five_atomic_tools_and_python_toggle(tmp_path: Path):
    cfg, conn, _, tools = _make_tools(tmp_path)
    try:
        assert set(tools.keys()) == {"run_sql", "run_python", "rg", "read_file", "write_file"}
        cfg.limits.enable_python = False
        rt_no_py = ToolRuntime(cfg=cfg, conn=conn)
        tools_no_py = {t.name: t for t in build_core_tools(rt_no_py)}
        assert set(tools_no_py.keys()) == {"run_sql", "rg", "read_file", "write_file"}
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_rg_and_read_file_confinement(tmp_path: Path):
    _, conn, _, tools = _make_tools(tmp_path)
    try:
        # Search history code
        r = await tools["rg"].execute({"pattern": "逾期率", "path": "history"})
        assert not r.is_error
        assert r.meta["match_count"] > 0

        # Directory listing via read_file
        d = await tools["read_file"].execute({"path": "."})
        assert not d.is_error
        assert "history/" in d.content

        # Block path traversal and secret files
        esc = await tools["read_file"].execute({"path": "ontology/../../etc/passwd"})
        assert esc.is_error

        secret_file = tmp_path / "outputs" / ".env"
        secret_file.write_text("DEEPSEEK_API_KEY=sk-1234567890abcdef", encoding="utf-8")
        sec = await tools["read_file"].execute({"path": "outputs/.env"})
        assert sec.is_error
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_write_file_protects_certified_ontology(tmp_path: Path):
    _, conn, _, tools = _make_tools(tmp_path)
    try:
        # Allowed: write draft ontology
        w1 = await tools["write_file"].execute(
            {
                "path": "ontology/drafts/loans.yaml",
                "content": "table: loans\nstatus: draft\n",
            }
        )
        assert not w1.is_error

        # Blocked: write to ontology/certified/
        w2 = await tools["write_file"].execute(
            {
                "path": "ontology/certified/loans.yaml",
                "content": "table: loans\nstatus: certified\n",
            }
        )
        assert w2.is_error

        # Blocked: overwrite a YAML file that was promoted to reviewed/certified
        promoted = tmp_path / "ontology" / "drafts" / "locked.yaml"
        promoted.write_text("table: loans\nstatus: certified\n", encoding="utf-8")
        w3 = await tools["write_file"].execute(
            {
                "path": "ontology/drafts/locked.yaml",
                "content": "table: loans\nstatus: draft\n",
            }
        )
        assert w3.is_error
        assert "certified" in w3.content
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_run_sql_with_cte_and_export_csv(tmp_path: Path):
    _, conn, rt, tools = _make_tools(tmp_path)
    try:
        res = await tools["run_sql"].execute(
            {
                "sql": "WITH s AS (SELECT * FROM loans) SELECT COUNT(*) AS cnt FROM s",
                "export_csv": "loan_cnt.csv",
            }
        )
        assert not res.is_error
        assert "10" in res.content
        assert res.meta["dataset_id"].startswith("ds_")
        assert (tmp_path / "outputs" / "loan_cnt.csv").exists()
        assert rt.cache.get(res.meta["dataset_id"]) is not None
    finally:
        conn.close()


async def test_describe_wide_table_not_truncated_at_20_rows(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cols = [f"col_{i}" for i in range(35)]
    (data_dir / "wide.csv").write_text(",".join(cols) + "\n" + ",".join(["1"] * 35) + "\n", encoding="utf-8")
    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=[str(data_dir)])],
        limits=LimitsConfig(preview_rows=5),
    )
    conn = DuckDBConnector(paths=[str(data_dir)])
    try:
        tools = {t.name: t for t in build_core_tools(ToolRuntime(cfg=cfg, conn=conn))}
        res = await tools["run_sql"].execute({"sql": "DESCRIBE wide"})
        assert not res.is_error
        assert "col_34" in res.content
    finally:
        conn.close()
