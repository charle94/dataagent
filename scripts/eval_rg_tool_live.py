"""Live deepseek-flash check of the rg tool through the web /ask flow. Never prints the API key."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("eval-artifacts/rg-tool-live.json")

QUESTIONS = [
    ("overdue_rate", "逾期率怎么算？"),
    ("overdue_paraphrase", "逾期的贷款占全部贷款的比例是多少？"),
    ("repay_paraphrase", "客户实际还回来的钱占贷款金额的比例是多少？"),
    ("first_overdue_paraphrase", "第一期还款就没按时还的贷款占多少比例？"),
    ("bad_debt_paraphrase", "坏账比例是多少？"),
]


def main() -> None:
    c = httpx.Client(base_url=BASE, timeout=900)
    sid = c.post("/api/session").json()["session_id"]
    c.post(f"/api/session/{sid}/sources/sample").raise_for_status()
    rows = []
    for qid, q in QUESTIONS:
        t0 = time.perf_counter()
        r = c.post(f"/api/session/{sid}/ask", json={"question": q})
        dt = time.perf_counter() - t0
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text[:500]}
        prog = data.get("progressive") or {}
        row = {
            "id": qid,
            "question": q,
            "http_status": r.status_code,
            "elapsed_s": round(dt, 1),
            "answer": data.get("answer"),
            "sql": data.get("sql"),
            "tool_trace": data.get("tool_trace"),
            "retrieved_history": [h.get("path") for h in prog.get("retrieved_history") or []],
            "newly_inferred_tables": prog.get("newly_inferred_tables"),
            "progressive_notes": prog.get("notes"),
        }
        rows.append(row)
        print("=== ", qid, q, "status", r.status_code, "%.1fs" % dt, flush=True)
        print("retrieved:", row["retrieved_history"], flush=True)
        print("trace:", json.dumps(row["tool_trace"], ensure_ascii=False), flush=True)
        print("sql:", row["sql"], flush=True)
        print("answer:", row["answer"], flush=True)
    OUT.write_text(json.dumps({"session": sid, "model": "deepseek-flash", "results": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
