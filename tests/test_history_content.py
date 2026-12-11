from __future__ import annotations

import asyncio
from pathlib import Path

from pi_data_agent.catalog.profile import build_catalog
from pi_data_agent.connectors.duckdb_connector import DuckDBConnector
from pi_data_agent.history.corpus import HistoryDoc, load_history_corpus
from pi_data_agent.history.retrievers import CONTENT_CHAR_CAP, HistoryIndex
from pi_data_agent.ontology.models import Ontology
from pi_data_agent.ontology.progressive import metrics_from_history, progressive_infer


def test_hit_carries_full_content_with_line_breaks():
    text = "-- 【模拟样例】口径说明：测试率 = a / b\n" + "\n".join("SELECT %d FROM t;" % i for i in range(40))
    doc = HistoryDoc(doc_id="x1", path="long_test.sql", title="long_test", text=text, tables=["t"])
    hit = HistoryIndex([doc]).search("测试率", algorithm="bm25", limit=1).hits[0]
    assert "\n" in hit.content
    assert hit.content == text
    assert "\n" not in hit.snippet
    assert len(hit.snippet) <= 240


def test_content_cap_for_huge_chunk():
    text = "-- 口径\n" + ("SELECT 贷款金额 FROM loans\n" * 1000)
    doc = HistoryDoc(doc_id="x2", path="huge.sql", title="huge", text=text, tables=["loans"])
    hit = HistoryIndex([doc]).search("贷款金额", algorithm="bm25", limit=1).hits[0]
    assert hit.content_truncated
    assert len(hit.content) <= CONTENT_CHAR_CAP + 40
    assert "\n" in hit.content


def test_body_outranks_misleading_filename():
    docs = [
        HistoryDoc(doc_id="a", path="回款率日报.sql", title="回款率日报", text="-- 只导出放款日期\nSELECT 放款日期 FROM loans;", tables=["loans"]),
        HistoryDoc(doc_id="b", path="script_x.sql", title="script_x", text="-- 口径说明：回款率 = 实际还款金额 / 贷款金额\nSELECT 1;", tables=["loans"]),
    ]
    for algo in ("bm25", "tfidf", "rrf"):
        top = HistoryIndex(docs).search("回款率", algorithm=algo, limit=2).hits[0]
        assert top.path == "script_x.sql", algo


def test_sql_chunks_keep_comments_with_statement(tmp_path: Path):
    p = tmp_path / "multi.sql"
    p.write_text(
        "-- 文件头\nSELECT 1 FROM a;\n\n-- 第二段口径：件均\nSELECT 2 FROM b;\n\n-- 结尾备注\n",
        encoding="utf-8",
    )
    docs = load_history_corpus(tmp_path)
    assert len(docs) == 2
    assert "第二段口径" in docs[1].text and "FROM b" in docs[1].text
    assert "结尾备注" in docs[1].text


def test_rule_fallback_without_fixed_label_list():
    doc = HistoryDoc(
        doc_id="c",
        path="odd.sql",
        title="odd",
        text="-- 口径说明：首逾率 = 首期逾期笔数 / 笔数\nSELECT 1 AS 首逾率 FROM loans;",
        tables=["loans"],
    )
    hits = HistoryIndex([doc]).search("首逾率", algorithm="bm25", limit=1).hits
    ms = metrics_from_history(hits)
    m = next(x for x in ms if x.name == "hist_首逾率")
    assert m.status == "draft"
    assert "odd.sql" in m.description
    assert "口径说明" in m.sql and "\n" in m.sql


def test_progressive_records_history_reference(tmp_path: Path):
    root = Path(__file__).resolve().parents[1]
    conn = DuckDBConnector(paths=[str(root / "examples" / "sample_data")], read_only=False)
    try:
        catalog = build_catalog(conn)
        res = asyncio.run(
            progressive_infer(conn, catalog, Ontology(), "逾期率怎么算？", root / "examples" / "history_code", llm=None)
        )
    finally:
        conn.close()
    assert res.retrieved_history
    h = res.retrieved_history[0]
    assert "content" in h and "\n" in h["content"]
    ref = res.ontology.meta.get("history_reference") or {}
    assert ref.get("hits") and "\n" in ref["hits"][0]["code"]
    from pi_data_agent.agent_runtime import ontology_prompt_section

    prompt = ontology_prompt_section(res.ontology, catalog)
    assert "本次提问命中的历史查询代码" in prompt
