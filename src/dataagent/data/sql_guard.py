"""AST-based read-only SQL guard with proper CTE handling and dialect-aware LIMIT."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

FORBIDDEN_FUNCTIONS = {
    "copy",
    "export",
    "import",
    "install",
    "load",
    "unload",
    "read_csv",
    "read_csv_auto",
    "read_csv_objects",
    "read_parquet",
    "read_json",
    "read_json_auto",
    "read_ndjson",
    "read_ndjson_auto",
    "read_text",
    "read_blob",
    "read_xlsx",
    "write_csv",
    "write_parquet",
    "write_json",
    "pragma",
    "pragma_database_list",
    "duckdb_settings",
    "duckdb_secrets",
    "current_setting",
    "set_config",
    "getenv",
    "attach",
    "detach",
    "checkpoint",
    "force_checkpoint",
    "glob",
    "query_table",
    "sqlite_scan",
    "sqlite_attach",
}

ALLOWED_METADATA_PREFIXES = (
    "show tables",
    "show databases",
    "show partitions ",
    "show table stats ",
    "show create table ",
    "describe ",
    "desc ",
)

FORBIDDEN_HEADS = {
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "truncate",
    "copy",
    "attach",
    "detach",
    "pragma",
    "call",
    "execute",
    "grant",
    "revoke",
    "vacuum",
    "export",
    "import",
    "install",
    "load",
    "checkpoint",
    "merge",
    "replace",
    "set",
    "use",
}


@dataclass
class GuardResult:
    ok: bool
    sql: str
    error: str | None = None
    tables: list[str] = field(default_factory=list)
    is_metadata_query: bool = False


def _normalize(sql: str) -> str:
    return (sql or "").strip().rstrip(";").strip()


def _func_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return (node.name or "").lower()
    if isinstance(node, exp.Func):
        name = (node.sql_name() or node.__class__.__name__).lower()
        return name.split(".")[-1]
    return ""


def validate_readonly_sql(sql: str, dialect: str = "duckdb") -> GuardResult:
    """Validate that SQL is a single read-only SELECT/WITH or safe metadata query."""
    text = _normalize(sql)
    if not text:
        return GuardResult(False, text, "SQL 不能为空")

    low = text.lower()
    # Allow simple metadata inspection queries (SHOW TABLES / SHOW PARTITIONS / DESCRIBE table)
    if any(low == p.strip() or low.startswith(p) for p in ALLOWED_METADATA_PREFIXES):
        if ";" in text:
            return GuardResult(False, text, "不允许执行多条 SQL 语句")
        if re.search(r"(?i)\b(into|outfile|dumpfile|copy)\b", text):
            return GuardResult(False, text, "元数据查询中包含非法关键字")
        if dialect == "hive" and low.startswith("show tables") and not re.search(r"(?i)\bshow\s+tables\s+in\s+", text):
            return GuardResult(
                False,
                text,
                "Impala 禁止无库名的 SHOW TABLES（易触发 default 库权限报错）。"
                "请改用 `SHOW TABLES IN <数据库名>`（如 dws/dwd/dim），或先用 `rg` 搜索 history/ 与 ontology/。",
            )
        return GuardResult(True, text, is_metadata_query=True)

    head_m = re.match(r"(?is)^\s*([a-z_]+)", text)
    if head_m and head_m.group(1).lower() in FORBIDDEN_HEADS:
        return GuardResult(False, text, f"禁止执行写操作或危险语句: {head_m.group(1).lower()}")

    try:
        trees = sqlglot.parse(text, read=dialect)
    except Exception:
        try:
            trees = sqlglot.parse(text)
        except Exception as e2:
            return GuardResult(False, text, f"SQL 语法解析失败: {e2}")

    if not trees or trees[0] is None:
        return GuardResult(False, text, "SQL 解析结果为空")
    if len(trees) != 1:
        return GuardResult(False, text, "不允许一次执行多条 SQL 语句")

    tree = trees[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return GuardResult(False, text, f"仅允许只读 SELECT / WITH 查询，当前为 {type(tree).__name__}")

    # Reject SELECT ... INTO ... / FOR UPDATE / FOR SHARE via AST (no false positives on string literals!)
    if tree.args.get("into") is not None:
        return GuardResult(False, text, "禁止使用 SELECT INTO 语句")
    if tree.args.get("locks"):
        return GuardResult(False, text, "禁止使用 FOR UPDATE / FOR SHARE 锁表子句")

    forbidden_nodes: tuple[type[exp.Expression], ...] = (
        exp.Insert,
        exp.Update,
        exp.Delete,
        exp.Create,
        exp.Drop,
        exp.Alter,
        exp.Command,
        exp.TruncateTable,
        exp.Grant,
        exp.Merge,
        exp.Into,
    )
    for opt in ("Copy", "Pragma", "Lock"):
        cls = getattr(exp, opt, None)
        if cls is not None:
            forbidden_nodes = forbidden_nodes + (cls,)

    for node in tree.walk():
        if isinstance(node, forbidden_nodes):
            return GuardResult(False, text, f"禁止包含危险 AST 节点: {type(node).__name__}")
        fname = _func_name(node)
        if fname in FORBIDDEN_FUNCTIONS or fname.startswith("read_") or fname.startswith("write_"):
            return GuardResult(False, text, f"禁止调用危险函数: {fname}")
        if isinstance(node, exp.Table):
            tname = (node.name or "").lower()
            if tname in FORBIDDEN_FUNCTIONS or tname.startswith("read_") or tname.startswith("write_"):
                return GuardResult(False, text, f"禁止调用表函数: {tname}")

    # Collect physical table names while EXCLUDING CTE aliases!
    cte_names = {
        (cte.alias_or_name or "").lower()
        for cte in tree.find_all(exp.CTE)
        if cte.alias_or_name
    }
    tables: list[str] = []
    seen: set[str] = set()
    all_info_schema = True
    has_any_table = False
    for tbl in tree.find_all(exp.Table):
        name = tbl.name
        if not name:
            continue
        low_name = name.lower()
        if low_name in cte_names:
            continue
        has_any_table = True
        if (tbl.db or "").lower() != "information_schema":
            all_info_schema = False
        if low_name in seen:
            continue
        seen.add(low_name)
        tables.append(name)

    has_describe_subquery = bool(list(tree.find_all(exp.Describe))) if hasattr(exp, "Describe") else False
    is_meta = (has_any_table and all_info_schema) or (
        has_describe_subquery and re.search(r"(?i)\bfrom\s*\(\s*(?:describe|desc)\b", text) is not None
    )
    return GuardResult(True, text, tables=tables, is_metadata_query=is_meta)


def wrap_limit(sql: str, max_rows: int, dialect: str = "duckdb") -> str:
    """Attach an outer LIMIT in the target dialect without corrupting CTEs or existing smaller limits."""
    text = _normalize(sql)
    try:
        tree = sqlglot.parse_one(text, read=dialect)
    except Exception:
        return f"SELECT * FROM ({text}) AS _q LIMIT {max_rows}"

    if isinstance(tree, exp.Select):
        existing = tree.args.get("limit")
        if existing is None:
            return tree.limit(max_rows).sql(dialect=dialect)
        # Check if existing literal limit is already <= max_rows
        lim_expr = existing.args.get("expression")
        if isinstance(lim_expr, exp.Literal) and lim_expr.is_int:
            if int(lim_expr.this) <= max_rows:
                return text
        return f"SELECT * FROM ({text}) AS _q LIMIT {max_rows}"

    return f"SELECT * FROM ({text}) AS _q LIMIT {max_rows}"


def detect_join_fanout_risk(
    sql: str,
    dialect: str,
    profile_cache: object | None,
) -> tuple[str, str, float] | None:
    """NVIDIA-inspired JOIN fanout guard: flag aggregation over a single-column JOIN
    whose join key is proven non-unique (distinct_ratio < 0.95) in cached table profiles."""
    if profile_cache is None or not hasattr(profile_cache, "get"):
        return None
    text = _normalize(sql)
    if not text:
        return None
    try:
        tree = sqlglot.parse_one(text, read=dialect)
    except Exception:
        try:
            tree = sqlglot.parse_one(text)
        except Exception:
            return None

    # Only check queries with non-distinct aggregations (SUM / AVG / COUNT without DISTINCT)
    has_agg = False
    for node in tree.walk():
        if isinstance(node, (exp.Sum, exp.Avg)):
            has_agg = True
            break
        if isinstance(node, exp.Count) and not isinstance(node.this, exp.Distinct):
            has_agg = True
            break
    if not has_agg:
        return None

    joins = list(tree.find_all(exp.Join))
    if not joins:
        return None

    # Build alias -> real table mapping (excluding CTE names)
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE) if cte.alias_or_name}
    alias_map: dict[str, str] = {}
    for tbl in tree.find_all(exp.Table):
        tname = (tbl.name or "").strip()
        if not tname or tname.lower() in cte_names:
            continue
        alias_map[tname.lower()] = tname
        if tbl.alias:
            alias_map[tbl.alias.lower()] = tname

    for j in joins:
        on_expr = j.args.get("on")
        if not isinstance(on_expr, exp.EQ):
            continue  # Only flag simple single-column equality joins
        left, right = on_expr.left, on_expr.right
        if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
            continue
        # Check the joined (right-hand) table first, then left
        joined_tbl_node = j.this
        joined_alias = ""
        if isinstance(joined_tbl_node, exp.Table):
            joined_alias = (joined_tbl_node.alias or joined_tbl_node.name or "").lower()
        for col_node in (right, left):
            tbl_ref = (col_node.table or "").lower()
            if not tbl_ref or tbl_ref not in alias_map:
                continue
            # Prefer checking the joined table side (or both if both are base tables)
            real_tbl = alias_map[tbl_ref]
            if joined_alias and tbl_ref != joined_alias:
                continue
            prof = profile_cache.get(real_tbl)
            if prof is None or not getattr(prof, "distinct_ratios", None):
                continue
            col_name = (col_node.name or "").strip()
            ratio = None
            for k, v in prof.distinct_ratios.items():
                if k.lower() == col_name.lower():
                    ratio = float(v)
                    break
            if ratio is not None and ratio < 0.95:
                return (real_tbl, col_name, ratio)
    return None
