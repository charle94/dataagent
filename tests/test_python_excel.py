"""Tests for run_python sandbox, scikit-learn ML workflow, .xlsx export, and password-protected Excel reading."""

from __future__ import annotations

import asyncio
import io
import os
from pathlib import Path

import msoffcrypto
import openpyxl
import pandas as pd
import pytest

from dataagent.config import LimitsConfig, ProjectConfig, SourceConfig
from dataagent.data.duckdb_conn import DuckDBConnector
from dataagent.data.excel_io import (
    ExcelPasswordError,
    is_encrypted_excel,
    list_excel_sheets,
    read_excel_df,
    write_excel_file,
)
from dataagent.tools.core_tools import ToolRuntime, build_core_tools
from dataagent.tools.python_runner import check_python_safety, run_python_sandboxed
from dataagent.tools.sandbox import NamedRoot


def _make_encrypted_xlsx(dest: Path, password: str, df: pd.DataFrame, sheet_name: str = "RiskData") -> Path:
    plain = dest.with_suffix(".plain.xlsx")
    write_excel_file(df, plain, sheet_name=sheet_name)
    with plain.open("rb") as f_in, dest.open("wb") as f_out:
        office = msoffcrypto.OfficeFile(f_in)
        office.encrypt(password, f_out)
    plain.unlink(missing_ok=True)
    return dest


def test_encrypted_excel_read_and_password_errors(tmp_path: Path):
    df_orig = pd.DataFrame({"cust_id": ["C01", "C02", "C03"], "score": [680, 520, 740], "bad_flag": [0, 1, 0]})
    enc_path = _make_encrypted_xlsx(tmp_path / "risk_cases.xlsx", "Risk#2026", df_orig, sheet_name="Cases")

    assert is_encrypted_excel(enc_path) is True

    with pytest.raises(ExcelPasswordError, match="已加密"):
        read_excel_df(enc_path)

    with pytest.raises(ExcelPasswordError, match="密码错误"):
        read_excel_df(enc_path, password="wrong-password")

    sheets = list_excel_sheets(enc_path, password="Risk#2026")
    assert sheets == ["Cases"]

    df_read = read_excel_df(enc_path, password="Risk#2026", sheet_name="Cases")
    assert list(df_read.columns) == ["cust_id", "score", "bad_flag"]
    assert df_read["bad_flag"].sum() == 1


def test_python_ast_guardrails_and_env_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for bad_code in [
        "import subprocess\nsubprocess.run(['ls'])",
        "import socket\nsocket.socket()",
        "import os\nos.system('echo hi')",
        "from urllib.request import urlopen",
        "eval('1+1')",
    ]:
        ok, err = check_python_safety(bad_code)
        assert not ok and err

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-super-secret-value-123456")
    res = run_python_sandboxed(
        "import os\nprint('KEY_PRESENT:', 'DEEPSEEK_API_KEY' in os.environ)",
        outputs_dir=tmp_path / "outputs",
        read_roots=[NamedRoot("outputs", tmp_path / "outputs")],
    )
    assert res.ok, res.error
    assert "KEY_PRESENT: False" in res.stdout


def test_run_sql_export_excel_and_run_python_sklearn_pipeline(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    # Create synthetic credit risk table CSV
    rows = []
    for i in range(60):
        dti = 0.2 + (i % 10) * 0.07
        overdue = 1 if i % 4 == 0 else 0
        bad = 1 if (dti > 0.55 or overdue == 1) and (i % 5 != 0) else 0
        rows.append({"loan_id": f"L{i:03d}", "dti": round(dti, 3), "overdue_cnt": overdue, "bad_flag": bad})
    pd.DataFrame(rows).to_csv(data_dir / "loans.csv", index=False)

    # Also create a password-protected Excel file in data/
    enc_df = pd.DataFrame({"loan_id": ["L000", "L001"], "manual_tag": ["HIGH", "LOW"]})
    _make_encrypted_xlsx(data_dir / "manual_tags.xlsx", "SecPass88", enc_df, sheet_name="Tags")

    cfg = ProjectConfig(
        project_dir=str(tmp_path),
        sources=[SourceConfig(type="files", paths=[str(data_dir)])],
        limits=LimitsConfig(enable_python=True),
    )
    (tmp_path / "outputs").mkdir()
    (tmp_path / "ontology" / "drafts").mkdir(parents=True)

    conn = DuckDBConnector([data_dir])
    try:
        rt = ToolRuntime(cfg=cfg, conn=conn)
        tools = {t.name: t for t in build_core_tools(rt)}
        assert "run_python" in tools

        # 1) SQL query + direct .xlsx export
        sql_res = asyncio.run(
            tools["run_sql"].execute(
                {"sql": "SELECT loan_id, dti, overdue_cnt, bad_flag FROM loans", "export_file": "loans_export.xlsx"}
            )
        )
        assert not sql_res.is_error, sql_res.content
        did = sql_res.meta["dataset_id"]
        assert (tmp_path / "outputs" / "loans_export.xlsx").is_file()
        wb = openpyxl.load_workbook(tmp_path / "outputs" / "loans_export.xlsx")
        assert wb.active.max_row == 61
        wb.close()

        # 2) run_python: load_dataset + read password-protected Excel + sklearn DecisionTree + save multi-sheet .xlsx
        py_code = f"""
import pandas as pd
from sklearn.tree import DecisionTreeClassifier, export_text
from sklearn.metrics import roc_auc_score

df = load_dataset({did!r})
tags = read_excel("data/manual_tags.xlsx", password="SecPass88", sheet_name="Tags")
merged = df.merge(tags, on="loan_id", how="left")

X = merged[["dti", "overdue_cnt"]]
y = merged["bad_flag"]
clf = DecisionTreeClassifier(max_depth=2, random_state=42)
clf.fit(X, y)
probs = clf.predict_proba(X)[:, 1]
auc = roc_auc_score(y, probs)
print(f"AUC={{auc:.4f}} | tagged={{merged['manual_tag'].notna().sum()}}")
print(export_text(clf, feature_names=["dti", "overdue_cnt"]))

summary = pd.DataFrame([
    {{"metric": "AUC", "value": round(float(auc), 4)}},
    {{"metric": "N", "value": int(len(merged))}},
])
path = save_excel({{"模型评估": summary, "样本打分": merged.assign(pred_prob=probs)}}, "risk_model_report.xlsx")
print("SAVED:", path)
"""
        py_res = asyncio.run(tools["run_python"].execute({"code": py_code}))
        assert not py_res.is_error, py_res.content
        assert "AUC=" in py_res.content
        assert "tagged=2" in py_res.content
        assert "outputs/risk_model_report.xlsx" in py_res.meta["created_files"]

        out_wb = openpyxl.load_workbook(tmp_path / "outputs" / "risk_model_report.xlsx")
        assert out_wb.sheetnames == ["模型评估", "样本打分"]
        out_wb.close()
    finally:
        conn.close()


def test_plt_savefig_normalizes_redundant_outputs_prefix(tmp_path: Path):
    out_dir = tmp_path / "outputs"
    code = '''
import matplotlib.pyplot as plt
plt.figure(figsize=(3, 2))
plt.plot([1, 2, 3], [2, 4, 3])
plt.savefig("outputs/专家评分矩阵.png")
'''
    res = run_python_sandboxed(code, outputs_dir=out_dir, read_roots=[NamedRoot("outputs", out_dir)])
    assert res.ok, res.error
    assert (out_dir / "专家评分矩阵.png").is_file()
    assert not (out_dir / "outputs" / "专家评分矩阵.png").exists()
    assert "outputs/专家评分矩阵.png" in res.created_files


def test_python_runner_unified_outputs_coordinate_system(tmp_path: Path) -> None:
    from dataagent.tools.python_runner import run_python_sandboxed

    outputs_dir = tmp_path / "outputs"
    outputs_dir.mkdir(parents=True)
    (outputs_dir / "exported.csv").write_text("k,v\na,10\nb,20\n", encoding="utf-8")

    code = """
import pandas as pd
from pathlib import Path

# 1. Reading with outputs/ prefix works natively
df = pd.read_csv("outputs/exported.csv")
print("SUM=", int(df["v"].sum()))

# 2. Writing with outputs/ prefix works natively
Path("outputs/summary.txt").write_text("ok", encoding="utf-8")

# 3. Bare filename also gets collected cleanly into outputs/
df.to_csv("bare_out.csv", index=False)
"""
    res = run_python_sandboxed(code, outputs_dir=outputs_dir, read_roots=[])
    assert res.ok, res.error
    assert "SUM= 30" in res.stdout
    assert (outputs_dir / "summary.txt").is_file()
    assert (outputs_dir / "bare_out.csv").is_file()
    assert "outputs/summary.txt" in res.created_files
    assert "outputs/bare_out.csv" in res.created_files
