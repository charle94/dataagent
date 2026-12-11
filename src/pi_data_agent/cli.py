"""CLI entry: pi-data-agent."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import click
import yaml
from rich.console import Console
from rich.table import Table

from . import __version__
from .agent_runtime import ask_sync, open_session
from .catalog.profile import build_catalog, save_catalog
from .config import DEFAULT_CONFIG_NAME, ProjectConfig, load_config, save_config
from .connectors.factory import open_connector
from .llm.mock import MockLLM
from .llm.openai_compat import make_llm_fn
from .ontology.infer import infer_ontology
from .ontology.models import Ontology
from .ontology.search import search_ontology
from .ontology.store import load_ontology, save_ontology
from .ontology.progressive import progressive_infer
from .history.corpus import load_history_corpus
from .history.retrievers import HistoryIndex, DEFAULT_ALGORITHM
from .catalog.profile import load_catalog

console = Console()


def _cfg(project: str | None, config: str | None) -> ProjectConfig:
    return load_config(path=config, project_dir=project)


@click.group()
@click.version_option(__version__, prog_name='pi-data-agent')
def main() -> None:
    """pi-data-agent: 自研本体推断 + 数据问答（Python 第一版）。"""


@main.command('init')
@click.option('--project', 'project_dir', default='.', type=click.Path(), help='项目目录')
@click.option('--with-sample/--no-with-sample', default=True, help='复制示例数据配置')
def init_cmd(project_dir: str, with_sample: bool) -> None:
    """初始化项目配置与目录。"""
    root = Path(project_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root / 'ontology').mkdir(exist_ok=True)
    (root / 'drivers').mkdir(exist_ok=True)
    (root / 'data').mkdir(exist_ok=True)
    cfg_path = root / DEFAULT_CONFIG_NAME
    sample_data = Path(__file__).resolve().parents[2] / 'examples' / 'sample_data'
    # when installed as package, examples may sit beside site or under package share
    alt = Path(__file__).resolve().parents[1] / 'examples' / 'sample_data'
    if not sample_data.exists():
        sample_data = alt
    sources: list[dict[str, Any]]
    if with_sample and sample_data.exists():
        # copy sample into project/data if empty
        import shutil
        dest = root / 'data' / 'sample'
        if not dest.exists():
            shutil.copytree(sample_data, dest)
        sources = [{'type': 'files', 'paths': ['data/sample']}]
    else:
        sources = [{'type': 'files', 'paths': ['data']}]
    hist = None
    pkg_hist = Path(__file__).resolve().parents[2] / 'examples' / 'history_code'
    if pkg_hist.exists():
        hist = str(pkg_hist)
    cfg = ProjectConfig(project_dir=str(root), sources=sources, history_code_dir=hist, retrieval_algorithm='rrf')
    save_config(cfg, cfg_path)
    readme = root / 'drivers' / 'README.txt'
    if not readme.exists():
        readme.write_text(
            '将 Impala JDBC 驱动 JAR 放到此目录，例如 ImpalaJDBC42.jar。\n'
            '本项目不随包分发厂商驱动。详见项目 README。\n',
            encoding='utf-8',
        )
    console.print('[green]已初始化[/green]', cfg_path)


@main.command('check-source')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
def check_source(project_dir: str, config_path: str | None) -> None:
    """检查数据源连接并列出表。"""
    cfg = _cfg(project_dir, config_path)
    conn = open_connector(cfg)
    try:
        tables = conn.list_tables()
        table = Table(title='Tables')
        table.add_column('name')
        table.add_column('columns')
        for t in tables:
            table.add_row(t.name, str(len(t.columns)))
        console.print(table)
        console.print('[green]OK[/green] %d tables' % len(tables))
    finally:
        conn.close()


@main.command('infer')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
@click.option('--mock-llm/--no-mock-llm', default=False, help='用 mock LLM 增强描述')
@click.option('--use-llm/--no-use-llm', default=False, help='调用配置的 OpenAI 兼容接口增强')
def infer_cmd(project_dir: str, config_path: str | None, mock_llm: bool, use_llm: bool) -> None:
    """抽取目录、profiling，并生成草稿本体。"""
    cfg = _cfg(project_dir, config_path)
    conn = open_connector(cfg)
    try:
        console.print('Profiling...')
        catalog = build_catalog(conn, sample_rows=cfg.limits.profile_sample_rows)
        save_catalog(catalog, cfg.catalog_file())
        llm = None
        if mock_llm:
            mock = MockLLM()
            async def _llm(system: str, user: str) -> str:
                return await mock.complete(system, user)
            llm = _llm
        elif use_llm:
            llm = make_llm_fn(cfg.model)
        ontology = asyncio.run(infer_ontology(conn, catalog, llm=llm))
        save_ontology(ontology, cfg.ontology_file())
        console.print('[green]catalog[/green]', cfg.catalog_file())
        console.print('[green]ontology[/green]', cfg.ontology_file())
        console.print('concepts=%d mappings=%d relationships=%d metrics=%d review=%d' % (
            len(ontology.concepts),
            len(ontology.mappings),
            len(ontology.relationships),
            len(ontology.metrics),
            len(ontology.review_queue),
        ))
    finally:
        conn.close()


@main.command('review')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
@click.option('--certify-all-validated-joins/--no-certify-all-validated-joins', default=False)
def review_cmd(project_dir: str, config_path: str | None, certify_all_validated_joins: bool) -> None:
    """查看待确认清单；可选将已验证 join 标记为 reviewed。"""
    cfg = _cfg(project_dir, config_path)
    ontology = load_ontology(cfg.ontology_file())
    console.print('review_queue: %d' % len(ontology.review_queue))
    for item in ontology.review_queue[:50]:
        console.print('- [%s] %s: %s' % (item.kind, item.target, item.message))
    if certify_all_validated_joins:
        for rel in ontology.relationships:
            if rel.evidence.get('validated'):
                rel.status = 'reviewed'
        save_ontology(ontology, cfg.ontology_file())
        console.print('[green]已将验证通过的关系标记为 reviewed[/green]')


@main.command('search')
@click.argument('query')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
def search_cmd(query: str, project_dir: str, config_path: str | None) -> None:
    """检索本体。"""
    cfg = _cfg(project_dir, config_path)
    ontology = load_ontology(cfg.ontology_file())
    hits = search_ontology(ontology, query)
    for h in hits:
        console.print('[cyan]%s[/cyan] %s (%.1f) %s' % (h.kind, h.name, h.score, h.snippet))


@main.command('ask')
@click.argument('question')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
@click.option('--mock/--no-mock', default=False, help='使用内置 mock LLM（无需模型服务）')
def ask_cmd(question: str, project_dir: str, config_path: str | None, mock: bool) -> None:
    """自然语言提问。"""
    cfg = _cfg(project_dir, config_path)
    result = ask_sync(cfg, question, use_mock=mock)
    console.print('[bold]Answer[/bold]')
    console.print(result['answer'])
    if result.get('sql'):
        console.print('[bold]SQL[/bold]', result['sql'])
    console.print('sql_calls=%s' % result.get('sql_calls'))


@main.command('chat')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
@click.option('--mock/--no-mock', default=False)
def chat_cmd(project_dir: str, config_path: str | None, mock: bool) -> None:
    """交互式问答。输入 quit 退出。"""
    cfg = _cfg(project_dir, config_path)
    session = open_session(cfg, use_mock=mock)
    console.print('pi-data-agent chat (%s). 输入 quit 退出。' % ('mock' if mock else cfg.model.model))
    try:
        while True:
            try:
                q = console.input('[bold]>[/bold] ').strip()
            except (EOFError, KeyboardInterrupt):
                console.print()
                break
            if not q:
                continue
            if q.lower() in {'quit', 'exit', 'q'}:
                break
            result = asyncio.run(session.ask(q))
            console.print(result['answer'])
    finally:
        session.conn.close()


@main.command('demo')
@click.option('--project', 'project_dir', default=None, type=click.Path(), help='默认使用临时演示目录')
def demo_cmd(project_dir: str | None) -> None:
    """离线自测：初始化示例数据 -> infer(mock) -> ask(mock)。"""
    import tempfile
    import shutil
    from importlib import resources

    if project_dir:
        root = Path(project_dir).resolve()
        root.mkdir(parents=True, exist_ok=True)
    else:
        root = Path(tempfile.mkdtemp(prefix='pi-data-agent-demo-'))
    # init
    ctx = main.make_context('init', ['init', '--project', str(root)])
    # simpler: call functions directly
    from click.testing import CliRunner
    runner = CliRunner()
    r1 = runner.invoke(main, ['init', '--project', str(root)])
    if r1.exit_code != 0:
        console.print(r1.output)
        raise SystemExit(r1.exit_code)
    r2 = runner.invoke(main, ['infer', '--project', str(root), '--mock-llm'])
    console.print(r2.output)
    if r2.exit_code != 0:
        raise SystemExit(r2.exit_code)
    r3 = runner.invoke(main, ['ask', '--project', str(root), '--mock', '各贷款状态的笔数和总金额是多少？'])
    console.print(r3.output)
    if r3.exit_code != 0:
        raise SystemExit(r3.exit_code)
    console.print('[green]demo OK[/green] project=', root)





@main.command('progressive-infer')
@click.argument('question')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
@click.option('--history-dir', default=None, type=click.Path(), help='历史查询代码目录')
@click.option('--algorithm', default=None, type=click.Choice(['literal', 'bm25', 'tfidf', 'rrf']))
@click.option('--use-llm/--no-use-llm', default=False)
@click.option('--mock-llm/--no-mock-llm', default=False)
def progressive_infer_cmd(question: str, project_dir: str, config_path: str | None, history_dir: str | None, algorithm: str | None, use_llm: bool, mock_llm: bool) -> None:
    """渐进式本体推断：先检索历史口径，再只推断尚未覆盖的表。"""
    cfg = _cfg(project_dir, config_path)
    if history_dir:
        cfg.history_code_dir = history_dir
    if algorithm:
        cfg.retrieval_algorithm = algorithm
    hist = cfg.history_dir()
    conn = open_connector(cfg)
    try:
        from .catalog.profile import build_catalog, save_catalog, load_catalog
        if cfg.catalog_file().exists():
            catalog = load_catalog(cfg.catalog_file())
        else:
            catalog = build_catalog(conn, sample_rows=cfg.limits.profile_sample_rows)
            save_catalog(catalog, cfg.catalog_file())
        ontology = load_ontology(cfg.ontology_file()) if cfg.ontology_file().exists() else None
        llm = None
        if mock_llm:
            mock = MockLLM()
            async def _llm(system: str, user: str) -> str:
                return await mock.complete(system, user)
            llm = _llm
        elif use_llm:
            llm = make_llm_fn(cfg.model)
        result = asyncio.run(
            progressive_infer(
                conn,
                catalog,
                ontology,
                question=question,
                history_dir=hist,
                llm=llm,
                algorithm=(algorithm or cfg.retrieval_algorithm or DEFAULT_ALGORITHM),  # type: ignore[arg-type]
            )
        )
        save_ontology(result.ontology, cfg.ontology_file())
        console.print('[green]progressive-infer[/green]')
        console.print('algorithm=%s elapsed_ms=%.2f' % (result.retrieval_algorithm, result.retrieval_elapsed_ms))
        console.print('candidate_tables=%s' % result.candidate_tables)
        console.print('newly_inferred=%s' % result.newly_inferred_tables)
        console.print('already=%s' % result.already_inferred_tables)
        for h in result.retrieved_history[:5]:
            console.print('- [%s] %s (%.3f) %s' % (h.get('algorithm'), h.get('path'), h.get('score', 0), h.get('title')))
        for n in result.notes:
            console.print('[dim]%s[/dim]' % n)
    finally:
        conn.close()


@main.command('history-search')
@click.argument('query')
@click.option('--project', 'project_dir', default='.', type=click.Path())
@click.option('--config', 'config_path', default=None, type=click.Path())
@click.option('--history-dir', default=None, type=click.Path())
@click.option('--algorithm', default='rrf', type=click.Choice(['literal', 'bm25', 'tfidf', 'rrf']))
@click.option('--compare/--no-compare', default=False, help='对比全部本地检索算法')
@click.option('--limit', default=5, type=int)
def history_search_cmd(query: str, project_dir: str, config_path: str | None, history_dir: str | None, algorithm: str, compare: bool, limit: int) -> None:
    """检索历史查询代码（本地算法，无大模型）。"""
    cfg = _cfg(project_dir, config_path)
    root = Path(history_dir) if history_dir else cfg.history_dir()
    if root is None:
        # fallback to package examples
        root = Path(__file__).resolve().parents[2] / 'examples' / 'history_code'
    docs = load_history_corpus(root)
    if not docs:
        console.print('[red]无历史文档[/red]', root)
        raise SystemExit(1)
    index = HistoryIndex(docs)
    if compare:
        for name, res in index.compare(query, limit=limit).items():
            console.print('[bold]%s[/bold] elapsed=%.3fms' % (name, res.elapsed_ms))
            for h in res.hits:
                console.print('  #%d %.4f %s | %s' % (h.rank, h.score, h.path, h.title))
    else:
        res = index.search(query, algorithm=algorithm, limit=limit)  # type: ignore[arg-type]
        console.print('algorithm=%s elapsed=%.3fms docs=%d' % (res.algorithm, res.elapsed_ms, len(docs)))
        for h in res.hits:
            console.print('[cyan]#%d[/cyan] %.4f %s | %s' % (h.rank, h.score, h.path, h.title))
            console.print('  %s' % h.snippet)


@main.command('retrieval-eval')
@click.option('--out', 'out_path', default=None, type=click.Path(), help='默认 eval-artifacts/history-retrieval-compare.json')
def retrieval_eval_cmd(out_path: str | None) -> None:
    """运行历史检索算法离线对比评测。"""
    import runpy
    script = Path(__file__).resolve().parents[2] / 'scripts' / 'eval_history_retrieval.py'
    if out_path:
        import os
        os.environ['PDA_RETRIEVAL_EVAL_OUT'] = out_path
    runpy.run_path(str(script), run_name='__main__')


@main.command('web')
@click.option('--host', default='0.0.0.0')
@click.option('--port', default=8765, type=int)
def web_cmd(host: str, port: int) -> None:
    """启动 Web 界面（默认 0.0.0.0:8765）。"""
    import uvicorn
    console.print('Starting web UI on http://%s:%s' % (host, port))
    uvicorn.run('pi_data_agent.web.app:app', host=host, port=port, reload=False)


if __name__ == '__main__':
    main()
