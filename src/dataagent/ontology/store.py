"""OntologyStore: single source of truth for draft validation, merge-on-write, and human certification."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from ..data.sql_guard import validate_readonly_sql
_SECRET_NAME_RE = re.compile(
    r"(?i)(^\.env(\..*)?$|\.env$|secret|credential|^id_rsa|\.pem$|\.key$|\.p12$|\.pfx$)"
)


def _is_within(root: Path, target: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def _is_secret_name(path: Path) -> bool:
    return bool(_SECRET_NAME_RE.search(path.name))

_TABLE_DRAFT_RE = re.compile(r"(?:^|/)ontology/drafts/table_(.+)\.ya?ml$", re.IGNORECASE)
_METRIC_DRAFT_RE = re.compile(r"(?:^|/)ontology/drafts/metric_(.+)\.ya?ml$", re.IGNORECASE)
_SQL_STARTER_RE = re.compile(r"^\s*(?:select|with|delete|drop|insert|update|alter|create|truncate)\b", re.IGNORECASE)


class OntologyValidationError(ValueError):
    """Raised when an ontology YAML document fails schema, SQL, or governance invariants."""


def _compute_schema_fingerprint(columns: list[str]) -> str:
    norm = sorted({str(c).strip().lower() for c in columns if str(c).strip()})
    return hashlib.sha256("|".join(norm).encode("utf-8")).hexdigest()[:16]


def _dedup_str_list(items: list[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        s = str(it).strip()
        if not s:
            continue
        key = s.lower()
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _merge_relationships(old_rels: Any, new_rels: Any) -> list[Any]:
    merged: list[Any] = []
    seen: set[str] = set()
    for src in (old_rels or [], new_rels or []):
        if not isinstance(src, list):
            continue
        for item in src:
            if isinstance(item, dict):
                join_expr = str(item.get("join") or item.get("on") or "").strip().lower()
                sig = f"{str(item.get('target', '')).strip().lower()}|{join_expr}"
            else:
                sig = str(item).strip().lower()
            if sig and sig not in seen:
                seen.add(sig)
                merged.append(item)
    return merged


def _merge_metrics(old_metrics: Any, new_metrics: Any) -> list[Any]:
    by_name: dict[str, Any] = {}
    order: list[str] = []
    for src in (old_metrics or [], new_metrics or []):
        if not isinstance(src, list):
            continue
        for item in src:
            if isinstance(item, dict):
                key = str(item.get("name") or item.get("metric") or "").strip().lower() or str(item)
            else:
                key = str(item).strip().lower()
            if key not in by_name:
                order.append(key)
            by_name[key] = item
    return [by_name[k] for k in order]


def _dedup_invariants(items: list[Any]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        itype = str(it.get("type") or "").strip().lower()
        rule = str(it.get("rule") or "").strip()
        if not itype or not rule:
            continue
        sig = (itype, rule.lower())
        if sig not in seen:
            seen.add(sig)
            out.append({"type": itype, "rule": rule})
    return out


def merge_draft_dicts(existing: dict[str, Any], incoming: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """Bounded semantic merge for ontology drafts (strict typed invariants, max 8)."""
    merged = dict(existing)
    merged.pop("lessons", None)
    for k, v in incoming.items():
        if v is not None:
            merged[k] = v

    merged["status"] = "draft"

    # Columns: keep existing column semantics unless overwritten by incoming
    if isinstance(existing.get("columns"), dict) and isinstance(incoming.get("columns"), dict):
        cols = dict(existing["columns"])
        cols.update(incoming["columns"])
        merged["columns"] = cols

    # Invariants: bounded union (max 8, prioritizing incoming)
    old_inv = existing.get("invariants") if isinstance(existing.get("invariants"), list) else []
    new_inv = incoming.get("invariants") if isinstance(incoming.get("invariants"), list) else []
    new_dedup = _dedup_invariants(new_inv)[:8]
    merged_inv = _dedup_invariants(old_inv + new_dedup)
    if len(merged_inv) > 8:
        new_sigs = {(x["type"], x["rule"].lower()) for x in new_dedup}
        tail_old = [x for x in _dedup_invariants(old_inv) if (x["type"], x["rule"].lower()) not in new_sigs]
        keep_old = tail_old[-(8 - len(new_dedup)):] if len(new_dedup) < 8 else []
        merged_inv = keep_old + new_dedup
    if merged_inv:
        merged["invariants"] = merged_inv

    # Synonyms: monotonic union
    old_syn = existing.get("synonyms") if isinstance(existing.get("synonyms"), list) else []
    new_syn = incoming.get("synonyms") if isinstance(incoming.get("synonyms"), list) else []
    merged_syn = _dedup_str_list(old_syn + new_syn)
    if merged_syn:
        merged["synonyms"] = merged_syn

    # Tables list (for metric_*.yaml)
    if isinstance(existing.get("tables"), list) or isinstance(incoming.get("tables"), list):
        old_tbls = existing.get("tables") if isinstance(existing.get("tables"), list) else []
        new_tbls = incoming.get("tables") if isinstance(incoming.get("tables"), list) else []
        merged["tables"] = _dedup_str_list(old_tbls + new_tbls)

    # Relationships & inline metrics
    if existing.get("relationships") or incoming.get("relationships"):
        merged["relationships"] = _merge_relationships(existing.get("relationships"), incoming.get("relationships"))
    if existing.get("metrics") or incoming.get("metrics"):
        merged["metrics"] = _merge_metrics(existing.get("metrics"), incoming.get("metrics"))

    stats = {
        "invariants_preserved": max(0, len(merged_inv) - len(new_dedup)),
        "total_invariants": len(merged_inv),
    }
    return merged, stats


_ALLOWED_TABLE_KEYS = {
    "table", "concept", "entity", "object_kind", "status", "description", "grain",
    "primary_key", "temporal", "partition_key", "time_column", "synonyms", "columns",
    "relationships", "metrics", "invariants", "source", "source_refs",
    "verified_at", "certified_at",
}
_ALLOWED_METRIC_KEYS = {
    "metric", "name_cn", "metric_alias", "status", "entity", "description",
    "grain", "aggregability", "tables", "population", "numerator", "denominator",
    "filters", "dimensions", "time_dimension", "unit", "formula_hint", "invariants",
    "source", "source_refs", "verified_at", "certified_at",
}
_VALID_OBJECT_KINDS = {"event", "snapshot", "dimension", "aggregate"}
_VALID_AGGREGABILITIES = {"additive", "semi_additive", "non_additive"}
_VALID_INVARIANT_TYPES = {"key", "domain", "temporal", "lineage", "casting"}
_VALID_CARDINALITIES = {
    "1:1", "1:n", "n:1", "n:m",
    "one_to_one", "one_to_many", "many_to_one", "many_to_many",
}
_FORBIDDEN_KEY_RE = re.compile(
    r"(?i)(reference_result|snapshot|query_result|sample_row|monthly_data|"
    r"monthly_result|latest_dt|latest_partition|result_table|actual_value|"
    r"benchmark_number|current_result|findings|conclusion)"
)
_MD_TABLE_RE = re.compile(r"\|[\s:\-]{3,}\|")
_HARDCODED_DT_RE = re.compile(r"(?i)\b(?:dt|pt|stat_dt|biz_date|part_dt)\s*=\s*['\"]?\d{8}['\"]?")
_DATE_SERIES_RE = re.compile(r"\b20\d{2}[-/]?(?:0[1-9]|1[0-2])(?:[-/]?(?:0[1-9]|[12]\d|3[01]))?\b")
_LARGE_COUNT_RE = re.compile(r"\b\d{1,3}(?:,\d{3})+\b|\d+(?:\.\d+)?\s*[万亿]\s*[笔人条件单元]")
_METHODOLOGY_POLLUTION_RE = re.compile(
    r"(?i)\b(OLS|IPW|propensity\s+(?:score|matching)|p-?value|p\s*[=<>]\s*0\.\d+|"
    r"chi[- ]?square|t-?test|mann[- ]?whitney|logistic\s+regression|xgboost|lightgbm|random\s+forest)\b"
)


class OntologyStore:
    """Single source of truth managing L1 drafts and L2 certified ontology lifecycle."""

    def __init__(self, ontology_root: Path, dialect: str = "duckdb"):
        self.root = ontology_root.resolve()
        self.drafts_dir = self.root / "drafts"
        self.certified_dir = self.root / "certified"
        self.dialect = dialect

    def validate_draft_yaml(self, rel_path: str, raw_content: str) -> dict[str, Any]:
        """Strictly validate draft YAML against formal 6-element Ontology Schema & anti-pollution lint."""
        norm = rel_path.replace("\\", "/").lstrip("./")
        is_tbl = bool(_TABLE_DRAFT_RE.search(norm))
        is_met = bool(_METRIC_DRAFT_RE.search(norm))

        try:
            parsed = yaml.safe_load(raw_content)
        except Exception as exc:
            raise OntologyValidationError(f"本体草稿 YAML 语法校验失败：{exc}。请修正为合法 YAML 后重写。") from exc

        if not isinstance(parsed, dict):
            raise OntologyValidationError("本体草稿格式校验失败：顶层必须为 YAML 键值对（mapping）。")

        if is_tbl or is_met:
            allowed_keys = _ALLOWED_TABLE_KEYS if is_tbl else _ALLOWED_METRIC_KEYS
            unknown_keys = [str(k) for k in parsed.keys() if str(k) not in allowed_keys]
            if unknown_keys:
                hint = "（请使用分类公理 `invariants`，不再使用自由文本 `lessons`）" if "lessons" in unknown_keys else ""
                raise OntologyValidationError(
                    f"本体规范校验失败：禁止使用非标准顶层字段 {unknown_keys}{hint}。"
                    f"允许字段：{sorted(allowed_keys)}。"
                )

            missing: list[str] = []
            if parsed.get("status") != "draft":
                missing.append("status: draft")
            if is_tbl:
                for key in ("table", "object_kind", "grain", "primary_key", "description", "synonyms", "columns", "invariants"):
                    if not parsed.get(key):
                        missing.append(key)
            elif is_met:
                for key in ("metric", "entity", "tables", "grain", "aggregability", "population", "formula_hint", "invariants"):
                    if not parsed.get(key):
                        missing.append(key)
            if missing:
                raise OntologyValidationError(
                    f"严格本体论校验失败：缺少必填原语字段 {', '.join(missing)}。"
                    "请按 `skills/progressive_ontology.md` 补齐后重写。"
                )

            # Enum checks: object_kind / aggregability
            if is_tbl:
                okind = str(parsed.get("object_kind") or "").strip().lower()
                if okind not in _VALID_OBJECT_KINDS:
                    raise OntologyValidationError(
                        f"本体原语校验失败：`object_kind` 必须为 {sorted(_VALID_OBJECT_KINDS)} 之一（当前 `{okind}`）。"
                    )
            if is_met:
                agg = str(parsed.get("aggregability") or "").strip().lower()
                if agg not in _VALID_AGGREGABILITIES:
                    raise OntologyValidationError(
                        f"本体原语校验失败：`aggregability`（可加性公理）必须为 {sorted(_VALID_AGGREGABILITIES)} 之一（当前 `{agg}`）。"
                    )
                fhint = str(parsed.get("formula_hint") or "").strip()
                if len(fhint) > 500:
                    raise OntologyValidationError(
                        f"本体精简拦截：`formula_hint` 超过 500 字符上限（当前 {len(fhint)} 字符）。请只保留核心参数化计算表达式。"
                    )

            # Description concise budget (aligned with NVIDIA 1-2 sentence principle)
            desc_val = parsed.get("description")
            if isinstance(desc_val, str) and len(desc_val.strip()) > 240:
                raise OntologyValidationError(
                    f"本体精简拦截：`description` 超过 240 字上限（当前 {len(desc_val.strip())} 字）。"
                    "请用 1–2 句话概括实体与粒度，字段语义放 `columns`，结构公理放 `invariants`。"
                )

            # Columns: real physical column names + 1-sentence semantics <= 120 chars
            cols_val = parsed.get("columns")
            if is_tbl:
                if not isinstance(cols_val, dict) or not cols_val:
                    raise OntologyValidationError("本体原语校验失败：`columns` 必须为非空映射（只记录核心/易错的真实物理列）。")
                bad_cols = [str(c) for c in cols_val.keys() if "/" in str(c) or "," in str(c)]
                if bad_cols:
                    raise OntologyValidationError(
                        f"本体规范拦截：`columns` 包含非法拼接列名 {bad_cols[:4]}。请按真实物理列名逐列记录。"
                    )
                for cname, cmeta in cols_val.items():
                    sem = ""
                    if isinstance(cmeta, dict):
                        sem = str(cmeta.get("semantics") or cmeta.get("description") or "").strip()
                    elif isinstance(cmeta, str):
                        sem = cmeta.strip()
                    if len(sem) > 120:
                        raise OntologyValidationError(
                            f"本体精简拦截：列 `{cname}` 的语义描述超过 120 字（当前 {len(sem)} 字）。每列限 1 句话描述。"
                        )

            # Relationships: require target + cardinality + join
            rels = parsed.get("relationships")
            if rels is not None:
                if not isinstance(rels, list):
                    raise OntologyValidationError("本体原语校验失败：`relationships` 必须为列表。")
                for idx, rel in enumerate(rels):
                    if not isinstance(rel, dict):
                        raise OntologyValidationError(f"本体原语校验失败：`relationships[{idx}]` 必须为键值对对象。")
                    tgt = str(rel.get("target") or "").strip()
                    card = str(rel.get("cardinality") or "").strip().lower()
                    jexpr = str(rel.get("join") or "").strip()
                    if not tgt or not jexpr or card not in _VALID_CARDINALITIES:
                        raise OntologyValidationError(
                            f"本体原语校验失败：`relationships[{idx}]` 必须包含 `target`、`join` 以及合法 `cardinality`（1:1 / 1:N / N:1 / N:M）。"
                        )

            # Typed Invariants: list of {type, rule}, 1..8 items
            invs = parsed.get("invariants")
            if not isinstance(invs, list) or not invs:
                raise OntologyValidationError(
                    "本体原语校验失败：`invariants` 必须为非空列表，每项格式为 `{type: key|domain|temporal|lineage|casting, rule: '...'}`。"
                )
            if len(invs) > 8:
                raise OntologyValidationError(
                    f"本体精简拦截：`invariants` 超过 8 条上限（当前 {len(invs)} 条）。请合并去重保留高价值原子公理。"
                )
            for idx, inv in enumerate(invs):
                if not isinstance(inv, dict):
                    raise OntologyValidationError(
                        f"本体原语校验失败：`invariants[{idx}]` 必须为 `{ { 'type': '...', 'rule': '...' } }` 对象，禁止散文字符串。"
                    )
                itype = str(inv.get("type") or "").strip().lower()
                rule = str(inv.get("rule") or "").strip()
                if itype not in _VALID_INVARIANT_TYPES or not rule:
                    raise OntologyValidationError(
                        f"本体原语校验失败：`invariants[{idx}].type` 必须为 {sorted(_VALID_INVARIANT_TYPES)} 之一且 `rule` 非空。"
                    )
                if len(rule) > 200:
                    raise OntologyValidationError(
                        f"本体精简拦截：`invariants[{idx}].rule` 超过 200 字（当前 {len(rule)} 字）。每条公理请浓缩为 1 句原子规则。"
                    )

            # Total byte budget (hard safety floor)
            raw_bytes = len(raw_content.encode("utf-8"))
            if raw_bytes > 4500:
                raise OntologyValidationError(
                    f"本体精简拦截：单份草稿体积超过 4500 字节上限（当前 {raw_bytes} 字节）。"
                    "请仅保留核心/易错列、验证过的关联与 ≤ 8 条原子公理。"
                )

        # Reject DEPRECATED zombie drafts
        title_val = str(parsed.get("metric") or parsed.get("table") or "").strip()
        if title_val.upper().startswith("DEPRECATED"):
            raise OntologyValidationError(
                "本体规范校验失败：禁止新建或写入 DEPRECATED 废稿。请直接覆写/更新规范本体文件本身。"
            )

        # Anti-Data-Pollution & Anti-Methodology-Pollution Lint
        found_dates: set[str] = set()

        def _scan_node(node: Any, key_path: str = "") -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    ks = str(k)
                    if _FORBIDDEN_KEY_RE.search(ks):
                        raise OntologyValidationError(
                            f"本体防污染拦截：禁止写入易过期快照字段 `{ks}`。本体只记录稳定语义结构、公式与公理。"
                        )
                    _scan_node(v, f"{key_path}.{ks}" if key_path else ks)
            elif isinstance(node, list):
                for item in node:
                    _scan_node(item, key_path)
            elif isinstance(node, str):
                leaf_key = key_path.rsplit(".", 1)[-1].lower()
                if leaf_key in ("verified_at", "certified_at", "source", "source_refs"):
                    return
                if _MD_TABLE_RE.search(node):
                    raise OntologyValidationError(
                        f"本体防污染拦截：字段 `{key_path}` 包含 Markdown 数据结果表格。本体严禁存放查询结果表。"
                    )
                if leaf_key in ("formula_hint", "filters", "partition_key", "population"):
                    m_dt = _HARDCODED_DT_RE.search(node)
                    if m_dt:
                        raise OntologyValidationError(
                            f"本体防污染拦截：字段 `{key_path}` 硬编码了具体分区值 `{m_dt.group(0)}`。"
                            "请改用参数占位符（如 `dt = '<latest_dt>'`），partition_key 只写列名（如 `dt`）。"
                        )
                if leaf_key in ("formula_hint", "rule", "description"):
                    m_meth = _METHODOLOGY_POLLUTION_RE.search(node)
                    if m_meth:
                        raise OntologyValidationError(
                            f"本体分层拦截：字段 `{key_path}` 包含统计检验/建模方法 `{m_meth.group(0)}`。"
                            "分析方法与建模 SOP 属于 `skills/`，本体只沉淀稳定语义、关系与数据公理。"
                        )
                m_cnt = _LARGE_COUNT_RE.search(node)
                if m_cnt:
                    raise OntologyValidationError(
                        f"本体防污染拦截：字段 `{key_path}` 包含疑似业务统计快照数字 `{m_cnt.group(0)}`。"
                        "本体只沉淀抽象口径、字段语义与结构公理，严禁把某次查询的笔数/规模写入本体。"
                    )
                cleaned = re.sub(r"history/[\w/.\-]+", "", node)
                for dm in _DATE_SERIES_RE.findall(cleaned):
                    found_dates.add(dm)

        _scan_node(parsed)
        if len(found_dates) >= 3:
            sample_dates = sorted(found_dates)[:4]
            raise OntologyValidationError(
                f"本体防污染拦截：检测到多个具体时点日期（{sample_dates}），疑似将多月查询快照写入本体。"
                "请剥离所有具体月份/日期的统计结果，仅保留稳定语义口径。"
            )

        formula = parsed.get("formula_hint")
        if isinstance(formula, str) and formula.strip() and _SQL_STARTER_RE.match(formula.strip()):
            guard = validate_readonly_sql(formula.strip(), dialect=self.dialect)
            if not guard.ok:
                raise OntologyValidationError(
                    f"本体草稿 formula_hint SQL 校验失败：{guard.error}。请修正为合法只读 SQL 后重写。"
                )

        return parsed

    def upsert_draft(
        self,
        rel_path: str,
        raw_content: str,
        overwrite: bool = True,
    ) -> tuple[Path, dict[str, Any]]:
        """Validate and bounded-merge a draft YAML under ontology/drafts/."""
        norm = rel_path.replace("\\", "/").lstrip("./")
        if not norm.lower().startswith("ontology/drafts/"):
            raise OntologyValidationError("Agent 仅允许写入 ontology/drafts/ 下的草稿本体")
        rel = norm[len("ontology/drafts/") :].lstrip("/")
        if not rel or ".." in Path(rel).parts:
            raise OntologyValidationError(f"非法本体草稿路径: {rel_path}")

        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        target = (self.drafts_dir / rel).resolve(strict=False)
        if not _is_within(self.drafts_dir, target) or target == self.drafts_dir:
            raise OntologyValidationError(f"拒绝写入：目标越出 ontology/drafts/: {rel_path}")
        if _is_secret_name(target):
            raise OntologyValidationError(f"拒绝写入机密文件名: {target.name}")

        parsed = self.validate_draft_yaml(norm, raw_content)

        existed = target.exists() and target.is_file()
        if existed and not overwrite:
            raise OntologyValidationError(f"文件已存在且 overwrite=false: {rel_path}")

        merge_stats = {"invariants_preserved": 0, "total_invariants": len(parsed.get("invariants") or [])}
        final_doc = parsed
        if existed:
            try:
                old_doc = yaml.safe_load(target.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(old_doc, dict):
                    if str(old_doc.get("status", "")).strip().lower() in {"reviewed", "certified"}:
                        raise OntologyValidationError(f"拒绝覆盖：{norm} 包含 reviewed/certified 状态条目")
                    final_doc, merge_stats = merge_draft_dicts(old_doc, parsed)
            except OntologyValidationError:
                raise
            except Exception:
                final_doc = parsed

        dumped = yaml.safe_dump(final_doc, allow_unicode=True, sort_keys=False, width=120)
        if existed and len(dumped.encode("utf-8")) > 4500:
            incoming_dumped = yaml.safe_dump(parsed, allow_unicode=True, sort_keys=False, width=120)
            if len(incoming_dumped.encode("utf-8")) <= 4500:
                final_doc = parsed
                dumped = incoming_dumped
                merge_stats["consolidated"] = 1
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(target), flags, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(dumped)

        return target, {
            "path": f"ontology/drafts/{target.relative_to(self.drafts_dir).as_posix()}",
            "overwritten": existed,
            "merged": existed,
            **merge_stats,
        }

    def save_human_edit(self, rel_path: str, raw_content: str) -> Path:
        """Human governance edit for drafts/ or certified/ via Web UI or CLI."""
        norm = rel_path.replace("\\", "/").lstrip("/")
        if norm.lower().startswith("ontology/"):
            norm = norm[len("ontology/") :].lstrip("/")
        if not (norm.startswith("drafts/") or norm.startswith("certified/")):
            raise OntologyValidationError("仅允许编辑 drafts/ 或 certified/ 下的本体文件")
        if ".." in Path(norm).parts:
            raise OntologyValidationError(f"非法路径: {rel_path}")

        # Validate YAML syntax on .yaml/.yml
        if Path(norm).suffix.lower() in {".yaml", ".yml"}:
            try:
                parsed = yaml.safe_load(raw_content)
            except Exception as exc:
                raise OntologyValidationError(f"YAML 语法错误: {exc}") from exc
            if not isinstance(parsed, dict):
                raise OntologyValidationError("YAML 顶层必须为键值对（mapping）")

        target = (self.root / norm).resolve(strict=False)
        if not _is_within(self.root, target) or _is_secret_name(target):
            raise OntologyValidationError(f"拒绝写入路径: {rel_path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(raw_content, encoding="utf-8", newline="\n")
        return target

    def promote_to_certified(
        self,
        draft_rel_path: str,
        edited_content: str | None = None,
        physical_columns: list[str] | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        """Promote a draft ontology file to immutable certified/ with timestamp and schema fingerprint."""
        norm = draft_rel_path.replace("\\", "/").lstrip("/")
        if norm.lower().startswith("ontology/"):
            norm = norm[len("ontology/") :].lstrip("/")
        if not norm.startswith("drafts/"):
            raise OntologyValidationError("仅支持将 drafts/ 下的草稿认证为正式本体")
        if ".." in Path(norm).parts:
            raise OntologyValidationError(f"非法路径: {draft_rel_path}")

        src = (self.root / norm).resolve(strict=False)
        if not _is_within(self.drafts_dir, src) or not src.is_file():
            raise FileNotFoundError(f"草稿文件不存在: {draft_rel_path}")

        raw = edited_content if edited_content is not None else src.read_text(encoding="utf-8", errors="replace")
        try:
            doc = yaml.safe_load(raw)
        except Exception as exc:
            raise OntologyValidationError(f"YAML 语法错误，无法认证: {exc}") from exc
        if not isinstance(doc, dict):
            raise OntologyValidationError("YAML 顶层必须为键值对（mapping）")

        doc["status"] = "certified"
        doc["certified_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if physical_columns:
            doc["schema_fingerprint"] = _compute_schema_fingerprint(physical_columns)

        rel_sub = src.relative_to(self.drafts_dir)
        self.certified_dir.mkdir(parents=True, exist_ok=True)
        dest = (self.certified_dir / rel_sub).resolve(strict=False)
        if not _is_within(self.certified_dir, dest):
            raise OntologyValidationError("认证目标路径越界")
        dest.parent.mkdir(parents=True, exist_ok=True)

        dumped = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120)
        dest.write_text(dumped, encoding="utf-8", newline="\n")
        src.unlink(missing_ok=True)

        cert_rel = f"certified/{dest.relative_to(self.certified_dir).as_posix()}"
        return dest, {
            "path": f"ontology/{cert_rel}",
            "certified_path": cert_rel,
            "status": "certified",
            "certified_at": doc["certified_at"],
            "schema_fingerprint": doc.get("schema_fingerprint"),
        }
