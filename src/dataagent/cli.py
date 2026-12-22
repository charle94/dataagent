"""Streaming multi-turn CLI for the 5-tool Data Agent."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import DEFAULT_CONFIG_NAME, ProjectConfig, SourceConfig, load_config, save_config, save_local_secret
from .data.factory import open_connector
from .kernel.loop import AgentLoop
from .runtime import DataAgent
from .setup_mode import (
    build_setup_agent,
    fetch_available_models,
    infer_model_settings,
    normalize_base_url,
)

console = Console()


def _package_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _ensure_api_key_in_env(cfg: ProjectConfig) -> None:
    """Prompt for API key in memory only if no key is currently set in environment."""
    if cfg.model.resolve_api_key():
        return
    env_name = cfg.model.api_key_env or "DATAAGENT_API_KEY"
    key = console.input(
        f"[bold]请输入大模型 API Key[/bold]（仅本次会话生效，不落盘；无鉴权本地服务可直接回车）: "
    ).strip()
    if key:
        os.environ[env_name] = key
        os.environ["DATAAGENT_API_KEY"] = key


def _bootstrap_model_config(root: Path, cfg: ProjectConfig, config_path: str | None) -> ProjectConfig:
    """Interactive Step 0: customize base_url + API key, fetch /models list, select model, save config."""
    console.print("\n[bold cyan]第 1 步：配置大模型接口与选择模型[/bold cyan]")

    default_url = cfg.model.base_url or "https://api.deepseek.com"
    raw_url = console.input(
        f"大模型接口地址 base_url [dim](直接回车保留: {default_url})[/dim]: "
    ).strip()
    base_url = normalize_base_url(raw_url) if raw_url else normalize_base_url(default_url)

    existing_key = cfg.model.resolve_api_key()
    key_hint = "已检测到环境变量，直接回车沿用" if existing_key else "无鉴权本地服务可直接回车"
    raw_key = console.input(f"API Key [dim]({key_hint}，仅内存生效不写入文件)[/dim]: ").strip()
    api_key = raw_key or existing_key

    console.print(f"[dim]正在拉取模型列表: {base_url} ...[/dim]")
    chosen_model = cfg.model.model
    try:
        models = fetch_available_models(base_url, api_key=api_key)
        tbl = Table(title="可用模型列表")
        tbl.add_column("序号", style="cyan", justify="right")
        tbl.add_column("模型 ID", style="bold")
        for idx, mid in enumerate(models, 1):
            tbl.add_row(str(idx), mid)
        console.print(tbl)

        default_idx = 1
        if cfg.model.model in models:
            default_idx = models.index(cfg.model.model) + 1
        sel = console.input(
            f"请输入序号或直接输入模型名 [dim](默认 {default_idx}: {models[default_idx - 1]})[/dim]: "
        ).strip()
        if not sel:
            chosen_model = models[default_idx - 1]
        elif sel.isdigit() and 1 <= int(sel) <= len(models):
            chosen_model = models[int(sel) - 1]
        else:
            chosen_model = sel
    except Exception as e:
        console.print(f"[yellow]未能自动获取模型列表（{e}），转为手动输入。[/yellow]")
        manual = console.input(
            f"请手动输入模型名称 [dim](默认: {cfg.model.model})[/dim]: "
        ).strip()
        if manual:
            chosen_model = manual

    inferred = infer_model_settings(base_url, chosen_model)
    cfg.model.base_url = base_url
    cfg.model.model = chosen_model
    cfg.model.provider_style = inferred["provider_style"]
    cfg.model.thinking_enabled = inferred["thinking_enabled"]
    cfg.model.reasoning_effort = inferred["reasoning_effort"]
    cfg.model.api_key_env = inferred["api_key_env"]
    cfg.model.api_key = None

    if api_key:
        save_local_secret(root, cfg.model.api_key_env, api_key)

    save_target = Path(config_path).expanduser().resolve() if config_path else (root / DEFAULT_CONFIG_NAME)
    cfg.project_dir = "."
    save_config(cfg, save_target)
    cfg.project_dir = str(root)

    mode_desc = (
        f"DeepSeek 思考模式 (effort={cfg.model.reasoning_effort})"
        if cfg.model.provider_style == "deepseek" and cfg.model.thinking_enabled
        else f"{cfg.model.provider_style} 模式"
    )
    console.print(
        f"[green]✓ 模型配置已保存[/green]: base_url={base_url} | model={chosen_model} | {mode_desc}\n"
    )
    return cfg


@click.group()
@click.version_option(__version__, prog_name="dataagent")
def main() -> None:
    """dataagent: 5-tool data agent (run_sql, run_python, rg, read_file, write_file)."""


@main.command("init")
@click.option("--project", "project_dir", default=".", type=click.Path(), help="项目目录")
@click.option("--with-sample/--no-with-sample", default=True, help="是否复制示例数据与历史代码")
def init_cmd(project_dir: str, with_sample: bool) -> None:
    """初始化项目目录、操作手册与配置文件。"""
    root = Path(project_dir).expanduser().resolve()
    for sub in ("data", "ontology/drafts", "ontology/certified", "history", "skills", "outputs", "drivers"):
        (root / sub).mkdir(parents=True, exist_ok=True)

    pkg = _package_root()
    src_skills = pkg / "skills"
    if src_skills.is_dir():
        for f in src_skills.glob("*.md"):
            dest = root / "skills" / f.name
            if not dest.exists():
                shutil.copy2(f, dest)
        for sub_dir in src_skills.iterdir():
            if sub_dir.is_dir() and (sub_dir / "SKILL.md").is_file():
                dest_dir = root / "skills" / sub_dir.name
                if not dest_dir.exists():
                    shutil.copytree(sub_dir, dest_dir)

    sources = [SourceConfig(type="files", paths=["data"])]
    if with_sample:
        ex_data = pkg / "examples" / "sample_data"
        if ex_data.is_dir():
            dest_data = root / "data" / "sample"
            if not dest_data.exists():
                shutil.copytree(ex_data, dest_data)
            sources = [SourceConfig(type="files", paths=["data/sample"])]
        ex_hist = pkg / "examples" / "history_code"
        if ex_hist.is_dir():
            for f in ex_hist.iterdir():
                if f.is_file():
                    dest_f = root / "history" / f.name
                    if not dest_f.exists():
                        shutil.copy2(f, dest_f)

    cfg = ProjectConfig(project_dir=".", sources=sources)
    cfg_path = root / DEFAULT_CONFIG_NAME
    save_config(cfg, cfg_path)
    console.print(f"[green]已初始化项目[/green] {cfg_path}")


@main.command("check-source")
@click.option("--project", "project_dir", default=".", type=click.Path())
@click.option("--config", "config_path", default=None, type=click.Path())
def check_source_cmd(project_dir: str, config_path: str | None) -> None:
    """检查数据源连通性并列出表。"""
    cfg = load_config(path=config_path, project_dir=project_dir)
    conn = open_connector(cfg)
    try:
        tables = conn.list_table_names()
        t = Table(title=f"Tables ({conn.dialect})")
        t.add_column("Table Name")
        for name in tables:
            t.add_row(name)
        console.print(t)
        console.print(f"[green]OK[/green] 共 {len(tables)} 张表")
    finally:
        conn.close()


async def _run_loop_turn(loop: AgentLoop, question: str) -> None:
    thinking_started = False
    text_started = False
    async for ev in loop.run_turn(question):
        if ev.type == "reasoning_delta":
            if not thinking_started:
                console.print("[dim]思考中…[/dim]")
                thinking_started = True
        elif ev.type == "tool_start":
            tool = ev.data.get("tool")
            args = ev.data.get("args") or {}
            preview = str(args.get("sql") or args.get("pattern") or args.get("path") or "")[:120]
            console.print(f"[cyan]→ {tool}[/cyan] [dim]{preview}[/dim]")
        elif ev.type == "tool_blocked":
            console.print(f"[yellow]! 拦截 {ev.data.get('tool')}: {ev.data.get('reason')}[/yellow]")
        elif ev.type == "tool_end":
            if ev.data.get("is_error"):
                console.print(f"[red]✗ {ev.data.get('tool')} 失败[/red]")
        elif ev.type == "text_delta":
            if not text_started:
                text_started = True
            console.print(ev.data.get("delta", ""), end="", highlight=False)
        elif ev.type == "error":
            console.print(f"\n[red]{ev.data.get('error')}[/red]")
        elif ev.type == "turn_end":
            if text_started:
                console.print()


@main.command("setup")
@click.option("--project", "project_dir", default=".", type=click.Path(), help="项目目录")
@click.option("--config", "config_path", default=None, type=click.Path())
@click.option("--skip-model", is_flag=True, default=False, help="跳过模型地址与模型选择步骤")
def setup_cmd(project_dir: str, config_path: str | None, skip_model: bool) -> None:
    """启动初始化向导：自定义模型地址与 Key → 拉取模型列表选择 → AI 扫描目录完善 dataagent.yaml。"""
    root = Path(project_dir).expanduser().resolve()
    for sub in ("data", "ontology/drafts", "ontology/certified", "history", "skills", "outputs", "drivers"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    cfg = load_config(path=config_path, project_dir=root)

    if not skip_model:
        cfg = _bootstrap_model_config(root, cfg, config_path)
    else:
        _ensure_api_key_in_env(cfg)

    async def _run() -> None:
        loop = build_setup_agent(root, cfg)
        console.print(
            f"[bold cyan]第 2 步：AI 扫描目录并完善数据源配置[/bold cyan] | model={cfg.model.model} | 输入 quit 退出"
        )
        try:
            await _run_loop_turn(
                loop,
                "模型地址和模型已配置完成。请先扫描当前项目目录（drivers、history、data 和现有配置），告诉我已经就绪什么、还缺哪些数据源/Kerberos 配置项。",
            )
            while True:
                try:
                    q = console.input("\n[bold green]>[/bold green] ").strip()
                except (EOFError, KeyboardInterrupt):
                    console.print()
                    break
                if not q:
                    continue
                if q.lower() in {"quit", "exit", "q"}:
                    break
                await _run_loop_turn(loop, q)
        finally:
            await loop.llm.aclose()

    asyncio.run(_run())


@main.command("ask")
@click.argument("question")
@click.option("--project", "project_dir", default=".", type=click.Path())
@click.option("--config", "config_path", default=None, type=click.Path())
@click.option("--session", "session_id", default="cli", help="会话 ID（支持多轮持久化）")
def ask_cmd(question: str, project_dir: str, config_path: str | None, session_id: str) -> None:
    """提问一次（支持流式输出与会话持久化）。"""
    cfg = load_config(path=config_path, project_dir=project_dir)
    _ensure_api_key_in_env(cfg)

    async def _go() -> None:
        agent = DataAgent(cfg, session_id=session_id)
        try:
            await _run_loop_turn(agent.loop, question)
        finally:
            await agent.aclose()

    asyncio.run(_go())


@main.command("chat")
@click.option("--project", "project_dir", default=".", type=click.Path())
@click.option("--config", "config_path", default=None, type=click.Path())
@click.option("--session", "session_id", default="chat", help="会话 ID")
def chat_cmd(project_dir: str, config_path: str | None, session_id: str) -> None:
    """多轮流式交互对话（输入 /reset 清空上下文，quit 退出）。"""
    cfg = load_config(path=config_path, project_dir=project_dir)
    _ensure_api_key_in_env(cfg)

    async def _loop() -> None:
        agent = DataAgent(cfg, session_id=session_id)
        console.print(
            f"[bold]dataagent v{__version__}[/bold] | model={cfg.model.model} | dialect={agent.conn.dialect} | 输入 quit 退出，/reset 清空对话"
        )
        try:
            while True:
                try:
                    q = console.input("\n[bold green]>[/bold green] ").strip()
                except (EOFError, KeyboardInterrupt):
                    console.print()
                    break
                if not q:
                    continue
                if q.lower() in {"quit", "exit", "q"}:
                    break
                if q == "/reset":
                    agent.reset()
                    console.print("[dim]已清空当前会话上下文[/dim]")
                    continue
                await _run_loop_turn(agent.loop, q)
        finally:
            await agent.aclose()

    asyncio.run(_loop())




@main.command("web")
@click.option("--project", "project_dir", default=".", type=click.Path())
@click.option("--config", "config_path", default=None, type=click.Path())
@click.option("--host", default="127.0.0.1", show_default=True, help="监听地址")
@click.option("--port", default=8765, show_default=True, type=int, help="监听端口")
@click.option("--open/--no-open", "open_browser", default=True, help="启动后自动打开浏览器")
def web_cmd(
    project_dir: str,
    config_path: str | None,
    host: str,
    port: int,
    open_browser: bool,
) -> None:
    """启动本地 Web 对话工作台（纯离线、支持流式思考与表格/图表/工具轨迹展示）。"""
    import threading
    import webbrowser
    import uvicorn
    from .web import create_web_app

    cfg = load_config(path=config_path, project_dir=project_dir)
    app = create_web_app(cfg)
    url = f"http://{host}:{port}"
    console.print(f"[bold green]DataAgent Web 工作台已启动[/bold green]: {url}")
    console.print("[dim]提示：可在页面右上角直接配置自定义模型地址、API Key 并拉取模型列表；按 Ctrl+C 停止服务。[/dim]")

    if open_browser:
        def _open() -> None:
            import time
            time.sleep(1.0)
            try:
                webbrowser.open(url)
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
