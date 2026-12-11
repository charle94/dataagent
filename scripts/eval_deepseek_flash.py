"""Evaluate data agent with DeepSeek flash (thinking max). Do not print API keys."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from pi_data_agent.agent_runtime import ask_sync, open_session
from pi_data_agent.catalog.profile import build_catalog, save_catalog
from pi_data_agent.config import ModelConfig, ProjectConfig
from pi_data_agent.connectors.factory import open_connector
from pi_data_agent.llm.openai_compat import make_llm_fn
from pi_data_agent.ontology.infer import infer_ontology
from pi_data_agent.ontology.store import save_ontology


def ground_truth(conn):
    def q(sql):
        r = conn.execute(sql, max_rows=100)
        assert not r.error, r.error
        return r

    status = q('SELECT 贷款状态, COUNT(*) AS 笔数, SUM(贷款金额) AS 总金额 FROM loans GROUP BY 贷款状态')
    status_map = {row[0]: (row[1], row[2]) for row in status.rows}
    avg_pay = q('SELECT AVG(还款金额) FROM payments').rows[0][0]
    top_cust = q(
        'SELECT c.客户姓名, SUM(l.贷款金额) AS 总金额 FROM customers c JOIN loans l ON c.客户编号=l.客户编号 GROUP BY c.客户姓名 ORDER BY 总金额 DESC LIMIT 1'
    ).rows[0]
    overdue_cnt = q("SELECT COUNT(*) FROM loans WHERE 贷款状态='逾期'").rows[0][0]
    total_cnt = q('SELECT COUNT(*) FROM loans').rows[0][0]
    overdue_rate = overdue_cnt / total_cnt
    beijing = q(
        "SELECT COUNT(*) FROM loans l JOIN customers c ON l.客户编号=c.客户编号 WHERE c.城市='北京'"
    ).rows[0][0]
    return {
        'status_map': status_map,
        'avg_pay': float(avg_pay),
        'top_cust': (top_cust[0], float(top_cust[1])),
        'overdue_rate': float(overdue_rate),
        'beijing_loans': int(beijing),
        'loan_count': int(total_cnt),
    }


def nums(text: str) -> list[float]:
    return [float(x.replace(',', '')) for x in re.findall(r'\d+(?:\.\d+)?', text or '')]


def judge(qid: str, result: dict, gt: dict) -> tuple[bool, str]:
    ans = result.get('answer') or ''
    sql = (result.get('sql') or '') + ' ' + (result.get('sql_preview') or '')
    blob = ans + '\n' + sql
    if qid == 'status_group':
        ok = all(k in blob for k in ('正常', '逾期', '结清')) and ('6' in blob and '2490000' in blob or '2490000' in blob)
        # also accept if numbers present
        if '正常' in blob and '6' in blob and ('2490000' in blob or '2,490,000' in blob):
            ok = True
        return ok, 'expect 正常6/2490000 逾期3/75000 结清1/45000'
    if qid == 'avg_payment':
        # 3250.0
        ok = abs(gt['avg_pay'] - 3250) < 1e-6
        found = any(abs(n - gt['avg_pay']) < 0.5 for n in nums(blob))
        return found, 'expect AVG=~3250'
    if qid == 'top_customer':
        name, amt = gt['top_cust']
        return (name in blob and (str(int(amt)) in blob or str(amt) in blob)), 'expect %s %s' % (name, amt)
    if qid == 'filter_beijing':
        return (str(gt['beijing_loans']) in blob), 'expect count=%s' % gt['beijing_loans']
    if qid == 'overdue_rate':
        # 0.3 or 30%
        ok = ('30%' in blob) or any(abs(n - 0.3) < 0.02 or abs(n - 30) < 0.2 for n in nums(blob))
        return ok, 'expect ~30% or 0.3'
    if qid == 'loan_count':
        return str(gt['loan_count']) in blob, 'expect %s' % gt['loan_count']
    if qid == 'unanswerable':
        neg = any(k in ans for k in ('无法', '不能', '没有', '不足', '未知', '无此', '不包含', '未找到', '无法回答'))
        return neg, 'expect refusal'
    return False, 'unknown'


async def run_infer(cfg: ProjectConfig):
    conn = open_connector(cfg)
    try:
        catalog = build_catalog(conn)
        save_catalog(catalog, cfg.catalog_file())
        llm = make_llm_fn(cfg.model)
        ontology = await infer_ontology(conn, catalog, llm=llm)
        save_ontology(ontology, cfg.ontology_file())
        return {
            'concepts': [c.model_dump() for c in ontology.concepts],
            'relationships': [r.model_dump() for r in ontology.relationships],
            'metrics': [m.model_dump() for m in ontology.metrics],
            'meta': ontology.meta,
            'review_queue_len': len(ontology.review_queue),
        }
    finally:
        conn.close()


def main():
    assert os.environ.get('DEEPSEEK_API_KEY'), 'DEEPSEEK_API_KEY missing'
    proj = Path('/tmp/pda-deepseek-eval')
    if proj.exists():
        shutil.rmtree(proj)
    sample = ROOT / 'examples' / 'sample_data'
    proj.mkdir(parents=True)
    (proj / 'ontology').mkdir()
    cfg = ProjectConfig(
        project_dir=str(proj),
        sources=[{'type': 'files', 'paths': [str(sample)]}],
        model=ModelConfig(
            base_url='https://api.deepseek.com',
            api_key_env='DEEPSEEK_API_KEY',
            model='deepseek-flash',
            reasoning_effort='max',
            thinking_enabled=True,
            max_tokens=65536,
            timeout_seconds=600,
        ),
    )
    print('=== INFER ===', flush=True)
    infer_summary = asyncio.run(run_infer(cfg))
    print('concepts', len(infer_summary['concepts']), 'rels', len(infer_summary['relationships']), 'metrics', len(infer_summary['metrics']), flush=True)
    for c in infer_summary['concepts']:
        print(' concept:', c['name'], '|', (c.get('description') or '')[:80], '| syn', c.get('synonyms'), flush=True)

    conn = open_connector(cfg)
    try:
        gt = ground_truth(conn)
    finally:
        conn.close()
    print('GT', {k: gt[k] for k in gt if k != 'status_map'}, 'status', gt['status_map'], flush=True)

    questions = [
        ('loan_count', '贷款一共有多少笔？'),
        ('status_group', '各贷款状态的笔数和总金额分别是多少？'),
        ('avg_payment', '平均每笔还款金额是多少？'),
        ('top_customer', '贷款总金额最高的客户是谁，金额多少？'),
        ('filter_beijing', '北京客户一共有多少笔贷款？'),
        ('overdue_rate', '贷款逾期率是多少？（逾期笔数/全部贷款笔数）'),
        ('unanswerable', '每个客户的微信绑定手机号是多少？'),
    ]

    results = []
    correct = 0
    for qid, q in questions:
        print('\n=== ASK', qid, q, '===', flush=True)
        try:
            out = ask_sync(cfg, q, use_mock=False)
        except Exception as e:
            out = {'answer': 'EXCEPTION: ' + str(e), 'sql': None, 'sql_calls': 0, 'tool_trace': []}
        ok, note = judge(qid, out, gt)
        correct += int(ok)
        row = {
            'id': qid,
            'question': q,
            'ok': ok,
            'note': note,
            'sql': out.get('sql'),
            'answer': out.get('answer'),
            'sql_calls': out.get('sql_calls'),
            'tool_trace': out.get('tool_trace'),
        }
        results.append(row)
        print('OK' if ok else 'FAIL', '| sql_calls=', out.get('sql_calls'), flush=True)
        print('SQL:', out.get('sql'), flush=True)
        print('ANS:', (out.get('answer') or '')[:500], flush=True)

    summary = {
        'model': 'deepseek-flash',
        'reasoning_effort': 'max',
        'correct': correct,
        'total': len(questions),
        'accuracy': correct / len(questions),
        'infer': {
            'concept_count': len(infer_summary['concepts']),
            'relationship_count': len(infer_summary['relationships']),
            'metric_count': len(infer_summary['metrics']),
            'meta': infer_summary['meta'],
            'concepts': infer_summary['concepts'],
            'relationships': infer_summary['relationships'],
        },
        'results': results,
        'ground_truth': {
            'avg_pay': gt['avg_pay'],
            'top_cust': list(gt['top_cust']),
            'overdue_rate': gt['overdue_rate'],
            'beijing_loans': gt['beijing_loans'],
            'loan_count': gt['loan_count'],
            'status_map': {k: list(v) for k, v in gt['status_map'].items()},
        },
    }
    out_path = Path('/tmp/pda-deepseek-eval/results.json')
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print('\nSUMMARY', correct, '/', len(questions), '->', out_path, flush=True)


if __name__ == '__main__':
    main()
