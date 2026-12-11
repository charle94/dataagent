import pytest
from pi_data_agent.sql_guard import validate_readonly_sql, wrap_limit


def test_select_ok():
    g = validate_readonly_sql('SELECT 1 AS x')
    assert g.ok


def test_with_select_ok():
    g = validate_readonly_sql('WITH a AS (SELECT 1 AS x) SELECT * FROM a')
    assert g.ok


@pytest.mark.parametrize('sql', [
    'DELETE FROM t',
    'UPDATE t SET a=1',
    'INSERT INTO t VALUES (1)',
    'DROP TABLE t',
    'CREATE TABLE t(a INT)',
    'ALTER TABLE t ADD COLUMN b INT',
    "COPY t TO 'x.csv'",
    "ATTACH 'foo.db' AS foo",
    'DETACH foo',
    'PRAGMA show_tables',
    "SELECT * FROM read_csv_auto('/etc/passwd')",
    "SELECT * FROM read_parquet('/tmp/x.parquet')",
    'SELECT 1; SELECT 2',
])
def test_reject_dangerous(sql):
    g = validate_readonly_sql(sql)
    assert not g.ok, sql


def test_wrap_limit():
    sql = wrap_limit('SELECT * FROM loans', 5)
    assert 'LIMIT' in sql.upper()
