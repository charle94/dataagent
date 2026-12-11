"""Mock LLM for offline demos without a real model service."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Callable

from pi_agent_core import (
    AgentContext,
    Model,
    SimpleStreamOptions,
    StreamResult,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)

from .openai_compat import _build_events, _ListStream


class MockLLM:
    """脚本化演示用 Mock：固定工具调用路径，不代表真实模型效果。"""

    def __init__(self) -> None:
        self.calls = 0

    SCRIPT_BANNER = "[演示模式 / MockLLM] 脚本化演示，不代表真实模型效果"

    async def complete(self, system: str, user: str) -> str:
        # Used by ontology enrich (still scripted)
        return json.dumps(
            {
                'concepts': [
                    {
                        'name': '客户',
                        'description': '贷款业务中的借款人/客户',
                        'synonyms': ['customer', '客户', '借款人'],
                    },
                    {
                        'name': '贷款',
                        'description': '贷款账户与合同',
                        'synonyms': ['loan', '借款'],
                    },
                ]
            },
            ensure_ascii=False,
        )

    def next_assistant(self, context: AgentContext) -> tuple[str, list[ToolCall]]:
        self.calls += 1
        # Collect last user question
        question = ''
        for msg in reversed(context.messages):
            if isinstance(msg, UserMessage):
                question = ' '.join(c.text for c in msg.content if isinstance(c, TextContent))
                break

        tool_results = [m for m in context.messages if isinstance(m, ToolResultMessage)]
        have_sql = any(m.tool_name == 'run_sql' for m in tool_results)
        have_search = any(m.tool_name == 'search_ontology' for m in tool_results)
        have_schema = any(m.tool_name == 'get_schema' for m in tool_results)

        def tc(name: str, args: dict[str, Any]) -> ToolCall:
            return ToolCall(id='call_' + uuid.uuid4().hex[:10], name=name, arguments=args)

        if not have_search:
            return '', [tc('search_ontology', {'query': question or '贷款', 'limit': 5})]
        if not have_schema:
            return '', [tc('get_schema', {})]
        if not have_sql:
            # Prefer a simple aggregate that works on sample data
            sql = 'SELECT 贷款状态, COUNT(*) AS 笔数, SUM(贷款金额) AS 总金额 FROM loans GROUP BY 贷款状态 ORDER BY 笔数 DESC'
            if '客户' in question:
                sql = 'SELECT c.客户姓名, COUNT(*) AS 贷款笔数, SUM(l.贷款金额) AS 总金额 FROM customers c JOIN loans l ON c.客户编号 = l.客户编号 GROUP BY c.客户姓名 ORDER BY 总金额 DESC LIMIT 10'
            return '', [tc('run_sql', {'sql': sql})]
        # After SQL, submit answer
        last_sql = ''
        last_text = ''
        for m in reversed(tool_results):
            if m.tool_name == 'run_sql':
                raw = ' '.join(c.text for c in m.content if isinstance(c, TextContent))
                try:
                    data = json.loads(raw)
                    last_text = data.get('text') or raw
                    last_sql = data.get('sql') or ''
                except Exception:
                    last_text = raw
                break
        answer = '根据查询结果：\n' + last_text
        return '', [tc('submit_answer', {'answer': answer, 'sql': last_sql or None})]


def mock_stream_fn(mock: MockLLM | None = None) -> Callable[..., Any]:
    state = mock or MockLLM()

    async def stream_fn(model: Model, context: AgentContext, options: SimpleStreamOptions) -> StreamResult:
        text, tool_calls = state.next_assistant(context)
        # If submit_answer already done, just finalize
        if any(isinstance(m, ToolResultMessage) and m.tool_name == 'submit_answer' for m in context.messages):
            text = '已完成回答。'
            tool_calls = []
        events, final = _build_events(model, text, tool_calls)
        stream = _ListStream(events, final)
        return {'events': stream, 'result': stream.result}

    return stream_fn
