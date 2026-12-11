"""Tests for the read-only rg tool over the history code directory."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pi_data_agent.catalog.profile import Catalog
from pi_data_agent.config import ProjectConfig
from pi_data_agent.history import rg_search
from pi_data_agent.history.rg_search import HARD_MAX_MATCHES, MAX_OUTPUT_CHARS, search_history_code
from pi_data_agent.ontology.models import Ontology
from pi_data_agent.tools.registry import ToolContext, build_tools

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_HISTORY = ROOT / "examples" / "history_code"


@pytest.fixture
def hist(tmp_path: Path) -> Path:
    h = tmp_path / "history"
    h.mkdir()
    (h / "a.sql").write_text(
        "\n".join("-- line %d" % i for i in range(1, 11)) + "\n-- 口径说明：逾期率 = 逾期笔数 / 总笔数\nSELECT 1;\n",
        encoding="utf-8",
    )
    (h / "sub").mkdir()
    (h / "sub" / "b.py").write_text("# 回款率 = 实际还款 / 贷款金额\nX = 1\n", encoding="utf-8")
    (h / "notes.md").write_text("不良率备注\n", encoding="utf-8")
    # non-code files inside the history dir must not be readable
    (h / "secret.env").write_text("TOKEN=逾期率-secret\n", encoding="utf-8")
    (h / ".hidden.sql").write_text("SELECT '逾期率'\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.sql").write_text("-- 外部文件 逾期率\n", encoding="utf-8")
    (outside / "plain.txt").write_text("外部文本\n", encoding="utf-8")
    return h


def test_literal_search_reports_path_line_and_context(hist: Path):
    res = search_history_code(hist, {"pattern": "口径说明", "context_lines": 2})
    assert res.ok
    assert res.match_count == 1
    assert "== a.sql" in res.text
    assert "    11: -- 口径说明：逾期率" in res.text
    # 2 lines of context before and after
    assert "     9- -- line 9" in res.text
    assert "    10- -- line 10" in res.text
    assert "    12- SELECT 1;" in res.text
    assert "     8- " not in res.text
    assert res.matches == [{"path": "a.sql", "line": 11}]


def test_regex_and_glob(hist: Path):
    res = search_history_code(hist, {"pattern": "回款.{0,2}率", "regex": True})
    assert res.ok and res.match_count == 1 and "sub/b.py" in res.text
    # literal mode treats regex chars literally
    res2 = search_history_code(hist, {"pattern": "回款.{0,2}率"})
    assert res2.ok and res2.match_count == 0
    res3 = search_history_code(hist, {"pattern": "line", "glob": "*.py"})
    assert res3.match_count == 0 and res3.files_searched == 1
    res4 = search_history_code(hist, {"pattern": "X = 1", "glob": "**/*.py"})
    assert res4.match_count == 1
    bad = search_history_code(hist, {"pattern": "(", "regex": True})
    assert not bad.ok and "正则" in (bad.error or "")


def test_context_zero_and_clamped(hist: Path):
    res = search_history_code(hist, {"pattern": "口径说明", "context_lines": 0})
    assert "    11: " in res.text
    assert "-- line 10" not in res.text
    res = search_history_code(hist, {"pattern": "口径说明", "context_lines": 999})
    assert "     1- -- line 1" in res.text


def test_match_limit(hist: Path):
    res = search_history_code(hist, {"pattern": "line", "max_matches": 3})
    assert res.match_count == 10
    assert len(res.matches) == 3
    assert "只显示前 3 处匹配" in res.text
    res = search_history_code(hist, {"pattern": "line", "max_matches": 10_000})
    assert len(res.matches) <= HARD_MAX_MATCHES


def test_output_size_limit(tmp_path: Path):
    h = tmp_path / "big"
    h.mkdir()
    body = "\n".join("NEEDLE %04d %s" % (i, "x" * 250) for i in range(400))
    (h / "big.sql").write_text(body, encoding="utf-8")
    res = search_history_code(h, {"pattern": "NEEDLE", "max_matches": 50, "context_lines": 5})
    assert res.ok and res.truncated
    assert len(res.text) <= MAX_OUTPUT_CHARS + 800


@pytest.mark.parametrize(
    "bad_path",
    ["../outside", "../../etc", "/etc/passwd", "../outside/leak.sql", "sub/../../outside", "..\\outside"],
)
def test_rejects_paths_outside_history_dir(hist: Path, bad_path: str):
    res = search_history_code(hist, {"pattern": "逾期率", "path": bad_path})
    assert not res.ok
    assert "外部文件" not in res.text


def test_absolute_path_inside_is_allowed_outside_is_rejected(hist: Path):
    ok = search_history_code(hist, {"pattern": "口径说明", "path": str(hist / "a.sql")})
    assert ok.ok and ok.match_count == 1
    bad = search_history_code(hist, {"pattern": "外部", "path": str(hist.parent / "outside")})
    assert not bad.ok


def test_symlinks_escaping_root_are_skipped(hist: Path):
    outside = hist.parent / "outside"
    os.symlink(outside / "leak.sql", hist / "link_file.sql")
    os.symlink(outside, hist / "link_dir")
    res = search_history_code(hist, {"pattern": "外部文件"})
    assert res.ok and res.match_count == 0
    assert "link_file" not in res.text
    # explicit path through the escaping symlink is rejected
    r2 = search_history_code(hist, {"pattern": "外部文件", "path": "link_file.sql"})
    assert not r2.ok
    r3 = search_history_code(hist, {"pattern": "外部文件", "path": "link_dir"})
    assert not r3.ok
    r4 = search_history_code(hist, {"pattern": "外部文件", "path": "link_dir/leak.sql"})
    assert not r4.ok


def test_symlink_inside_root_is_allowed(hist: Path):
    os.symlink(hist / "a.sql", hist / "alias.sql")
    res = search_history_code(hist, {"pattern": "口径说明"})
    assert res.match_count == 2


def test_non_code_and_hidden_files_not_searchable(hist: Path):
    res = search_history_code(hist, {"pattern": "secret"})
    assert res.ok and res.match_count == 0
    r2 = search_history_code(hist, {"pattern": "逾期率", "path": "secret.env"})
    assert not r2.ok
    r3 = search_history_code(hist, {"pattern": "逾期率"})
    assert ".hidden" not in r3.text


def test_glob_cannot_escape(hist: Path):
    for g in ["../*.sql", "/etc/*", "../outside/*"]:
        res = search_history_code(hist, {"pattern": "外部", "glob": g})
        assert not res.ok


def test_no_history_dir():
    res = search_history_code(None, {"pattern": "x"})
    assert not res.ok


def test_python_fallback_when_rg_missing(hist: Path, monkeypatch):
    monkeypatch.setattr(rg_search, "rg_binary", lambda: None)
    monkeypatch.setenv("PI_DATA_AGENT_RG_ENGINE", "auto")
    res = search_history_code(hist, {"pattern": "口径说明"})
    assert res.ok and res.engine == "python" and res.match_count == 1
    res2 = search_history_code(hist, {"pattern": "口径说明"}, engine="rg")
    assert res2.engine == "python"


def test_default_engine_is_python(hist: Path, monkeypatch):
    monkeypatch.delenv("PI_DATA_AGENT_RG_ENGINE", raising=False)
    res = search_history_code(SAMPLE_HISTORY, {"pattern": "口径"})
    assert res.engine == "python"


def test_rg_binary_engine_matches_python(monkeypatch):
    if not rg_search.rg_binary():
        pytest.skip("rg binary not installed")
    for params in [
        {"pattern": "逾期率"},
        {"pattern": "逾期.{0,4}率", "regex": True},
        {"pattern": "select", "ignore_case": True, "glob": "*.sql"},
        {"pattern": "回款率", "context_lines": 1},
    ]:
        a = search_history_code(SAMPLE_HISTORY, params, engine="python")
        b = search_history_code(SAMPLE_HISTORY, params, engine="rg")
        assert b.engine == "rg"
        assert a.text == b.text, params


def _ctx(history_dir):
    cfg = ProjectConfig(history_code_dir=str(history_dir) if history_dir else None)
    return ToolContext(cfg=cfg, conn=None, ontology=Ontology(), catalog=Catalog(tables=[]))


def test_rg_tool_registered_only_with_history_dir(hist: Path):
    names = [t.name for t in build_tools(_ctx(hist))]
    assert "rg" in names
    assert "rg" not in [t.name for t in build_tools(_ctx(None))]
    assert "rg" not in [t.name for t in build_tools(_ctx(hist / "missing"))]


@pytest.mark.asyncio
async def test_rg_tool_execute_and_call_limit(hist: Path):
    ctx = _ctx(hist)
    rg = [t for t in build_tools(ctx) if t.name == "rg"][0]
    out = await rg.execute("c1", {"pattern": "回款率"})
    text = out.content[0].text
    assert "sub/b.py" in text and "回款率 =" in text
    out = await rg.execute("c2", {"pattern": "x", "path": "../outside"})
    assert "拒绝访问" in out.content[0].text
    for i in range(20):
        out = await rg.execute("c", {"pattern": "x"})
    assert "上限" in out.content[0].text
    assert len(ctx.rg_log) == rg_search_limit()


def rg_search_limit():
    from pi_data_agent.tools.registry import MAX_RG_CALLS_PER_QUESTION

    return MAX_RG_CALLS_PER_QUESTION


def test_session_registers_rg_and_prompt_mentions_it(hist: Path, tmp_path: Path):
    from pi_data_agent.agent_runtime import open_session
    from pi_data_agent.catalog.profile import build_catalog, save_catalog
    from pi_data_agent.connectors.factory import open_connector

    proj = tmp_path / "proj"
    (proj / "ontology").mkdir(parents=True)
    cfg = ProjectConfig(
        project_dir=str(proj),
        sources=[{"type": "files", "paths": [str(ROOT / "examples" / "sample_data")]}],
        history_code_dir=str(hist),
    )
    conn = open_connector(cfg)
    try:
        save_catalog(build_catalog(conn), cfg.catalog_file())
    finally:
        conn.close()
    session = open_session(cfg, use_mock=True)
    try:
        names = [t.name for t in session.agent.state.tools]
        assert "rg" in names
        prompt = session.agent.state.system_prompt
        assert "rg 工具" in prompt
        assert "只作为理解业务口径的参考" in prompt
    finally:
        session.conn.close()
