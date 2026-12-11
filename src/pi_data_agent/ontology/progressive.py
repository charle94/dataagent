"""Progressive ontology inference driven by history-code retrieval.

Flow:
1. Retrieve relevant history code + existing ontology口径 (local algorithms only).
2. Decide which tables the question involves.
3. Infer ontology only for tables not yet inferred; merge without overwriting
   reviewed/certified content.
4. Pass retrieved history snippets to the LLM as口径参考 (not for SQL stitching).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from ..catalog.profile import Catalog
from ..connectors.base import DataConnector
from ..history.corpus import HistoryDoc, load_history_corpus
from ..history.retrievers import DEFAULT_ALGORITHM, AlgorithmName, HistoryIndex, RetrievalHit, hit_payload
from ..ontology.infer import LLMFn, llm_enrich, rule_based_ontology, validate_joins, _humanize
from ..ontology.models import ColumnMapping, Concept, Metric, Ontology, Relationship, ReviewItem
from ..ontology.search import search_ontology


PROTECTED = {"reviewed", "certified"}


@dataclass
class ProgressiveResult:
    ontology: Ontology
    retrieved_history: list[dict[str, Any]] = field(default_factory=list)
    ontology_hits: list[dict[str, Any]] = field(default_factory=list)
    candidate_tables: list[str] = field(default_factory=list)
    newly_inferred_tables: list[str] = field(default_factory=list)
    already_inferred_tables: list[str] = field(default_factory=list)
    retrieval_algorithm: str = DEFAULT_ALGORITHM
    retrieval_elapsed_ms: float = 0.0
    notes: list[str] = field(default_factory=list)

    def public_dict(self) -> dict[str, Any]:
        return {
            "retrieved_history": self.retrieved_history,
            "ontology_hits": self.ontology_hits,
            "candidate_tables": self.candidate_tables,
            "newly_inferred_tables": self.newly_inferred_tables,
            "already_inferred_tables": self.already_inferred_tables,
            "retrieval_algorithm": self.retrieval_algorithm,
            "retrieval_elapsed_ms": self.retrieval_elapsed_ms,
            "notes": self.notes,
            "inferred_tables": list((self.ontology.meta or {}).get("inferred_tables") or []),
        }


def _inferred_tables(ontology: Ontology) -> set[str]:
    raw = (ontology.meta or {}).get("inferred_tables") or []
    return {str(x) for x in raw}


def _set_inferred_tables(ontology: Ontology, tables: set[str]) -> None:
    ontology.meta["inferred_tables"] = sorted(tables)


def _catalog_subset(catalog: Catalog, table_names: Sequence[str]) -> Catalog:
    wanted = {t.lower() for t in table_names}
    tables = [t for t in catalog.tables if t.name.lower() in wanted]
    return Catalog(tables=tables, meta=dict(catalog.meta or {}))


def match_tables_by_keywords(catalog: Catalog, query: str) -> list[str]:
    q = (query or "").strip().lower()
    if not q:
        return []
    scored: list[tuple[float, str]] = []
    syn_map = {
        "customer": ["客户", "用户"],
        "loan": ["贷款", "借款"],
        "payment": ["还款", "支付", "逾期"],
    }
    for t in catalog.tables:
        score = 0.0
        if t.name.lower() in q:
            score += 50
        low = t.name.lower()
        for key, syns in syn_map.items():
            if key in low and any(s in q for s in syns):
                score += 40
        for c in t.columns:
            cn = c.name.lower()
            if cn and cn in q:
                score += 20
            if any(0x4e00 <= ord(ch) <= 0x9fff for ch in c.name):
                overlap = len(set(q) & set(c.name.lower()))
                if overlap >= 2:
                    score += 5 * overlap
        if score > 0:
            scored.append((score, t.name))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [name for _, name in scored]


def _status_rank(status: str) -> int:
    return {"draft": 0, "reviewed": 1, "certified": 2}.get(status, 0)


def merge_ontology(base: Ontology, incoming: Ontology) -> Ontology:
    """Merge incoming draft into base without downgrading reviewed/certified."""

    def concept_key(c: Concept) -> str:
        return c.name.strip().lower()

    by_concept = {concept_key(c): c for c in base.concepts}
    for c in incoming.concepts:
        key = concept_key(c)
        old = by_concept.get(key)
        if old is None:
            hit = None
            for oc in base.concepts:
                names = {oc.name.lower(), *[s.lower() for s in oc.synonyms]}
                if c.name.lower() in names or any(s.lower() in names for s in c.synonyms):
                    hit = oc
                    break
            if hit is None:
                base.concepts.append(c)
                by_concept[key] = c
            else:
                if _status_rank(hit.status) >= _status_rank("reviewed"):
                    base.review_queue.append(
                        ReviewItem(
                            kind="concept",
                            target=hit.name,
                            message="渐进推断提出更新但已确认，未覆盖: %s" % (c.description[:120],),
                        )
                    )
                else:
                    syn = sorted(set(hit.synonyms) | set(c.synonyms) | {c.name, hit.name})
                    hit.description = c.description or hit.description
                    hit.synonyms = syn
                    hit.source = c.source or hit.source
        else:
            if _status_rank(old.status) >= _status_rank("reviewed"):
                if c.description and c.description != old.description:
                    base.review_queue.append(
                        ReviewItem(
                            kind="concept",
                            target=old.name,
                            message="渐进推断与已确认概念冲突，未覆盖",
                        )
                    )
            else:
                syn = sorted(set(old.synonyms) | set(c.synonyms))
                old.description = c.description or old.description
                old.synonyms = syn
                old.source = c.source or old.source

    def map_key(m: ColumnMapping) -> str:
        return "%s.%s" % (m.table.lower(), m.column.lower())

    by_map = {map_key(m): m for m in base.mappings}
    for m in incoming.mappings:
        k = map_key(m)
        old = by_map.get(k)
        if old is None:
            base.mappings.append(m)
            by_map[k] = m
        elif _status_rank(old.status) < _status_rank("reviewed"):
            if m.description:
                old.description = m.description
            if m.concept:
                old.concept = m.concept
        elif m.description and m.description != old.description:
            base.review_queue.append(
                ReviewItem(kind="mapping", target=k, message="渐进推断列含义与已确认冲突，未覆盖")
            )

    def rel_key(r: Relationship) -> str:
        return "%s.%s->%s.%s" % (
            r.left_table.lower(),
            r.left_column.lower(),
            r.right_table.lower(),
            r.right_column.lower(),
        )

    by_rel = {rel_key(r): r for r in base.relationships}
    for r in incoming.relationships:
        k = rel_key(r)
        old = by_rel.get(k)
        if old is None:
            rev = "%s.%s->%s.%s" % (
                r.right_table.lower(),
                r.right_column.lower(),
                r.left_table.lower(),
                r.left_column.lower(),
            )
            if rev in by_rel:
                continue
            base.relationships.append(r)
            by_rel[k] = r
        elif _status_rank(old.status) < _status_rank("reviewed"):
            old.evidence = {**(old.evidence or {}), **(r.evidence or {})}
            if r.cardinality and r.cardinality != "unknown":
                old.cardinality = r.cardinality

    by_metric = {m.name.lower(): m for m in base.metrics}
    for m in incoming.metrics:
        old = by_metric.get(m.name.lower())
        if old is None:
            base.metrics.append(m)
            by_metric[m.name.lower()] = m
        elif _status_rank(old.status) < _status_rank("reviewed"):
            old.description = m.description or old.description
            old.sql = m.sql or old.sql
        else:
            base.review_queue.append(
                ReviewItem(kind="metric", target=old.name, message="渐进推断指标与已确认冲突，未覆盖")
            )

    for item in incoming.review_queue:
        base.review_queue.append(item)

    base.meta = {
        **(base.meta or {}),
        **{k: v for k, v in (incoming.meta or {}).items() if k != "inferred_tables"},
    }
    return base


def _hit_content(h: RetrievalHit) -> str:
    if h.content:
        return h.content
    if h.doc is not None:
        return h.doc.text
    return h.snippet


_DEF_PATTERNS = [
    # comment lines such as "-- 口径说明：逾期率 = ..." / "# 定义: ..."
    re.compile(r"(?m)^\s*(?:--|#|//)?\s*(?:口径说明|口径|定义)\s*[:：]\s*(.+?)\s*$"),
]
_NAME_EQ = re.compile(r"^\s*([^\s=＝:：，,。]{2,30})\s*(?:[=＝]|≈|:：)\s*(.+)$")
_ALIAS = re.compile(r'(?i)\bAS\s+["`\[]?([\u4e00-\u9fff][\w\u4e00-\u9fff]*)')
_GENERIC_ALIAS = {"笔数", "数量", "客户数", "贷款笔数", "还款笔数", "金额", "合计"}


def metrics_from_history(hits: Sequence[RetrievalHit]) -> list[Metric]:
    """Rule-based fallback (no LLM): draft口径 taken from explicit definition lines
    in the full retrieved code. Does not rely on a fixed list of business terms.
    """
    metrics: list[Metric] = []
    seen: set[str] = set()

    def add(name: str, desc: str, h: RetrievalHit) -> None:
        name = name.strip().strip('`"')
        key = name.lower()
        if not name or key in seen:
            return
        seen.add(key)
        metrics.append(
            Metric(
                name="hist_%s" % name,
                concept=None,
                description="历史代码口径参考（draft，规则抽取）：%s；来源 %s" % (desc.strip(), h.path),
                sql="-- 口径参考，非可执行 SQL。来源: %s\n%s" % (h.path, _hit_content(h)),
                status="draft",
            )
        )

    for h in hits:
        text = _hit_content(h)
        for pat in _DEF_PATTERNS:
            for m in pat.finditer(text):
                body = m.group(1).strip()
                eq = _NAME_EQ.match(body)
                if eq:
                    add(eq.group(1), body, h)
        for m in _ALIAS.finditer(text):
            alias = m.group(1)
            if alias not in _GENERIC_ALIAS:
                add(alias, "SQL 输出列 %s（定义见来源文件）" % alias, h)
    return metrics


def history_reference_for_llm(retrieved_public: Sequence[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
    """Compact口径参考 entries for LLM prompts: full chunk content, line breaks kept."""
    out = []
    for h in list(retrieved_public)[:limit]:
        item = {
            "source_path": h.get("path"),
            "title": h.get("title"),
            "rank": h.get("rank"),
            "tables": h.get("tables"),
            "code": h.get("content") or h.get("snippet") or "",
        }
        if h.get("chunk_count", 1) > 1:
            item["chunk"] = "%s/%s" % (h.get("chunk_index"), h.get("chunk_count"))
        if h.get("content_truncated"):
            item["truncated"] = True
        out.append(item)
    return out


async def llm_enrich_with_history(
    ontology: Ontology,
    catalog: Catalog,
    llm: LLMFn,
    history_snippets: list[dict[str, Any]],
) -> Ontology:
    """Enrich subset ontology using history code as口径参考 only."""
    summary = {
        "tables": [
            {
                "name": t.name,
                "rows": t.row_count,
                "columns": [
                    {"name": c.name, "type": c.data_type, "samples": c.samples[:5]} for c in t.columns
                ],
            }
            for t in catalog.tables
        ],
        "history_code_reference": history_reference_for_llm(history_snippets, limit=6),
    }
    system = (
        "你是数据本体助手。根据表结构和历史查询代码中的口径说明，为每张表生成业务概念 JSON。"
        "历史代码仅用于理解已有业务口径，不要根据历史代码拼接或改写可执行 SQL。"
        "history_code_reference 中每条的 code 是命中的历史代码片段全文（含注释与口径说明）。"
        '字段：{"concepts":[{"table":"表名","name":"中文业务名","description":"一句业务含义",'
        '"synonyms":["同义词"],"column_meanings":[{"column":"列名","meaning":"业务含义"}]}],'
        '"history_metrics":[{"name":"指标或口径名称（按历史代码中的叫法）","description":"口径定义，尽量保留代码中的计算公式和过滤条件",'
        '"source_path":"该口径出自的历史文件路径（取自 source_path）"}]}。'
        "必须覆盖输入中的每一张表；只输出 JSON。"
        "history_metrics 从历史代码全文中归纳，凡是代码注释或 SQL 中定义/计算的业务指标、口径都可列出，"
        "不要局限于固定的指标名称；每条必须给出 source_path；全部视为 draft。"
    )
    user = "输入如下：\n" + json.dumps(summary, ensure_ascii=False, default=str)
    try:
        text = await llm(system, user)
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\n?", "", text)
            text = re.sub(r"\n?```$", "", text)
        data = json.loads(text)
        by_name = {c.name: c for c in ontology.concepts}
        for item in data.get("concepts") or []:
            name = item.get("name")
            table = (item.get("table") or "").strip()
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
            desc = item.get("description") or (target.description if target else "")
            syn = list({*((target.synonyms if target else [])), *(item.get("synonyms") or [])})
            if name:
                syn.append(name)
            if table:
                syn.append(table)
            syn = sorted({s for s in syn if s})
            if target is not None:
                if _status_rank(target.status) < _status_rank("reviewed"):
                    updated = target.model_copy(
                        update={
                            "name": name or target.name,
                            "description": desc,
                            "synonyms": syn,
                            "source": "auto",
                        }
                    )
                    ontology.concepts = [updated if c.name == target.name else c for c in ontology.concepts]
                    by_name.pop(target.name, None)
                    by_name[updated.name] = updated
            else:
                ontology.concepts.append(Concept(name=name or table, description=desc, synonyms=syn, source="auto"))
            for cm in item.get("column_meanings") or []:
                col = cm.get("column")
                meaning = cm.get("meaning") or ""
                if not col or not meaning:
                    continue
                for m in ontology.mappings:
                    if table and m.table != table:
                        continue
                    if m.column == col and _status_rank(m.status) < _status_rank("reviewed"):
                        m.description = meaning
        known_paths = {str(h.get("path")) for h in history_snippets}
        fallback_path = ", ".join(sorted(known_paths))
        for mh in data.get("history_metrics") or []:
            if not isinstance(mh, dict):
                continue
            mname = str(mh.get("name") or "").strip()
            if not mname:
                continue
            src = str(mh.get("source_path") or "").strip()
            if src not in known_paths:
                # tolerate bare file names
                match = [p for p in known_paths if src and (p.endswith(src) or src.endswith(p))]
                src = match[0] if match else (src or fallback_path)
            content = ""
            for h in history_snippets:
                if str(h.get("path")) == src:
                    content = h.get("content") or h.get("snippet") or ""
                    break
            ontology.metrics.append(
                Metric(
                    name=mname if mname.startswith("hist_") else "hist_%s" % mname,
                    concept=None,
                    description="历史代码口径参考（draft，LLM 归纳）：%s；来源 %s" % (mh.get("description") or "", src),
                    sql=("-- 口径参考，非可执行 SQL。来源: %s\n%s" % (src, content)) if content else "-- draft metric from history口径; not executable; 来源: %s" % src,
                    status="draft",
                )
            )
        ontology.meta["history_metrics_by_llm"] = len(data.get("history_metrics") or [])
        ontology.meta["llm_enriched"] = True
        ontology.meta["history_assisted"] = True
    except Exception as e:  # noqa: BLE001
        ontology.meta["llm_enrich_error"] = str(e)
        ontology = await llm_enrich(ontology, catalog, llm)
    return ontology


async def progressive_infer(
    conn: DataConnector,
    catalog: Catalog,
    ontology: Ontology | None,
    question: str,
    history_dir: str | Path | None,
    llm: LLMFn | None = None,
    algorithm: AlgorithmName = DEFAULT_ALGORITHM,
    limit: int = 5,
    force_tables: Sequence[str] | None = None,
) -> ProgressiveResult:
    base = ontology or Ontology()
    notes: list[str] = []
    history_docs: list[HistoryDoc] = []
    retrieved: list[RetrievalHit] = []
    elapsed = 0.0
    if history_dir:
        history_docs = load_history_corpus(history_dir)
        if history_docs:
            index = HistoryIndex(history_docs)
            result = index.search(question, algorithm=algorithm, limit=limit)
            retrieved = result.hits
            elapsed = result.elapsed_ms
            notes.append("历史代码文档 %d 篇，检索算法 %s" % (len(history_docs), algorithm))
        else:
            notes.append("历史代码目录为空或不存在: %s" % history_dir)
    else:
        notes.append("未配置历史代码目录，跳过历史检索")

    ont_hits = search_ontology(base, question, limit=limit) if (base.concepts or base.metrics) else []

    tables: set[str] = set()
    if force_tables:
        tables.update(force_tables)
    for h in retrieved:
        tables.update(h.tables)

    catalog_names = {t.name.lower(): t.name for t in catalog.tables}
    resolved: set[str] = set()
    for t in tables:
        if t.lower() in catalog_names:
            resolved.add(catalog_names[t.lower()])
        else:
            for cn, real in catalog_names.items():
                if t.lower() in cn or cn in t.lower():
                    resolved.add(real)
    if not resolved:
        resolved.update(match_tables_by_keywords(catalog, question))
        if resolved:
            notes.append("未命中历史表名，改用关键词匹配候选表")
    if not resolved:
        already = _inferred_tables(base)
        if already:
            resolved = {t.name for t in catalog.tables if t.name not in already}
            notes.append("无法定位表，回退为尚未推断的全部表")
        else:
            resolved = {t.name for t in catalog.tables}
            notes.append("首次推断：覆盖全部表")

    already = _inferred_tables(base)
    for m in base.mappings:
        already.add(m.table)
    need = sorted(t for t in resolved if t not in already)

    # snippet = short preview; content = full matched chunk (line breaks kept, capped)
    retrieved_public = [hit_payload(h) for h in retrieved]
    ont_public = [
        {"kind": h.kind, "name": h.name, "score": h.score, "snippet": h.snippet} for h in ont_hits
    ]

    base.meta["history_reference"] = {
        "question": question[:200],
        "algorithm": algorithm,
        "hits": history_reference_for_llm(retrieved_public, limit=5),
    }

    if not need:
        notes.append("涉及表均已推断，跳过本体推断")
        return ProgressiveResult(
            ontology=base,
            retrieved_history=retrieved_public,
            ontology_hits=ont_public,
            candidate_tables=sorted(resolved),
            newly_inferred_tables=[],
            already_inferred_tables=sorted(already & resolved),
            retrieval_algorithm=algorithm,
            retrieval_elapsed_ms=elapsed,
            notes=notes,
        )

    neighbor: set[str] = set(need)
    need_cols: set[str] = set()
    for tname in need:
        tp = catalog.table(tname)
        if tp:
            for c in tp.columns:
                need_cols.add(c.name.lower())
    for t in catalog.tables:
        if t.name in neighbor:
            continue
        if any(c.name.lower() in need_cols for c in t.columns):
            if t.name in already or t.name in resolved:
                neighbor.add(t.name)

    sub = _catalog_subset(catalog, sorted(neighbor))
    draft = rule_based_ontology(sub)
    draft.relationships = [
        r for r in draft.relationships if r.left_table in need or r.right_table in need
    ]
    draft = validate_joins(conn, draft, catalog)
    if llm is not None:
        enrich_cat = _catalog_subset(catalog, need)
        draft = await llm_enrich_with_history(draft, enrich_cat, llm, retrieved_public)
        if draft.meta.get("llm_enrich_error"):
            notes.append("LLM 归纳历史口径失败，改用规则抽取")
            for m in metrics_from_history(retrieved):
                draft.metrics.append(m)
    else:
        # no LLM: rule fallback based on explicit 口径/定义 lines and SQL aliases,
        # not on a fixed list of business terms
        for m in metrics_from_history(retrieved):
            draft.metrics.append(m)

    need_l = {n.lower() for n in need}
    draft.mappings = [m for m in draft.mappings if m.table in need]
    kept_concepts: list[Concept] = []
    mapped_concepts = {m.concept for m in draft.mappings}
    for c in draft.concepts:
        if c.name in mapped_concepts:
            kept_concepts.append(c)
            continue
        if c.name.lower() in need_l or any(s.lower() in need_l for s in c.synonyms):
            kept_concepts.append(c)
    draft.concepts = kept_concepts

    merged = merge_ontology(base, draft)
    new_inferred = set(already) | set(need)
    _set_inferred_tables(merged, new_inferred)
    merged.meta["last_progressive"] = {
        "question": question[:200],
        "algorithm": algorithm,
        "newly_inferred_tables": need,
        "retrieved": [h["path"] for h in retrieved_public],
    }
    notes.append("新推断表: %s" % (", ".join(need) if need else "无"))

    return ProgressiveResult(
        ontology=merged,
        retrieved_history=retrieved_public,
        ontology_hits=ont_public,
        candidate_tables=sorted(resolved),
        newly_inferred_tables=need,
        already_inferred_tables=sorted(already & resolved),
        retrieval_algorithm=algorithm,
        retrieval_elapsed_ms=elapsed,
        notes=notes,
    )
