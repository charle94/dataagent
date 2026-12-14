"""OntologyIndex & WorkingStateProjector: lightweight in-memory index, precedence arbitration, and drift detection."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class OntologyEntry:
    kind: str  # "table" | "metric"
    status: str  # "certified" | "draft"
    name: str
    rel_path: str
    description: str = ""
    synonyms: list[str] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=dict)
    tables: list[str] = field(default_factory=list)
    formula_hint: str = ""
    object_kind: str = ""
    aggregability: str = ""
    population: str = ""
    invariants: list[str] = field(default_factory=list)
    lessons: list[str] = field(default_factory=list)
    relationships: list[Any] = field(default_factory=list)
    certified_at: str = ""
    schema_fingerprint: str = ""

    @property
    def badge(self) -> str:
        return "[CERTIFIED]" if self.status == "certified" else "[DRAFT]"


@dataclass
class DriftReport:
    table: str
    status: str
    added_columns: list[str] = field(default_factory=list)
    missing_columns: list[str] = field(default_factory=list)

    def format_line(self) -> str:
        parts: list[str] = []
        if self.added_columns:
            parts.append(f"新增列: {', '.join(self.added_columns[:8])}")
        if self.missing_columns:
            parts.append(f"缺失列: {', '.join(self.missing_columns[:8])}")
        return f"[Schema Drift] 表 `{self.table}`（{self.status} 本体）与物理表结构不一致（{'；'.join(parts)}），请以最新 DESCRIBE 为准并按需复审本体"


def _dir_mtime_sig(dirs: list[Path]) -> tuple[tuple[str, float], ...]:
    sig: list[tuple[str, float]] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.y*ml")):
            if p.is_file():
                try:
                    sig.append((p.as_posix(), p.stat().st_mtime))
                except OSError:
                    pass
    return tuple(sig)


def _parse_entry(path: Path, rel_path: str, default_status: str) -> OntologyEntry | None:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None

    raw_status = str(doc.get("status") or default_status).strip().lower()
    status = "certified" if raw_status in {"certified", "reviewed"} or default_status == "certified" else "draft"

    if doc.get("table"):
        kind = "table"
        name = str(doc["table"]).strip()
    elif doc.get("metric"):
        kind = "metric"
        name = str(doc["metric"]).strip()
    else:
        return None

    cols_raw = doc.get("columns")
    columns: dict[str, str] = {}
    if isinstance(cols_raw, dict):
        columns = {str(k).strip(): str(v).strip() for k, v in cols_raw.items() if str(k).strip()}

    synonyms = [str(x).strip() for x in (doc.get("synonyms") or []) if str(x).strip()] if isinstance(doc.get("synonyms"), list) else []
    for extra_alias in (doc.get("metric_alias") or [] if isinstance(doc.get("metric_alias"), list) else []):
        s = str(extra_alias).strip()
        if s and s not in synonyms:
            synonyms.append(s)
    name_cn = str(doc.get("name_cn") or "").strip()
    if name_cn and name_cn not in synonyms:
        synonyms.append(name_cn)
    tables = [str(x).strip() for x in (doc.get("tables") or []) if str(x).strip()] if isinstance(doc.get("tables"), list) else []
    invariants: list[str] = []
    for inv in (doc.get("invariants") or [] if isinstance(doc.get("invariants"), list) else []):
        if isinstance(inv, dict):
            itype = str(inv.get("type") or "").strip().lower()
            rule = str(inv.get("rule") or "").strip()
            if rule:
                invariants.append(f"[{itype}] {rule}" if itype else rule)
        elif str(inv).strip():
            invariants.append(str(inv).strip())
    lessons = [str(x).strip() for x in (doc.get("lessons") or []) if str(x).strip()] if isinstance(doc.get("lessons"), list) else []
    relationships = doc.get("relationships") if isinstance(doc.get("relationships"), list) else []
    pop_raw = doc.get("population")
    if isinstance(pop_raw, list):
        population = "; ".join(str(x).strip() for x in pop_raw if str(x).strip())
    else:
        population = str(pop_raw or "").strip()

    return OntologyEntry(
        kind=kind,
        status=status,
        name=name,
        rel_path=rel_path,
        description=str(doc.get("description") or doc.get("concept") or "").strip(),
        synonyms=synonyms,
        columns=columns,
        tables=tables,
        formula_hint=str(doc.get("formula_hint") or "").strip(),
        object_kind=str(doc.get("object_kind") or "").strip(),
        aggregability=str(doc.get("aggregability") or "").strip(),
        population=population,
        invariants=invariants,
        lessons=lessons,
        relationships=relationships,
        certified_at=str(doc.get("certified_at") or "").strip(),
        schema_fingerprint=str(doc.get("schema_fingerprint") or "").strip(),
    )


class OntologyIndex:
    """Lazy mtime-cached in-memory ontology index with certified > draft precedence."""

    def __init__(self, ontology_root: Path):
        self.root = ontology_root.resolve()
        self.certified_dir = self.root / "certified"
        self.drafts_dir = self.root / "drafts"
        self._mtime_sig: tuple[tuple[str, float], ...] | None = None
        self._tables: dict[str, OntologyEntry] = {}
        self._metrics: dict[str, OntologyEntry] = {}

    def refresh_if_needed(self) -> None:
        sig = _dir_mtime_sig([self.certified_dir, self.drafts_dir])
        if sig == self._mtime_sig:
            return
        self._mtime_sig = sig
        tables: dict[str, OntologyEntry] = {}
        metrics: dict[str, OntologyEntry] = {}

        # Load drafts first, then certified overrides drafts (strict precedence: certified > draft)
        for folder, default_status in ((self.drafts_dir, "draft"), (self.certified_dir, "certified")):
            if not folder.is_dir():
                continue
            for p in sorted(folder.rglob("*.y*ml")):
                if not p.is_file():
                    continue
                rel = f"ontology/{folder.name}/{p.relative_to(folder).as_posix()}"
                entry = _parse_entry(p, rel, default_status)
                if entry is None:
                    continue
                key = entry.name.lower()
                if entry.kind == "table":
                    tables[key] = entry
                else:
                    metrics[key] = entry

        self._tables = tables
        self._metrics = metrics

    def get_table(self, table_name: str) -> OntologyEntry | None:
        self.refresh_if_needed()
        return self._tables.get(table_name.strip().lower())

    def all_tables(self) -> list[OntologyEntry]:
        self.refresh_if_needed()
        return list(self._tables.values())

    def all_metrics(self) -> list[OntologyEntry]:
        self.refresh_if_needed()
        return list(self._metrics.values())

    def match_query(
        self,
        user_query: str,
        inspected_tables: set[str],
        max_metrics: int = 3,
    ) -> tuple[list[OntologyEntry], list[OntologyEntry]]:
        """Recall relevant table & metric entries by inspected tables, name, or synonym match."""
        self.refresh_if_needed()
        q_low = (user_query or "").lower()
        insp_low = {t.lower() for t in inspected_tables}

        matched_tables: list[OntologyEntry] = []
        seen_t: set[str] = set()
        for key, entry in self._tables.items():
            hit = key in insp_low or (q_low and (key in q_low or any(len(s) >= 2 and s.lower() in q_low for s in entry.synonyms)))
            if hit and key not in seen_t:
                seen_t.add(key)
                matched_tables.append(entry)
        # Sort certified first
        matched_tables.sort(key=lambda e: (0 if e.status == "certified" else 1, e.name.lower()))

        scored_metrics: list[tuple[int, OntologyEntry]] = []
        for key, entry in self._metrics.items():
            score = 0
            if q_low:
                if key in q_low:
                    score += 5
                for syn in entry.synonyms:
                    if len(syn) >= 2 and syn.lower() in q_low:
                        score += 4
                # Also match tokens of metric name split by _ or space
                for tok in re.split(r"[_\-\s]+", key):
                    if len(tok) >= 2 and tok in q_low:
                        score += 2
            if insp_low and any(t.lower() in insp_low for t in entry.tables):
                score += 2
            if score > 0:
                if entry.status == "certified":
                    score += 3
                scored_metrics.append((score, entry))

        scored_metrics.sort(key=lambda x: (-x[0], x[1].name.lower()))
        matched_metrics = [e for _, e in scored_metrics[:max_metrics]]
        return matched_tables, matched_metrics

    def detect_drift(self, table_name: str, physical_columns: list[str]) -> DriftReport | None:
        """Compare physical columns (L0) against ontology columns (L1/L2) to surface schema drift."""
        entry = self.get_table(table_name)
        if entry is None or not entry.columns or not physical_columns:
            return None
        phys_map = {c.strip().lower(): c.strip() for c in physical_columns if c.strip()}
        onto_map = {c.strip().lower(): c.strip() for c in entry.columns.keys() if c.strip()}
        added = [phys_map[k] for k in phys_map if k not in onto_map]
        missing = [onto_map[k] for k in onto_map if k not in phys_map]
        if not added and not missing:
            return None
        return DriftReport(
            table=entry.name,
            status=entry.status,
            added_columns=added,
            missing_columns=missing,
        )

    def coverage_stats(self, known_tables: set[str]) -> dict[str, Any]:
        self.refresh_if_needed()
        known_low = {t.lower() for t in known_tables}
        cert_tables = [e.name for k, e in self._tables.items() if e.status == "certified" and (not known_low or k in known_low)]
        draft_tables = [e.name for k, e in self._tables.items() if e.status == "draft" and (not known_low or k in known_low)]
        cert_metrics = [e.name for e in self._metrics.values() if e.status == "certified"]
        draft_metrics = [e.name for e in self._metrics.values() if e.status == "draft"]
        total = len(known_low)
        pct = round((len(cert_tables) / total) * 100.0, 1) if total > 0 else 0.0
        return {
            "certified_tables": len(cert_tables),
            "draft_tables": len(draft_tables),
            "certified_metrics": len(cert_metrics),
            "draft_metrics": len(draft_metrics),
            "total_tables": total,
            "certified_coverage_pct": pct,
        }


def project_ontology_context(
    index: OntologyIndex,
    user_query: str,
    inspected_tables: set[str],
    physical_columns_by_table: dict[str, list[str]],
    max_chars: int = 2400,
) -> tuple[list[str], int]:
    """Project budget-capped [CERTIFIED]/[DRAFT] semantics, lessons, and [Schema Drift] into <working_state>."""
    matched_tables, matched_metrics = index.match_query(user_query, inspected_tables, max_metrics=3)
    lines: list[str] = []
    certified_hits = 0
    used_chars = 0

    def _add(line: str) -> bool:
        nonlocal used_chars
        if used_chars + len(line) + 1 > max_chars:
            return False
        lines.append(line)
        used_chars += len(line) + 1
        return True

    # 1) Matched metrics (certified first)
    for m in matched_metrics:
        if m.status == "certified":
            certified_hits += 1
        desc = m.description[:140] if m.description else ""
        tbls = ", ".join(m.tables[:5])
        agg_tag = f", {m.aggregability}" if m.aggregability else ""
        head = f"- {m.badge} 指标 `{m.name}`（表: {tbls}{agg_tag}）: {desc}"
        if not _add(head):
            break
        if m.population:
            _add(f"  - 母体: {m.population[:140]}")
        if m.formula_hint:
            flat_sql = " ".join(m.formula_hint.split())[:260]
            _add(f"  - 口径参考: `{flat_sql}`")
        for rule in (m.invariants or m.lessons)[:3]:
            _add(f"  - 公理: {rule[:160]}")

    # 2) Matched tables (certified first) + Schema Drift alerts
    for t in matched_tables[:5]:
        if t.status == "certified":
            certified_hits += 1
        note = "（已认证，勿覆写）" if t.status == "certified" else ""
        kind_tag = f"[{t.object_kind}] " if t.object_kind else ""
        head = f"- {t.badge} 表 `{t.name}`{note}: {kind_tag}{t.description[:120]}"
        if not _add(head):
            break
        for rule in (t.invariants or t.lessons)[:3]:
            if not _add(f"  - 公理: {rule[:160]}"):
                break
        phys_cols = physical_columns_by_table.get(t.name.lower())
        if phys_cols:
            drift = index.detect_drift(t.name, phys_cols)
            if drift is not None:
                _add(f"  - {drift.format_line()}")

    return lines, certified_hits
