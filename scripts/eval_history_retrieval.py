#!/usr/bin/env python3
"""Offline eval of history retrieval algorithms (no LLM).

Writes metrics + timing to eval-artifacts/history-retrieval-compare.json

Eval sets (all documents are 【模拟样例】):
- original: the 6 queries used before this revision (7 docs incl. README).
- expanded: original 6 + new queries, including
    * body_only: the answer is only in the code body, filename is generic
    * misleading_filename: a filename mentions the term but the body is unrelated
    * paraphrase: wording differs from the code
    * chunked: answer is one statement inside a multi-statement file
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from pi_data_agent.history.corpus import load_history_corpus
from pi_data_agent.history.retrievers import HistoryIndex, hit_at_k, mrr

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "examples" / "history_code"
OUT = ROOT / "eval-artifacts" / "history-retrieval-compare.json"

ORIGINAL_CASES = [
    {"id": "q_overdue_rate", "query": "逾期率怎么算？", "relevant_paths": ["逾期率口径.sql", "不良率备注.txt"], "kind": "original"},
    {"id": "q_loan_balance", "query": "各贷款状态的贷款余额和笔数", "relevant_paths": ["贷款余额与状态.sql"], "kind": "original"},
    {"id": "q_customer_level", "query": "客户等级分布和平均风险评分", "relevant_paths": ["客户等级分布.sql"], "kind": "original"},
    {"id": "q_payment_overdue", "query": "还款是否逾期的金额合计", "relevant_paths": ["还款逾期标记.sql"], "kind": "original"},
    {"id": "q_high_risk", "query": "高风险客户有哪些贷款", "relevant_paths": ["高风险客户贷款.py"], "kind": "original"},
    {"id": "q_npl", "query": "不良率口径是什么", "relevant_paths": ["不良率备注.txt", "逾期率口径.sql"], "kind": "original"},
]

NEW_CASES = [
    {"id": "q_first_overdue", "query": "首逾率怎么算", "relevant_paths": ["adhoc_20240311.sql"], "kind": "body_only"},
    {"id": "q_avg_ticket", "query": "件均贷款金额的口径", "relevant_paths": ["report_export_final_v3.sql"], "kind": "body_only"},
    {"id": "q_collection", "query": "回款率如何定义", "relevant_paths": ["script_2024Q2.py"], "kind": "body_only"},
    {"id": "q_multi_overdue", "query": "多次逾期客户怎么界定", "relevant_paths": ["tmp_query_07.sql"], "kind": "body_only"},
    {"id": "q_migration", "query": "逾期迁徙率的定义", "relevant_paths": ["月度经营分析合集.sql"], "kind": "chunked"},
    {"id": "q_risk_tier", "query": "风险评分怎么划分低中高风险", "relevant_paths": ["客户风险分层备注.md"], "kind": "body_only"},
    {"id": "q_overdue_def", "query": "逾期的贷款怎么认定", "relevant_paths": ["逾期率口径.sql", "不良率备注.txt"], "kind": "misleading_filename"},
    {"id": "q_overdue_ratio", "query": "逾期贷款占总贷款的比例", "relevant_paths": ["逾期率口径.sql", "不良率备注.txt"], "kind": "paraphrase"},
    {"id": "q_city_customers", "query": "各城市客户数量", "relevant_paths": ["高风险客户贷款_备份.sql"], "kind": "misleading_filename"},
    {"id": "q_high_risk_score", "query": "风险评分低于650的客户贷款清单", "relevant_paths": ["高风险客户贷款.py"], "kind": "misleading_filename"},
    {"id": "q_balance_synonym", "query": "在贷金额按状态统计", "relevant_paths": ["贷款余额与状态.sql"], "kind": "paraphrase"},
    {"id": "q_daily_lending", "query": "每日各产品放款笔数和金额", "relevant_paths": ["逾期率日报_旧版.sql"], "kind": "misleading_filename"},
    {"id": "q_first_pay_overdue", "query": "第一期还款就逾期的比例", "relevant_paths": ["adhoc_20240311.sql"], "kind": "paraphrase"},
    {"id": "q_repay_vs_loan", "query": "实际还款占贷款金额的比例", "relevant_paths": ["script_2024Q2.py"], "kind": "paraphrase"},
]

EXPANDED_CASES = ORIGINAL_CASES + NEW_CASES
ALGORITHMS = ["literal", "bm25", "tfidf", "rrf"]


def path_match(hit_path: str, gold_subs: list[str]) -> bool:
    return any(hit_path == g or hit_path.endswith("/" + g) for g in gold_subs)


def eval_set(index: HistoryIndex, docs, cases) -> dict:
    out = {}
    for algo in ALGORITHMS:
        scores = {"hit@1": [], "hit@3": [], "mrr": [], "elapsed_ms": []}
        rows = []
        for case in cases:
            index.search(case["query"], algorithm=algo, limit=5)
            t0 = time.perf_counter()
            res = index.search(case["query"], algorithm=algo, limit=10)
            elapsed = (time.perf_counter() - t0) * 1000
            # collapse chunks of the same file: ranking is judged per file
            ranked_paths: list[str] = []
            for h in res.hits:
                if h.path not in ranked_paths:
                    ranked_paths.append(h.path)
            relevant = {p for p in ranked_paths if path_match(p, case["relevant_paths"])}
            relevant |= {g for g in case["relevant_paths"]}
            h1 = hit_at_k(ranked_paths, relevant, 1)
            h3 = hit_at_k(ranked_paths, relevant, 3)
            mr = mrr(ranked_paths, relevant)
            scores["hit@1"].append(h1)
            scores["hit@3"].append(h3)
            scores["mrr"].append(mr)
            scores["elapsed_ms"].append(elapsed)
            rows.append({
                "id": case["id"], "kind": case["kind"], "query": case["query"],
                "relevant_paths": case["relevant_paths"], "top_paths": ranked_paths[:5],
                "hit@1": h1, "hit@3": h3, "mrr": round(mr, 4), "elapsed_ms": round(elapsed, 3),
            })
        n = len(cases)
        by_kind = {}
        for kind in sorted({c["kind"] for c in cases}):
            kr = [r for r in rows if r["kind"] == kind]
            by_kind[kind] = {
                "n": len(kr),
                "hit@1": sum(r["hit@1"] for r in kr) / len(kr),
                "hit@3": sum(r["hit@3"] for r in kr) / len(kr),
                "mrr": sum(r["mrr"] for r in kr) / len(kr),
            }
        out[algo] = {
            "hit@1": sum(scores["hit@1"]) / n,
            "hit@3": sum(scores["hit@3"]) / n,
            "mrr": sum(scores["mrr"]) / n,
            "avg_elapsed_ms": sum(scores["elapsed_ms"]) / n,
            "by_kind": by_kind,
            "cases": rows,
        }
    return out


def choose_default(summary_algos: dict) -> tuple[str, str]:
    preference = {"rrf": 0, "bm25": 1, "tfidf": 2, "literal": 3}
    ranked = sorted(
        ALGORITHMS,
        key=lambda a: (
            -summary_algos[a]["mrr"],
            -summary_algos[a]["hit@3"],
            preference.get(a, 9),
            summary_algos[a]["avg_elapsed_ms"],
        ),
    )
    best = ranked[0]
    reason = (
        "在扩展模拟样例评测集上按 MRR、hit@3 优先；准确率接近时优先 RRF（融合 literal/BM25/TF-IDF，更稳），"
        "再 BM25，再 TF-IDF，最后字面匹配；并列时再比平均耗时。"
        "检索阶段不使用大模型，全部本地离线。"
        "选中 %s：MRR=%.3f hit@3=%.3f avg_ms=%.3f"
        % (best, summary_algos[best]["mrr"], summary_algos[best]["hit@3"], summary_algos[best]["avg_elapsed_ms"])
    )
    return best, reason


def main() -> None:
    import os
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(os.environ.get("PDA_RETRIEVAL_EVAL_OUT") or OUT)
    docs = load_history_corpus(HISTORY)
    assert docs, "no history docs"
    index = HistoryIndex(docs)
    original_docs_paths = {"README.md", "不良率备注.txt", "客户等级分布.sql", "贷款余额与状态.sql", "还款逾期标记.sql", "逾期率口径.sql", "高风险客户贷款.py"}
    original_docs = [d for d in docs if d.path in original_docs_paths]
    summary = {
        "doc_count": len(docs),
        "chunk_count": len(docs),
        "file_count": len({d.path for d in docs}),
        "original_set_original_corpus": eval_set(HistoryIndex(original_docs), original_docs, ORIGINAL_CASES),
        "original_set_expanded_corpus": eval_set(index, docs, ORIGINAL_CASES),
        "expanded_set": eval_set(index, docs, EXPANDED_CASES),
        "cases": [{"id": c["id"], "kind": c["kind"], "query": c["query"], "relevant_paths": c["relevant_paths"]} for c in EXPANDED_CASES],
        "note": "历史代码与评测用例均为模拟样例，对应 sample_data 中文信贷数据。排名按文件去重（同一文件多个片段只计一次）。",
    }
    best, reason = choose_default(summary["expanded_set"])
    summary["default"] = best
    summary["reason"] = reason
    summary["algorithms"] = summary["expanded_set"]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for setname in ("original_set_original_corpus", "original_set_expanded_corpus", "expanded_set"):
        print("==", setname)
        for a in ALGORITHMS:
            s = summary[setname][a]
            print("  %-8s hit@1=%.3f hit@3=%.3f mrr=%.3f ms=%.3f" % (a, s["hit@1"], s["hit@3"], s["mrr"], s["avg_elapsed_ms"]))
    print("files=", summary["file_count"], "chunks=", summary["chunk_count"], "default=", best)
    print("wrote", out_path)


if __name__ == "__main__":
    main()
