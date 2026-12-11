"""Deterministic Join Graph: history SQL AST extraction + sample value overlap + dictionary linking."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
import yaml

from .profile_cache import TableProfile

_DICT_SUFFIXES = ("_dict", "_descrip", "_description", "_variabledescrip", "_meta", "_metadata", "_lookup", "_code", "_codes")
_MD_SQL_BLOCK_RE = re.compile(r"```(?:sql|hive|impala|hql)?\s*\n(.*?)```", re.IGNORECASE | re.DOTALL)
_TRIVIAL_VALS = {"0", "1", "2", "true", "false", "yes", "no", "na", "n/a", "null", "none", "other", "unknown", "total"}


@dataclass
class JoinEdge:
    left_table: str
    left_col: str
    right_table: str
    right_col: str
    on_expr: str
    source: str
    kind: str = "history_sql"  # history_sql | sample_overlap

    def involves(self, tables_lower: set[str]) -> bool:
        return self.left_table.lower() in tables_lower or self.right_table.lower() in tables_lower

    def format_line(self) -> str:
        if self.kind == "history_sql":
            return f"[历史SQL] {self.left_table}.{self.left_col} = {self.right_table}.{self.right_col} (ON: {self.on_expr}; 来源: {self.source})"
        return f"[值域命中] {self.left_table}.{self.left_col} ≈ {self.right_table}.{self.right_col} ({self.on_expr})"


def _extract_sql_snippets(path: Path) -> list[str]:
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    if path.suffix.lower() == ".md":
        return [m.group(1).strip() for m in _MD_SQL_BLOCK_RE.finditer(raw) if m.group(1).strip()]
    return [raw]


def _resolve_col_table(
    col: exp.Column, alias_map: dict[str, str]
) -> tuple[str | None, str | None]:
    cname = col.name
    if not cname:
        return None, None
    tbl_ref = (col.table or "").lower()
    if tbl_ref and tbl_ref in alias_map:
        return alias_map[tbl_ref], cname
    return None, None


def _parse_joins_from_sql(sql_text: str, source_rel: str, dialect: str = "hive") -> list[JoinEdge]:
    edges: list[JoinEdge] = []
    try:
        trees = sqlglot.parse(sql_text, read=dialect)
    except Exception:
        try:
            trees = sqlglot.parse(sql_text)
        except Exception:
            return edges

    for tree in trees:
        if tree is None:
            continue
        cte_names = {
            (c.alias_or_name or "").lower()
            for c in tree.find_all(exp.CTE)
            if c.alias_or_name
        }
        # Build alias -> physical table map across the statement
        alias_map: dict[str, str] = {}
        for tbl in tree.find_all(exp.Table):
            tname = tbl.name
            if not tname or tname.lower() in cte_names:
                continue
            alias_map[tname.lower()] = tname
            if tbl.alias:
                alias_map[tbl.alias.lower()] = tname

        for join_node in tree.find_all(exp.Join):
            on_node = join_node.args.get("on")
            using_node = join_node.args.get("using")
            if on_node is not None:
                for eq in on_node.find_all(exp.EQ):
                    l_cols = list(eq.left.find_all(exp.Column))
                    r_cols = list(eq.right.find_all(exp.Column))
                    if len(l_cols) == 1 and len(r_cols) == 1:
                        lt, lc = _resolve_col_table(l_cols[0], alias_map)
                        rt, rc = _resolve_col_table(r_cols[0], alias_map)
                        if lt and rt and lt.lower() != rt.lower():
                            on_sql = eq.sql(dialect=dialect)[:120]
                            edges.append(
                                JoinEdge(
                                    left_table=lt,
                                    left_col=lc or "",
                                    right_table=rt,
                                    right_col=rc or "",
                                    on_expr=on_sql,
                                    source=source_rel,
                                    kind="history_sql",
                                )
                            )
            elif using_node:
                # JOIN right_tbl USING (col)
                right_tbl_node = join_node.this
                if isinstance(right_tbl_node, exp.Table) and right_tbl_node.name:
                    rt = right_tbl_node.name
                    # Best-effort pair with first other physical table in same SELECT
                    parent_sel = join_node.find_ancestor(exp.Select)
                    if parent_sel is not None:
                        from_node = parent_sel.args.get("from")
                        if from_node and isinstance(from_node.this, exp.Table) and from_node.this.name:
                            lt = from_node.this.name
                            if lt.lower() != rt.lower() and lt.lower() not in cte_names and rt.lower() not in cte_names:
                                for ident in using_node:
                                    cname = ident.name
                                    if cname:
                                        edges.append(
                                            JoinEdge(
                                                left_table=lt,
                                                left_col=cname,
                                                right_table=rt,
                                                right_col=cname,
                                                on_expr=f"USING ({cname})",
                                                source=source_rel,
                                                kind="history_sql",
                                            )
                                        )
    return edges


def extract_history_joins(
    history_dir: Path | None,
    cache_dir: Path,
    dialect: str = "hive",
) -> list[JoinEdge]:
    """Deterministically parse history/ SQL files via sqlglot and cache to ontology/_cache/join_graph.yaml."""
    if history_dir is None or not history_dir.is_dir():
        return []

    sql_files = sorted(
        p for p in history_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in {".sql", ".hql", ".txt", ".md"} and not p.name.startswith(".")
    )
    if not sql_files:
        return []

    latest_mtime = max(p.stat().st_mtime for p in sql_files)
    cache_file = cache_dir / "join_graph.yaml"

    if cache_file.exists():
        try:
            data = yaml.safe_load(cache_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and float(data.get("history_mtime") or 0.0) >= latest_mtime:
                return [
                    JoinEdge(
                        left_table=str(e["left_table"]),
                        left_col=str(e["left_col"]),
                        right_table=str(e["right_table"]),
                        right_col=str(e["right_col"]),
                        on_expr=str(e["on_expr"]),
                        source=str(e["source"]),
                        kind="history_sql",
                    )
                    for e in (data.get("edges") or [])
                    if isinstance(e, dict)
                ]
        except Exception:
            pass

    all_edges: list[JoinEdge] = []
    seen_keys: set[tuple[str, str, str, str]] = set()
    for p in sql_files:
        rel = f"history/{p.relative_to(history_dir).as_posix()}"
        for snippet in _extract_sql_snippets(p):
            for edge in _parse_joins_from_sql(snippet, rel, dialect=dialect):
                pair = tuple(
                    sorted(
                        [
                            (edge.left_table.lower(), edge.left_col.lower()),
                            (edge.right_table.lower(), edge.right_col.lower()),
                        ]
                    )
                )
                key = (pair[0][0], pair[0][1], pair[1][0], pair[1][1])
                if key not in seen_keys:
                    seen_keys.add(key)
                    all_edges.append(edge)

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "status": "raw",
            "cached_at": round(time.time(), 2),
            "history_mtime": latest_mtime,
            "edges": [
                {
                    "left_table": e.left_table,
                    "left_col": e.left_col,
                    "right_table": e.right_table,
                    "right_col": e.right_col,
                    "on_expr": e.on_expr,
                    "source": e.source,
                }
                for e in all_edges
            ],
        }
        cache_file.write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
    except Exception:
        pass
    return all_edges


def _norm_id_token(raw: str) -> tuple[str, bool] | None:
    """Normalize a candidate ID value for overlap matching; returns (normalized, had_leading_zero)."""
    s = raw.strip()
    if not s or len(s) < 4:
        return None
    low = s.lower()
    if low in _TRIVIAL_VALS:
        return None
    # Skip obvious calendar years (1900-2099) or floats with decimals
    if "." in s or " " in s or "," in s or "$" in s:
        return None
    if s.isdigit():
        if len(s) == 4 and 1900 <= int(s) <= 2099:
            return None
        had_lz = len(s) > 1 and s.startswith("0")
        norm = s.lstrip("0")
        if len(norm) < 4:
            return None
        return norm, had_lz
    # Alphanumeric ID codes (e.g., US-CA-001, RAWS123)
    if re.match(r"^[a-zA-Z0-9_\-]{5,24}$", s) and any(ch.isdigit() for ch in s):
        return low, False
    return None


def discover_sample_joins(
    profiles: dict[str, TableProfile],
    target_tables_lower: set[str],
    max_edges: int = 6,
) -> list[JoinEdge]:
    """1ms in-memory normalized ID overlap across cached TableProfiles (zero extra DB queries)."""
    if not profiles or not target_tables_lower:
        return []

    # Build (table, col) -> (set of normalized tokens, any_leading_zero)
    col_tokens: list[tuple[str, str, set[str], bool]] = []
    for prof in profiles.values():
        pool = prof.sample_pool or prof.samples
        for col, vals in pool.items():
            norms: set[str] = set()
            has_lz = False
            for v in vals:
                parsed = _norm_id_token(v)
                if parsed is not None:
                    norms.add(parsed[0])
                    has_lz = has_lz or parsed[1]
            if norms:
                col_tokens.append((prof.table, col, norms, has_lz))

    edges: list[JoinEdge] = []
    seen: set[tuple[str, str, str, str]] = set()
    n = len(col_tokens)
    for i in range(n):
        t1, c1, s1, lz1 = col_tokens[i]
        for j in range(i + 1, n):
            t2, c2, s2, lz2 = col_tokens[j]
            if t1.lower() == t2.lower():
                continue
            if t1.lower() not in target_tables_lower and t2.lower() not in target_tables_lower:
                continue
            overlap = s1 & s2
            if not overlap:
                continue
            # Require >= 2 overlapping IDs, OR >= 1 overlapping ID of length >= 5 when column names look ID-like
            id_hint = any(k in (c1 + " " + c2).lower() for k in ("id", "station", "code", "key", "no", "num"))
            if len(overlap) >= 2 or (len(overlap) >= 1 and id_hint):
                key = (t1.lower(), c1.lower(), t2.lower(), c2.lower())
                if key in seen:
                    continue
                seen.add(key)
                note = f"样本交集 {len(overlap)} 个"
                if lz1 != lz2:
                    note += "；注意前导零对齐（如 LPAD/CAST）"
                edges.append(
                    JoinEdge(
                        left_table=t1,
                        left_col=c1,
                        right_table=t2,
                        right_col=c2,
                        on_expr=note,
                        source="sample_overlap",
                        kind="sample_overlap",
                    )
                )
                if len(edges) >= max_edges:
                    return edges
    return edges


def find_dictionary_tables(
    inspected_lower: set[str],
    all_known_tables: dict[str, str],
) -> list[tuple[str, str]]:
    """Find sibling dictionary/metadata tables sharing a prefix with inspected tables."""
    links: list[tuple[str, str]] = []
    for tbl_low in sorted(inspected_lower):
        if any(tbl_low.endswith(suf) for suf in _DICT_SUFFIXES):
            continue
        real_tbl = all_known_tables.get(tbl_low, tbl_low)
        for cand_low, cand_real in sorted(all_known_tables.items()):
            if cand_low == tbl_low:
                continue
            if cand_low.startswith(tbl_low + "_") and any(cand_low.endswith(suf) for suf in _DICT_SUFFIXES):
                links.append((real_tbl, cand_real))
    return links
