"""Tests for DuckDB connector isolation/timeout and Impala Kerberos file authentication."""

from pathlib import Path

import pytest

from dataagent.data.duckdb_conn import DuckDBConnector
from dataagent.data.impala_conn import KerberosFiles, build_kerberos_jvm_args, render_jaas_content

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "examples" / "sample_data"


def test_duckdb_loads_sample_files_and_blocks_external_access():
    conn = DuckDBConnector(paths=[str(SAMPLE_DIR)], read_only=False)
    try:
        tables = set(conn.list_table_names())
        assert {"customers", "loans", "payments"}.issubset(tables)
        res = conn.execute("SELECT COUNT(*) FROM loans")
        assert res.error is None
        assert res.rows[0][0] == 10

        # Engine-level external access must be strictly disabled
        bad = conn.execute(f"SELECT * FROM read_csv('{SAMPLE_DIR / 'loans.csv'}')")
        assert bad.error is not None
    finally:
        conn.close()


def test_duckdb_timeout_interrupts_heavy_query():
    conn = DuckDBConnector(paths=[], read_only=False)
    try:
        # Cross join large ranges to force a slow query, interrupt at 0.1s
        res = conn.execute(
            "SELECT COUNT(*) FROM range(100000) a, range(100000) b",
            max_rows=10,
            timeout_seconds=0.1,
        )
        assert res.error is not None
        assert "超时" in res.error or "Interrupt" in res.error
    finally:
        conn.close()


def test_impala_kerberos_file_auth_generates_jaas_and_jvm_args(tmp_path: Path):
    krb5 = tmp_path / "krb5.conf"
    keytab = tmp_path / "alice.keytab"
    krb5.write_text("[libdefaults]\n default_realm = CORP.LOCAL\n", encoding="utf-8")
    keytab.write_bytes(b"fake-keytab-bytes")

    krb = KerberosFiles(
        krb5_conf=krb5,
        keytab=keytab,
        principal="alice@CORP.LOCAL",
    )
    args, generated = build_kerberos_jvm_args(krb, runtime_dir=tmp_path / "rt")
    assert generated is None  # persisted under runtime_dir
    jaas_file = tmp_path / "rt" / "impala_jaas.conf"
    assert jaas_file.exists()

    jaas_text = jaas_file.read_text(encoding="utf-8")
    assert 'principal="alice@CORP.LOCAL"' in jaas_text
    assert "useKeyTab=true" in jaas_text
    assert "\\" not in jaas_text  # forward slashes for Windows Java JAAS safety
    assert "com.sun.security.jgss.initiate" in jaas_text
    assert any(a.startswith("-Djava.security.krb5.conf=") for a in args)
    assert any(a.startswith("-Djava.security.auth.login.config=") for a in args)
    assert "-Djavax.security.auth.useSubjectCredsOnly=false" in args


def test_impala_kerberos_missing_files_raise(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        build_kerberos_jvm_args(KerberosFiles(krb5_conf=tmp_path / "missing.conf"))

    kt = tmp_path / "u.keytab"
    kt.write_bytes(b"x")
    with pytest.raises(ValueError):
        build_kerberos_jvm_args(KerberosFiles(keytab=kt, principal=None))


def test_duckdb_handles_tsv_in_csv_and_non_utf8_csv(tmp_path: Path):
    tsv_as_csv = tmp_path / "nifc_sample.csv"
    tsv_as_csv.write_text("Year\tFires\tAcres\n2024\t64,897\t8,924,884\n2023\t56,580\t2,693,910\n", encoding="utf-8")

    latin1_csv = tmp_path / "desc_latin1.csv"
    latin1_csv.write_bytes("col,desc\nwind,Speed in mph \xb0F\n".encode("latin-1"))

    conn = DuckDBConnector(paths=[str(tmp_path)])
    try:
        cols = [r[0] for r in conn.execute("DESCRIBE nifc_sample").rows]
        assert cols == ["Year", "Fires", "Acres"]
        rows = conn.execute("SELECT Year, Fires FROM nifc_sample ORDER BY Year DESC").rows
        assert rows[0] == [2024, "64,897"]
        desc_rows = conn.execute("SELECT col FROM desc_latin1").rows
        assert desc_rows == [["wind"]]
    finally:
        conn.close()
