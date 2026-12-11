from __future__ import annotations

from pathlib import Path

from pi_data_agent.history.corpus import load_history_corpus
from pi_data_agent.history.retrievers import HistoryIndex, hit_at_k, mrr
from pi_data_agent.history.tokenize import tokenize


ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "examples" / "history_code"


def test_tokenize_chinese_bigrams():
    toks = tokenize("逾期率口径")
    assert "逾期" in toks or "逾" in toks
    assert "rate" not in toks
    assert "loan" in tokenize("loan balance")


def test_load_history_corpus():
    docs = load_history_corpus(HISTORY)
    assert len(docs) >= 5
    paths = {d.path for d in docs}
    assert any("逾期率" in p for p in paths)
    # table extraction from SQL
    overdue = next(d for d in docs if "逾期率口径" in d.path)
    assert "loans" in overdue.tables


def test_retrievers_find_overdue():
    docs = load_history_corpus(HISTORY)
    index = HistoryIndex(docs)
    for algo in ("literal", "bm25", "tfidf", "rrf"):
        res = index.search("逾期率怎么算", algorithm=algo, limit=3)
        assert res.hits, algo
        assert res.elapsed_ms >= 0
        top_paths = [h.path for h in res.hits]
        assert any("逾期" in p or "不良" in p for p in top_paths), (algo, top_paths)


def test_metrics_helpers():
    assert hit_at_k(["a", "b"], {"b"}, 1) == 0.0
    assert hit_at_k(["a", "b"], {"b"}, 2) == 1.0
    assert mrr(["a", "b"], {"b"}) == 0.5
