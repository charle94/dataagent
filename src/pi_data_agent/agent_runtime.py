"""Assemble pi-agent-core Agent for data questions."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

from pi_agent_core import Agent, AgentOptions, Model, TextContent, ToolResultMessage

from .catalog.profile import Catalog, load_catalog
from .config import ProjectConfig
from .connectors.base import DataConnector
from .connectors.factory import open_connector
from .llm.mock import MockLLM, mock_stream_fn
from .llm.openai_compat import make_stream_fn
from .ontology.models import Ontology
from .ontology.store import load_ontology
from .tools.registry import ToolContext, build_tools


def ontology_prompt_section(ontology: Ontology, catalog: Catalog, rg_available: bool = False) -> str:
    lines = [
        '# 角色',
        '你是面向业务库表的数据问答助手。必须通过工具查清口径后再写 SQL，最后用 submit_answer 给出答案。',
        '',
        '# 工作流程',
        '1. 先 search_ontology 或 get_schema，确认表名、列名、join 关系。',
        '2. 需要时用 profile_column / find_join_path。',
        '3. 用 run_sql 执行只读 SELECT；若报错，根据错误修正 SQL 再查。',
        '4. 若本体中有历史口径参考（hist_ 或说明来自历史代码），优先沿用其业务定义，但 SQL 必须按当前 schema 重写。',
    ]
    if rg_available:
        lines += [
            '   如果提示中给出的历史代码参考不够、没有覆盖问题中的指标，或口径与问题对不上，可以用 rg 工具在历史查询代码目录中补查：'
            '按关键词（同义词、表名、字段名、状态值）或正则搜索，查看匹配行及上下文里的口径说明；没命中时换关键词再搜。'
            '历史代码参考已经足够时不必调用 rg。',
        ]
    lines += [
        '5. 用 submit_answer 提交最终中文答案，并附上依据 SQL。',
        '6. 若数据不足以回答，也要 submit_answer 明确说明无法回答及原因。',
        '',
        '# SQL 约束',
        '- 只能 SELECT / WITH...SELECT；禁止写入、DDL、COPY、ATTACH、PRAGMA、read_csv/read_parquet 等。',
        '- 表名列名必须与 schema 完全一致（注意中文列名可用双引号）。',
        '- 聚合、过滤、排序、join 以本体中的已验证关系为准。',
        '',
        '# 业务本体摘要',
        '',
        '## 概念',
    ]
    for c in ontology.concepts[:40]:
        syn = '、'.join(c.synonyms[:8])
        lines.append('- %s: %s%s' % (c.name, c.description, ('；同义词: ' + syn) if syn else ''))
    lines.append('')
    lines.append('## 表与列')
    for t in catalog.tables:
        cols = ', '.join('%s(%s)' % (c.name, c.data_type) for c in t.columns[:30])
        lines.append('- %s (约 %s 行): %s' % (t.name, t.row_count, cols))
    lines.append('')
    lines.append('## 已验证关系')
    any_rel = False
    for r in ontology.relationships:
        if r.evidence.get('validated') is False:
            continue
        any_rel = True
        lines.append('- %s.%s -> %s.%s (%s)' % (r.left_table, r.left_column, r.right_table, r.right_column, r.cardinality))
    if not any_rel:
        lines.append('- （暂无）')
    lines.append('')
    lines.append('## 指标草稿 / 历史口径参考（draft，仅供理解，勿直接当可执行 SQL）')
    for m in ontology.metrics[:20]:
        lines.append('- %s: %s | SQL: %s' % (m.name, m.description, m.sql))
    if not ontology.metrics:
        lines.append('- （暂无）')
    ref = (ontology.meta or {}).get('history_reference') or {}
    hits = ref.get('hits') or []
    if hits:
        lines.append('')
        lines.append('## 本次提问命中的历史查询代码（口径参考全文，仅用于理解业务口径，不要照抄或拼接为 SQL）')
        for h in hits:
            head = '- 来源: %s' % h.get('source_path')
            if h.get('chunk'):
                head += '（片段 %s）' % h['chunk']
            if h.get('tables'):
                head += '；涉及表: %s' % ', '.join(h['tables'])
            lines.append(head)
            lines.append('```')
            lines.append(str(h.get('code') or ''))
            lines.append('```')
    lines.append('')
    lines.append('# 历史代码使用原则')
    lines.append('- 历史查询代码只作为理解业务口径的参考，不能用来拼装或拼接 SQL；最终 SQL 必须依据当前 schema 和实际数据重新编写，并用 run_sql 验证。')
    if rg_available:
        lines.append('- rg 工具只能只读搜索历史代码目录，结果同样只用于理解口径。')
    lines.append('- 文件工具：read_file / list_dir 只能读取会话工作目录和历史代码目录；write_file 只能写入会话输出目录 outputs/。不要用文件内容代替 run_sql 的查询结果。')
    return '\n'.join(lines)


class DataAgentSession:
    def __init__(
        self,
        cfg: ProjectConfig,
        conn: DataConnector,
        ontology: Ontology,
        catalog: Catalog,
        stream_fn: Callable[..., Any],
        model: Model | None = None,
        use_mock: bool = False,
    ):
        self.cfg = cfg
        self.conn = conn
        self.ontology = ontology
        self.catalog = catalog
        self.use_mock = use_mock
        self.tool_ctx = ToolContext(cfg=cfg, conn=conn, ontology=ontology, catalog=catalog)
        tools = build_tools(self.tool_ctx)
        self.agent = Agent(AgentOptions(stream_fn=stream_fn))
        self.agent.set_model(model or Model(api='openai-compat', provider='openai', id=cfg.model.model))
        self.agent.set_system_prompt(
            ontology_prompt_section(ontology, catalog, rg_available=any(t.name == 'rg' for t in tools))
        )
        self.agent.set_tools(tools)

    async def ask(self, question: str) -> dict[str, Any]:
        self.tool_ctx.sql_calls = 0
        self.tool_ctx.final_answer = None
        self.tool_ctx.final_sql = None
        self.tool_ctx.rg_calls = 0
        self.tool_ctx.rg_log = []
        self.agent.clear_messages()
        events: list[str] = []
        tool_trace: list[dict[str, Any]] = []

        pending_args: dict[str, Any] = {}

        def on_event(event: Any) -> None:
            et = getattr(event, 'type', None) or getattr(event, '__class__', type(event)).__name__
            events.append(str(et))
            if str(et) == 'tool_execution_start':
                pending_args[getattr(event, 'tool_call_id', '')] = getattr(event, 'args', None)
            if str(et) == 'tool_execution_end':
                entry: dict[str, Any] = {
                    'tool': getattr(event, 'tool_name', None),
                    'is_error': getattr(event, 'is_error', None),
                }
                args = pending_args.pop(getattr(event, 'tool_call_id', ''), None)
                if entry['tool'] in ('rg', 'read_file', 'list_dir', 'write_file'):
                    entry['args'] = {k: v for k, v in (args or {}).items() if k != 'content'} if isinstance(args, dict) else args
                tool_trace.append(entry)

        unsub = self.agent.subscribe(on_event)
        try:
            await self.agent.prompt(question)
            await self.agent.wait_for_idle()
        finally:
            if callable(unsub):
                unsub()

        last_sql = self.tool_ctx.final_sql
        last_sql_text = None
        for msg in self.agent.state.messages:
            if isinstance(msg, ToolResultMessage) and msg.tool_name == 'run_sql' and not msg.is_error:
                raw = '\n'.join(c.text for c in msg.content if isinstance(c, TextContent))
                try:
                    data = json.loads(raw)
                    last_sql = data.get('sql') or last_sql
                    last_sql_text = data.get('text')
                except Exception:
                    pass

        answer = self.tool_ctx.final_answer
        if not answer:
            for msg in reversed(self.agent.state.messages):
                if getattr(msg, 'role', None) == 'assistant':
                    parts = [c.text for c in msg.content if isinstance(c, TextContent)]
                    if parts:
                        answer = '\n'.join(parts)
                        break
        if self.use_mock and answer:
            banner = '[演示模式 / MockLLM] 以下为脚本化工具调用演示，不代表真实模型效果。'
            if not answer.startswith(banner):
                answer = banner + '\n' + answer
        return {
            'answer': answer or '(无答案)',
            'sql': last_sql or self.tool_ctx.final_sql,
            'sql_preview': last_sql_text,
            'sql_calls': self.tool_ctx.sql_calls,
            'events': events,
            'tool_trace': tool_trace,
            'rg_calls': self.tool_ctx.rg_calls,
            'rg_log': list(self.tool_ctx.rg_log),
            'file_log': list(self.tool_ctx.file_log),
            'mock': self.use_mock,
        }


def open_session(cfg: ProjectConfig, use_mock: bool = False) -> DataAgentSession:
    conn = open_connector(cfg)
    ontology = load_ontology(cfg.ontology_file())
    catalog = load_catalog(cfg.catalog_file())
    if use_mock:
        stream_fn = mock_stream_fn(MockLLM())
        model = Model(api='mock', provider='mock', id='mock-llm')
    else:
        stream_fn = make_stream_fn(cfg.model)
        model = Model(api='openai-compat', provider='openai', id=cfg.model.model)
    return DataAgentSession(cfg, conn, ontology, catalog, stream_fn, model, use_mock=use_mock)


def ask_sync(cfg: ProjectConfig, question: str, use_mock: bool = False) -> dict[str, Any]:
    session = open_session(cfg, use_mock=use_mock)
    try:
        return asyncio.run(session.ask(question))
    finally:
        session.conn.close()
