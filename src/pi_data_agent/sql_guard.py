"""Read-only SQL validation for DuckDB / Impala queries."""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp


FORBIDDEN_FUNCTION_NAMES = {
    "copy",
    "export",
    "import",
    "install",
    "load",
    "unload",
    "read_csv",
    "read_csv_auto",
    "read_parquet",
    "read_json",
    "read_json_auto",
    "read_text",
    "read_blob",
    "read_xlsx",
    "write_csv",
    "write_parquet",
    "write_json",
    "pragma_database_list",
    "pragma",
    "attach",
    "detach",
    "checkpoint",
    "force_checkpoint",
    "glob",
    "query_table",
    "sqlite_scan",
    "sqlite_attach",
}

FORBIDDEN_KEYWORDS = re.compile(
    r"(?is)\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|attach|detach|pragma|call|execute|merge|replace|vacuum|export|import|install|load|checkpoint)\b"
)


@dataclass
class GuardResult:
    ok: bool
    sql: str
    error: str | None = None
    tables: list[str] | None = None


def _normalize(sql: str) -> str:
    return sql.strip().rstrip(";").strip()


def _function_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return (node.name or "").lower()
    if isinstance(node, exp.Func):
        name = (node.sql_name() or node.__class__.__name__).lower()
        return name.split(".")[-1]
    return ""


def validate_readonly_sql(sql: str, dialect: str = "duckdb") -> GuardResult:
    """Allow only SELECT / WITH...SELECT. Reject DML/DDL and dangerous functions."""
    text = _normalize(sql)
    if not text:
        return GuardResult(False, text, "SQL is empty")

    if re.search(r";\s*\S", text):
        return GuardResult(False, text, "Multiple SQL statements are not allowed")

    # Keyword precheck catches PRAGMA/ATTACH even when sqlglot parses oddly
    if FORBIDDEN_KEYWORDS.search(text):
        # Allow SELECT ... FROM table where column names contain words? rare.
        # Still require AST check; keyword hit is soft unless clearly statement-level.
        head = re.match(r"(?is)^\s*([a-z_]+)", text)
        if head and head.group(1).lower() in {
            "insert", "update", "delete", "drop", "alter", "create", "truncate",
            "copy", "attach", "detach", "pragma", "call", "execute", "grant", "revoke",
            "vacuum", "export", "import", "install", "load", "checkpoint", "merge", "replace",
        }:
            return GuardResult(False, text, "Forbidden statement: " + head.group(1).lower())

    try:
        trees = sqlglot.parse(text, read=dialect)
    except Exception:
        try:
            trees = sqlglot.parse(text)
        except Exception as e2:  # noqa: BLE001
            return GuardResult(False, text, "SQL parse error: " + str(e2))

    if not trees or trees[0] is None:
        return GuardResult(False, text, "SQL parse produced empty tree")
    if len(trees) != 1:
        return GuardResult(False, text, "Multiple SQL statements are not allowed")

    tree = trees[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return GuardResult(False, text, "Only SELECT queries are allowed, got " + type(tree).__name__)

    forbidden_types = (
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
        exp.Replace,
    )
    # Copy may exist depending on sqlglot version
    if hasattr(exp, 'Copy'):
        forbidden_types = forbidden_types + (exp.Copy,)
    if hasattr(exp, 'Pragma'):
        forbidden_types = forbidden_types + (exp.Pragma,)

    for node in tree.walk():
        if isinstance(node, forbidden_types):
            return GuardResult(False, text, "Forbidden statement node: " + type(node).__name__)
        fname = _function_name(node)
        if fname in FORBIDDEN_FUNCTION_NAMES:
            return GuardResult(False, text, "Forbidden function: " + fname)
        # Table-valued read_* appearing as Table
        if isinstance(node, exp.Table):
            tname = (node.name or "").lower()
            if tname in FORBIDDEN_FUNCTION_NAMES or tname.startswith('read_'):
                return GuardResult(False, text, "Forbidden table function: " + tname)

    sql_lower = " " + text.lower() + " "
    for bad in (" into ", " for update", " for share"):
        if bad in sql_lower:
            return GuardResult(False, text, "Forbidden clause: " + bad.strip())

    tables: list[str] = []
    for t in tree.find_all(exp.Table):
        if t.name:
            tables.append(t.name)

    return GuardResult(True, text, None, tables=tables)


def wrap_limit(sql: str, max_rows: int, dialect: str = "duckdb") -> str:
    """Ensure a LIMIT exists at the outer level (best-effort)."""
    text = _normalize(sql)
    try:
        tree = sqlglot.parse_one(text, read=dialect)
    except Exception:  # noqa: BLE001
        return "SELECT * FROM (" + text + ") AS _q LIMIT " + str(max_rows)

    if isinstance(tree, exp.Select) and tree.args.get("limit") is None:
        tree = tree.limit(max_rows)
        return tree.sql(dialect=dialect)
    return "SELECT * FROM (" + text + ") AS _q LIMIT " + str(max_rows)
