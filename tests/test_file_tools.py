"""Tests for confined read_file / list_dir / write_file tools."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pi_data_agent.catalog.profile import Catalog
from pi_data_agent.config import ProjectConfig
from pi_data_agent.ontology.models import Ontology
from pi_data_agent.tools import file_tools
from pi_data_agent.tools.file_tools import READ_MAX_CHARS, WRITE_MAX_CHARS, list_dir, read_file, write_file
from pi_data_agent.tools.registry import ToolContext, build_tools


@pytest.fixture
def env(tmp_path: Path):
    proj = tmp_path / "proj"
    (proj / "data").mkdir(parents=True)
    (proj / "ontology").mkdir()
    (proj / "uploads").mkdir()
    (proj / "data" / "loans.csv").write_text("id,amt\n1,10\n2,20\n", encoding="utf-8")
    (proj / "data" / "loans.parquet").write_bytes(b"PAR1\x00\x00binary")
    (proj / "ontology" / "ontology.yaml").write_text("concepts: []\n", encoding="utf-8")
    (proj / "pi-data-agent.yaml").write_text("model: x\n", encoding="utf-8")
    (proj / ".env").write_text("DEEPSEEK_API_KEY=sk-abcdefghijklmnop\n", encoding="utf-8")
    (proj / "notes.txt").write_text("\n".join("line %d" % i for i in range(1, 1001)) + "\n", encoding="utf-8")
    (proj / "keys.json").write_text('{"api_key": "verysecretvalue", "x": 1}\n', encoding="utf-8")
    hist = tmp_path / "history"
    hist.mkdir()
    (hist / "逾期率口径.sql").write_text("-- 口径说明：逾期率 = 逾期笔数 / 总笔数\nSELECT 1;\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside content\n", encoding="utf-8")
    return proj, hist, outside


def test_allowed_reads(env):
    proj, hist, _ = env
    r = read_file("history:逾期率口径.sql", proj, hist)
    assert r["ok"] and "口径说明" in r["text"]
    r = read_file(str(hist / "逾期率口径.sql"), proj, hist)
    assert r["ok"]
    r = read_file("data/loans.csv", proj, hist)
    assert r["ok"] and "id,amt" in r["text"]
    r = read_file("ontology/ontology.yaml", proj, hist)
    assert r["ok"]


def test_read_offset_limit(env):
    proj, hist, _ = env
    r = read_file("notes.txt", proj, hist, offset=10, limit=5)
    assert r["ok"] and r["start"] == 10 and r["end"] == 14
    assert "line 10" in r["text"] and "line 14" in r["text"] and "line 15" not in r["text"]
    assert r["truncated"]


def test_read_size_cap(env):
    proj, hist, _ = env
    (proj / "wide.txt").write_text("\n".join("y" * 500 for _ in range(1000)), encoding="utf-8")
    r = read_file("wide.txt", proj, hist, limit=2000)
    assert r["ok"] and r["truncated"]
    assert len(r["text"]) <= READ_MAX_CHARS + 200
    assert "offset=" in r["text"]


@pytest.mark.parametrize("bad", ["../outside/secret.txt", "../../etc/passwd", "/etc/passwd", "data/../../outside/secret.txt"])
def test_read_blocks_traversal(env, bad):
    proj, hist, _ = env
    r = read_file(bad, proj, hist)
    assert not r["ok"]
    assert "outside content" not in str(r)


def test_read_blocks_symlink_escape(env):
    proj, hist, outside = env
    os.symlink(outside / "secret.txt", proj / "link.txt")
    os.symlink(outside, hist / "linkdir")
    assert not read_file("link.txt", proj, hist)["ok"]
    assert not read_file("history:linkdir/secret.txt", proj, hist)["ok"]
    listing = list_dir(None, proj, hist)["text"]
    assert "link.txt" not in listing and "secret.txt" not in listing


def test_read_refuses_binary_and_secrets(env):
    proj, hist, _ = env
    r = read_file("data/loans.parquet", proj, hist)
    assert not r["ok"]
    (proj / "blob.txt").write_bytes(b"abc\x00def")
    assert not read_file("blob.txt", proj, hist)["ok"]
    r = read_file(".env", proj, hist)
    assert not r["ok"] and "sk-" not in str(r)
    r = read_file("keys.json", proj, hist)
    assert r["ok"] and "verysecretvalue" not in r["text"] and "***" in r["text"]


def test_read_masks_env_key_value(env, monkeypatch):
    proj, hist, _ = env
    monkeypatch.setenv("DEEPSEEK_API_KEY", "zz-live-key-123456")
    (proj / "leak.md").write_text("key is zz-live-key-123456\n", encoding="utf-8")
    r = read_file("leak.md", proj, hist)
    assert r["ok"] and "zz-live-key-123456" not in r["text"]


def test_list_dir_roots(env):
    proj, hist, _ = env
    r = list_dir(None, proj, hist)
    assert r["ok"]
    assert "data/loans.csv" in r["text"] and "history:逾期率口径.sql" in r["text"]
    assert ".env" not in r["text"]
    assert not list_dir("..", proj, hist)["ok"]
    assert not list_dir("/etc", proj, hist)["ok"]


def test_write_create_and_overwrite_in_outputs(env):
    proj, hist, _ = env
    r = write_file("result.md", "hello", proj, hist)
    assert r["ok"] and r["path"] == "outputs/result.md"
    assert (proj / "outputs" / "result.md").read_text(encoding="utf-8") == "hello"
    r = write_file("outputs/result.md", "again", proj, hist)
    assert r["ok"] and r["overwritten"]
    r = write_file("result.md", "no", proj, hist, overwrite=False)
    assert not r["ok"]
    r = write_file(str(proj / "outputs" / "sub" / "x.csv"), "a,b\n", proj, hist)
    assert r["ok"] and (proj / "outputs" / "sub" / "x.csv").exists()
    # written output can be read back
    assert "again" in read_file("outputs/result.md", proj, hist)["text"]


@pytest.mark.parametrize(
    "bad",
    [
        "../data/loans.csv",
        "outputs/../data/loans.csv",
        "../ontology/ontology.yaml",
        "../pi-data-agent.yaml",
        "../../history/逾期率口径.sql",
        "/etc/x.txt",
        "../outside/new.txt",
        "..\\data\\loans.csv",
    ],
)
def test_write_blocks_outside_outputs(env, bad):
    proj, hist, outside = env
    before = (proj / "data" / "loans.csv").read_text(encoding="utf-8")
    r = write_file(bad, "pwned", proj, hist)
    assert not r["ok"], bad
    assert (proj / "data" / "loans.csv").read_text(encoding="utf-8") == before
    assert (proj / "ontology" / "ontology.yaml").read_text(encoding="utf-8") == "concepts: []\n"
    assert not (outside / "new.txt").exists()


def test_write_relative_path_is_relative_to_outputs(env):
    # "data/loans.csv" means outputs/data/loans.csv, never the session data source
    proj, hist, _ = env
    before = (proj / "data" / "loans.csv").read_text(encoding="utf-8")
    r = write_file("data/loans.csv", "pwned", proj, hist)
    assert r["ok"] and r["path"] == "outputs/data/loans.csv"
    assert (proj / "data" / "loans.csv").read_text(encoding="utf-8") == before


def test_write_blocks_symlink_escape(env):
    proj, hist, outside = env
    (proj / "outputs").mkdir()
    os.symlink(proj / "data", proj / "outputs" / "dlink")
    os.symlink(outside, proj / "outputs" / "olink")
    os.symlink(proj / "data" / "loans.csv", proj / "outputs" / "flink.csv")
    for p in ["dlink/loans.csv", "olink/new.txt", "flink.csv"]:
        r = write_file(p, "pwned", proj, hist)
        assert not r["ok"], p
    assert (proj / "data" / "loans.csv").read_text(encoding="utf-8").startswith("id,amt")
    assert not (outside / "new.txt").exists()


def test_write_blocks_outputs_dir_symlink(env):
    proj, hist, _ = env
    os.symlink(proj / "data", proj / "outputs")
    r = write_file("new.csv", "x", proj, hist)
    assert not r["ok"]
    assert not (proj / "data" / "new.csv").exists()


def test_write_protected_names_even_inside_outputs(env, tmp_path):
    proj, hist, _ = env
    for p in ["pi-data-agent.yaml", "prog.py", "db.sqlite", "run.sh", ".env"]:
        assert not write_file(p, "x", proj, hist)["ok"], p
    # history dir placed inside outputs is still protected
    (proj / "outputs").mkdir(exist_ok=True)
    h2 = proj / "outputs" / "hist"
    h2.mkdir()
    assert not write_file("hist/a.sql", "x", proj, h2)["ok"]


def test_write_size_cap(env):
    proj, hist, _ = env
    r = write_file("big.txt", "a" * (WRITE_MAX_CHARS + 1), proj, hist)
    assert not r["ok"] and "上限" in r["error"]
    assert not (proj / "outputs" / "big.txt").exists()


@pytest.mark.asyncio
async def test_file_tools_registered(env):
    proj, hist, _ = env
    cfg = ProjectConfig(project_dir=str(proj), history_code_dir=str(hist))
    ctx = ToolContext(cfg=cfg, conn=None, ontology=Ontology(), catalog=Catalog(tables=[]))
    tools = {t.name: t for t in build_tools(ctx)}
    for n in ("read_file", "write_file", "list_dir", "rg"):
        assert n in tools
    assert "outputs/" in tools["write_file"].description
    assert "历史" in tools["read_file"].description
    out = await tools["write_file"].execute("1", {"path": "t.txt", "content": "abc"})
    assert "outputs/t.txt" in out.content[0].text
    out = await tools["read_file"].execute("2", {"path": "../outside/secret.txt"})
    assert "error" in out.content[0].text
    assert not any(n in tools for n in ("bash", "shell", "terminal", "powershell"))
