"""Tests for AST-based read-only SQL guard (CTE handling, dialect LIMIT, security blocks)."""

from dataagent.data.sql_guard import validate_readonly_sql, wrap_limit


def test_cte_is_allowed_and_excluded_from_tables():
    sql = """
    WITH overdue_loans AS (
        SELECT loan_id, customer_id, amount
        FROM loans
        WHERE status = '逾期'
    )
    SELECT c.name, SUM(o.amount) AS total_amt
    FROM overdue_loans o
    JOIN customers c ON o.customer_id = c.customer_id
    GROUP BY c.name
    """
    res = validate_readonly_sql(sql, dialect="duckdb")
    assert res.ok, res.error
    assert set(res.tables) == {"loans", "customers"}
    assert "overdue_loans" not in res.tables


def test_string_literal_with_into_or_read_csv_is_not_false_positive():
    sql = "SELECT * FROM loans WHERE remark = 'copy into read_csv file'"
    res = validate_readonly_sql(sql, dialect="duckdb")
    assert res.ok, res.error
    assert res.tables == ["loans"]


def test_metadata_queries_allowed():
    assert validate_readonly_sql("SHOW TABLES").is_metadata_query is True
    assert validate_readonly_sql("DESCRIBE loans").ok is True
    assert validate_readonly_sql("DESC customers").ok is True


def test_forbidden_statements_and_functions_blocked():
    bad_queries = [
        "DELETE FROM loans",
        "DROP TABLE loans",
        "INSERT INTO loans VALUES (1)",
        "COPY loans TO '/tmp/out.csv'",
        "ATTACH '/tmp/a.db' AS x",
        "PRAGMA database_list",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_ndjson_auto('/tmp/x.json')",
        "SELECT current_setting('access_mode')",
        "SELECT * FROM loans; DROP TABLE loans",
        "SELECT * INTO new_tbl FROM loans",
    ]
    for q in bad_queries:
        res = validate_readonly_sql(q, dialect="duckdb")
        assert not res.ok, f"Should block: {q}"


def test_wrap_limit_respects_dialect():
    hive_sql = "SELECT `贷款金额` FROM `loans`"
    wrapped = wrap_limit(hive_sql, max_rows=50, dialect="hive")
    assert "`loans`" in wrapped
    assert "LIMIT 50" in wrapped

    already_small = "SELECT * FROM loans LIMIT 5"
    assert wrap_limit(already_small, max_rows=100, dialect="duckdb") == already_small


def test_replace_scalar_function_and_information_schema_allowed():
    r1 = validate_readonly_sql("SELECT CAST(REPLACE(Fires, ',', '') AS BIGINT) FROM nifc_wildfires")
    assert r1.ok, r1.error
    assert r1.tables == ["nifc_wildfires"]

    # Statement-level REPLACE INTO must still be blocked
    r_bad = validate_readonly_sql("REPLACE INTO nifc_wildfires VALUES (2025, '1', '1')")
    assert not r_bad.ok

    # information_schema metadata query must be recognized as metadata
    r_info = validate_readonly_sql(
        "SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema = 'main'"
    )
    assert r_info.ok, r_info.error
    assert r_info.is_metadata_query is True
