"""Ontology inference: deterministic rules + optional LLM drafting."""

from __future__ import annotations

import json
import re
from typing import Awaitable, Callable

from ..catalog.profile import Catalog, ColumnProfile
from ..connectors.base import DataConnector
from .models import ColumnMapping, Concept, Metric, Ontology, Relationship, ReviewItem

LLMFn = Callable[[str, str], Awaitable[str]]


def _humanize(name: str) -> str:
    s = name.replace('-', '_')
    s = re.sub(r'([a-z])([A-Z])', r'\1_\2', s)
    parts = [p for p in s.split('_') if p]
    if not parts:
        return name
    if all(ord(ch) < 128 for ch in name):
        return ''.join(p[:1].upper() + p[1:] for p in parts)
    return name


def _synonyms_for(name: str) -> list[str]:
    syn = {_humanize(name), name}
    mapping = {
        'loan': ['贷款', '借款'],
        'order': ['订单'],
        'customer': ['客户', '用户'],
        'user': ['用户', '客户'],
        'amount': ['金额', '额度'],
        'balance': ['余额'],
        'status': ['状态'],
        'risk': ['风险'],
        'score': ['评分', '分数'],
        'product': ['产品'],
        'payment': ['还款', '支付'],
    }
    low = name.lower()
    for k, vals in mapping.items():
        if k in low:
            syn.update(vals)
    return sorted(syn)


def rule_based_ontology(catalog: Catalog) -> Ontology:
    concepts: list[Concept] = []
    mappings: list[ColumnMapping] = []
    relationships: list[Relationship] = []
    metrics: list[Metric] = []
    review: list[ReviewItem] = []
    for table in catalog.tables:
        cname = _humanize(table.name)
        concepts.append(Concept(
            name=cname,
            description='业务实体，对应数据表 %s（约 %s 行）' % (table.name, table.row_count),
            synonyms=_synonyms_for(table.name),
            status='draft',
            source='rule',
        ))
        for col in table.columns:
            mappings.append(ColumnMapping(
                concept=cname,
                table=table.name,
                column=col.name,
                description='%s.%s（%s）' % (cname, col.name, col.data_type),
                datatype=col.data_type,
                status='draft',
            ))
            low = col.name.lower()
            if any(k in low for k in ('amount', 'amt', 'balance', '额度', '金额', '余额')):
                metrics.append(Metric(
                    name='%s_%s_sum' % (cname, col.name),
                    concept=cname,
                    description='%s 的 %s 合计' % (cname, col.name),
                    sql='SELECT SUM("%s") AS value FROM "%s"' % (col.name, table.name),
                    status='draft',
                ))
    name_index: dict[str, list[tuple[str, ColumnProfile]]] = {}
    for table in catalog.tables:
        for col in table.columns:
            name_index.setdefault(col.name.lower(), []).append((table.name, col))
    for col_name, entries in name_index.items():
        if len(entries) < 2:
            continue
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                left_t, left_c = entries[i]
                right_t, right_c = entries[j]
                if left_t == right_t:
                    continue
                relationships.append(Relationship(
                    name='%s__%s__%s' % (left_t, right_t, col_name),
                    left_table=left_t,
                    left_column=left_c.name,
                    right_table=right_t,
                    right_column=right_c.name,
                    cardinality='unknown',
                    evidence={'by': 'same_column_name'},
                    status='draft',
                    source='inferred',
                ))
                review.append(ReviewItem(
                    kind='relationship',
                    target='%s.%s->%s.%s' % (left_t, left_c.name, right_t, right_c.name),
                    message='同名列推断的 join，需数据验证与人工确认',
                ))
    return Ontology(
        name='auto_draft',
        description='规则推断草稿本体（可经 LLM 增强与人工确认）',
        concepts=concepts,
        mappings=mappings,
        relationships=relationships,
        metrics=metrics,
        review_queue=review,
        meta={'engine': 'rule'},
    )


def validate_joins(conn: DataConnector, ontology: Ontology, catalog: Catalog) -> Ontology:
    kept: list[Relationship] = []
    for rel in ontology.relationships:
        sql = (
            'SELECT COUNT(*) AS c FROM "%s" l INNER JOIN "%s" r ON l."%s" = r."%s"'
            % (rel.left_table, rel.right_table, rel.left_column, rel.right_column)
        )
        res = conn.execute(sql, max_rows=1)
        matched = 0
        if not res.error and res.rows:
            matched = int(res.rows[0][0] or 0)
        left_rc = catalog.table(rel.left_table)
        right_rc = catalog.table(rel.right_table)
        evidence = dict(rel.evidence)
        evidence['join_row_count'] = matched
        evidence['validated'] = matched > 0 and res.error is None
        if res.error:
            evidence['error'] = res.error
        card = 'unknown'
        if matched > 0 and left_rc and right_rc:
            lc = next((c for c in left_rc.columns if c.name == rel.left_column), None)
            rc = next((c for c in right_rc.columns if c.name == rel.right_column), None)
            if lc and rc and lc.is_unique_candidate and not rc.is_unique_candidate:
                card = '1:N'
            elif rc and lc and rc.is_unique_candidate and not lc.is_unique_candidate:
                card = 'N:1'
            elif lc and rc and lc.is_unique_candidate and rc.is_unique_candidate:
                card = '1:1'
        rel2 = rel.model_copy(update={'evidence': evidence, 'cardinality': card})
        kept.append(rel2)
        if not evidence.get('validated'):
            ontology.review_queue.append(ReviewItem(
                kind='relationship',
                target=rel.name,
                message='join 验证未通过或 0 行匹配: %s' % evidence,
            ))
    ontology.relationships = kept
    return ontology


async def llm_enrich(ontology: Ontology, catalog: Catalog, llm: LLMFn) -> Ontology:
    summary = {
        'tables': [
            {
                'name': t.name,
                'rows': t.row_count,
                'columns': [
                    {'name': c.name, 'type': c.data_type, 'samples': c.samples[:5]} for c in t.columns
                ],
            }
            for t in catalog.tables
        ]
    }
    system = (
        '你是数据本体助手。根据表结构为每张表生成业务概念 JSON，字段：'
        + '{"concepts":[{"table":"表名","name":"中文业务名","description":"一句业务含义",'
        + '"synonyms":["同义词"],"column_meanings":[{"column":"列名","meaning":"业务含义"}]}]}。'
        + '必须覆盖输入中的每一张表；只输出 JSON。'
    )
    user = '表目录如下：\n' + json.dumps(summary, ensure_ascii=False, default=str)
    try:
        text = await llm(system, user)
        text = text.strip()
        if text.startswith('```'):
            text = re.sub(r'^```(?:json)?\n?', '', text)
            text = re.sub(r'\n?```$', '', text)
        data = json.loads(text)
        by_name = {c.name: c for c in ontology.concepts}
        for item in data.get('concepts') or []:
            name = item.get('name')
            table = (item.get('table') or '').strip()
            if not name and not table:
                continue
            target = None
            if name and name in by_name:
                target = by_name[name]
            if target is None and table:
                want = _humanize(table)
                target = by_name.get(want)
                if target is None:
                    for c in ontology.concepts:
                        if table.lower() in [s.lower() for s in c.synonyms] or c.name.lower() == table.lower():
                            target = c
                            break
            desc = item.get('description') or (target.description if target else '')
            syn = list({*((target.synonyms if target else [])), *(item.get('synonyms') or [])})
            if name:
                syn.append(name)
            if table:
                syn.append(table)
            syn = sorted({s for s in syn if s})
            if target is not None:
                updated = target.model_copy(update={
                    'name': name or target.name,
                    'description': desc,
                    'synonyms': syn,
                    'source': 'auto',
                })
                ontology.concepts = [updated if (c.name == target.name) else c for c in ontology.concepts]
                by_name.pop(target.name, None)
                by_name[updated.name] = updated
            else:
                ontology.concepts.append(Concept(name=name or table, description=desc, synonyms=syn, source='auto'))
            for cm in item.get('column_meanings') or []:
                col = cm.get('column')
                meaning = cm.get('meaning') or ''
                if not col or not meaning:
                    continue
                for m in ontology.mappings:
                    if table and m.table != table:
                        continue
                    if m.column == col:
                        m.description = meaning
        ontology.meta['llm_enriched'] = True
    except Exception as e:  # noqa: BLE001
        ontology.meta['llm_enrich_error'] = str(e)
    return ontology


async def infer_ontology(
    conn: DataConnector,
    catalog: Catalog,
    llm: LLMFn | None = None,
) -> Ontology:
    ontology = rule_based_ontology(catalog)
    ontology = validate_joins(conn, ontology, catalog)
    if llm is not None:
        ontology = await llm_enrich(ontology, catalog, llm)
    ontology.meta['table_count'] = len(catalog.tables)
    return ontology


def find_join_path(ontology: Ontology, left_table: str, right_table: str) -> list[Relationship]:
    if left_table.lower() == right_table.lower():
        return []
    graph: dict[str, list[Relationship]] = {}
    for rel in ontology.relationships:
        if rel.evidence.get('validated') is False:
            continue
        graph.setdefault(rel.left_table.lower(), []).append(rel)
        rev = rel.model_copy(update={
            'left_table': rel.right_table,
            'left_column': rel.right_column,
            'right_table': rel.left_table,
            'right_column': rel.left_column,
            'name': rel.name + '__rev',
        })
        graph.setdefault(rel.right_table.lower(), []).append(rev)
    start = left_table.lower()
    goal = right_table.lower()
    queue: list[tuple[str, list[Relationship]]] = [(start, [])]
    seen = {start}
    while queue:
        node, path = queue.pop(0)
        for rel in graph.get(node, []):
            nxt = rel.right_table.lower()
            if nxt in seen:
                continue
            new_path = path + [rel]
            if nxt == goal:
                return new_path
            seen.add(nxt)
            queue.append((nxt, new_path))
    return []
