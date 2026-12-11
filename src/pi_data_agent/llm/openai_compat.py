"""OpenAI-compatible chat client and pi-agent-core StreamFn."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Callable

import httpx

from pi_agent_core import (
    AgentContext,
    AssistantMessage,
    Model,
    SimpleStreamOptions,
    StreamDoneEvent,
    StreamErrorEvent,
    StreamResult,
    StreamStartEvent,
    StreamTextDeltaEvent,
    StreamTextEndEvent,
    StreamTextStartEvent,
    StreamToolCallDeltaEvent,
    StreamToolCallEndEvent,
    StreamToolCallStartEvent,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)

from ..config import ModelConfig


class OpenAICompatClient:
    def __init__(self, cfg: ModelConfig):
        self.cfg = cfg
        # DeepSeek thinking mode: must echo reasoning_content on later turns with tools.
        # pi-agent-core AssistantMessage has no such field, so cache here.
        self._reasoning_by_key: dict[str, str] = {}

    def _headers(self) -> dict[str, str]:
        headers = {'Content-Type': 'application/json'}
        key = self.cfg.resolve_api_key()
        if key:
            headers['Authorization'] = 'Bearer ' + key
        return headers

    def _url(self, path: str) -> str:
        base = self.cfg.base_url.rstrip('/')
        # Accept both https://api.deepseek.com and .../v1
        if not path.startswith('/'):
            path = '/' + path
        return base + path

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'model': self.cfg.model,
            'messages': messages,
            'max_tokens': self.cfg.max_tokens,
        }
        # Thinking mode ignores temperature; only send when thinking disabled
        if not (self.cfg.thinking_enabled and self.cfg.reasoning_effort):
            payload['temperature'] = self.cfg.temperature
        if self.cfg.reasoning_effort:
            payload['reasoning_effort'] = self.cfg.reasoning_effort
        if self.cfg.thinking_enabled:
            payload['thinking'] = {'type': 'enabled'}
        elif self.cfg.thinking_enabled is False:
            payload['thinking'] = {'type': 'disabled'}
        if tools:
            payload['tools'] = tools
            payload['tool_choice'] = 'auto'
        async with httpx.AsyncClient(timeout=self.cfg.timeout_seconds) as client:
            resp = await client.post(self._url('/chat/completions'), headers=self._headers(), json=payload)
            if resp.status_code >= 400:
                # Do not include auth headers; body may help debug without secrets
                raise RuntimeError('LLM HTTP %s: %s' % (resp.status_code, resp.text[:800]))
            return resp.json()

    def remember_reasoning(self, tool_calls: list[ToolCall], text: str, reasoning: str | None) -> None:
        if reasoning is None:
            return
        self._reasoning_by_key[_assistant_key_from_parts(tool_calls, text)] = reasoning

    def lookup_reasoning(self, msg: AssistantMessage) -> str | None:
        return self._reasoning_by_key.get(_assistant_key_from_message(msg))


def _assistant_key_from_parts(tool_calls: list[ToolCall], text: str) -> str:
    ids = [tc.id for tc in tool_calls]
    if ids:
        return 'tc:' + ','.join(ids)
    digest = hashlib.sha1((text or '').encode('utf-8')).hexdigest()[:16]
    return 'tx:' + digest


def _assistant_key_from_message(msg: AssistantMessage) -> str:
    tool_calls = [c for c in msg.content if isinstance(c, ToolCall)]
    texts = [c.text for c in msg.content if isinstance(c, TextContent)]
    return _assistant_key_from_parts(tool_calls, '\n'.join(texts))


def _convert_messages(context: AgentContext, client: OpenAICompatClient) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if context.system_prompt:
        out.append({'role': 'system', 'content': context.system_prompt})
    for msg in context.messages:
        if isinstance(msg, UserMessage):
            texts = [c.text for c in msg.content if isinstance(c, TextContent)]
            out.append({'role': 'user', 'content': '\n'.join(texts)})
        elif isinstance(msg, AssistantMessage):
            content_parts: list[str] = []
            tool_calls = []
            for c in msg.content:
                if isinstance(c, TextContent):
                    content_parts.append(c.text)
                elif isinstance(c, ToolCall):
                    tool_calls.append({
                        'id': c.id,
                        'type': 'function',
                        'function': {
                            'name': c.name,
                            'arguments': json.dumps(c.arguments or {}, ensure_ascii=False),
                        },
                    })
            text = ''.join(content_parts)
            item: dict[str, Any] = {'role': 'assistant', 'content': text or None}
            reasoning = client.lookup_reasoning(msg)
            if reasoning is not None:
                item['reasoning_content'] = reasoning
            if tool_calls:
                item['tool_calls'] = tool_calls
            out.append(item)
        elif isinstance(msg, ToolResultMessage):
            texts = [c.text for c in msg.content if isinstance(c, TextContent)]
            out.append({'role': 'tool', 'tool_call_id': msg.tool_call_id, 'content': '\n'.join(texts)})
    return out


def _tools_to_openai(context: AgentContext) -> list[dict[str, Any]]:
    tools = []
    for t in context.tools or []:
        params = t.parameters
        if hasattr(params, 'model_dump'):
            schema = params.model_dump()
        elif isinstance(params, dict):
            schema = params
        else:
            schema = {'type': 'object', 'properties': {}}
        tools.append({
            'type': 'function',
            'function': {
                'name': t.name,
                'description': t.description or '',
                'parameters': schema,
            },
        })
    return tools


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _extract_text_tool_calls(text: str) -> tuple[str, list[ToolCall]]:
    """Fallback: some models emit tool calls as XML/JSON in content."""
    if not text:
        return '', []
    tool_calls: list[ToolCall] = []
    cleaned = text

    # <tool_call>{"name":...} or <tool_call>name\nargs
    patterns = [
        re.compile(r'<tool_call>\s*(\{.*?\})\s*</tool_call>', re.DOTALL),
        re.compile(r'```(?:json)?\s*(\{\s*"name"\s*:.*?\})\s*```', re.DOTALL),
    ]
    for pat in patterns:
        for m in pat.finditer(text):
            try:
                obj = json.loads(m.group(1))
            except Exception:  # noqa: BLE001
                continue
            name = obj.get('name') or (obj.get('function') or {}).get('name')
            args = obj.get('arguments') or obj.get('parameters') or obj.get('args') or {}
            if isinstance(args, str):
                args = _parse_args(args)
            if name:
                tool_calls.append(ToolCall(id='call_' + uuid.uuid4().hex[:12], name=name, arguments=args or {}))
                cleaned = cleaned.replace(m.group(0), '')
    return cleaned.strip(), tool_calls


class _ListStream:
    def __init__(self, events: list[Any], final: AssistantMessage):
        self._events = events
        self._final = final
        self._i = 0

    def __aiter__(self) -> '_ListStream':
        return self

    async def __anext__(self) -> Any:
        if self._i >= len(self._events):
            raise StopAsyncIteration
        ev = self._events[self._i]
        self._i += 1
        return ev

    async def result(self) -> AssistantMessage:
        return self._final


def _build_events(model: Model, text: str, tool_calls: list[ToolCall]) -> tuple[list[Any], AssistantMessage]:
    content_blocks: list[Any] = []
    if text:
        content_blocks.append(TextContent(text=text))
    content_blocks.extend(tool_calls)
    stop = 'toolUse' if tool_calls else 'stop'
    final = AssistantMessage(
        content=content_blocks,
        stop_reason=stop,
        api=model.api,
        provider=model.provider,
        model=model.id,
    )
    events: list[Any] = [StreamStartEvent(partial=final.model_copy(deep=True))]
    partial = AssistantMessage(content=[], api=model.api, provider=model.provider, model=model.id, stop_reason=stop)
    if text:
        partial.content.append(TextContent(text=text))
        events.append(StreamTextStartEvent(content_index=0, partial=partial.model_copy(deep=True)))
        events.append(StreamTextDeltaEvent(content_index=0, delta=text, partial=partial.model_copy(deep=True)))
        events.append(StreamTextEndEvent(content_index=0, content=text, partial=partial.model_copy(deep=True)))
    for tc in tool_calls:
        content_index = len(partial.content)
        partial.content.append(tc)
        args_json = json.dumps(tc.arguments or {}, ensure_ascii=False)
        events.append(StreamToolCallStartEvent(content_index=content_index, partial=partial.model_copy(deep=True)))
        events.append(StreamToolCallDeltaEvent(content_index=content_index, delta=args_json, partial=partial.model_copy(deep=True)))
        events.append(StreamToolCallEndEvent(content_index=content_index, tool_call=tc, partial=partial.model_copy(deep=True)))
    events.append(StreamDoneEvent(reason=stop, message=final))
    return events, final


def make_stream_fn(cfg: ModelConfig) -> Callable[..., Any]:
    client = OpenAICompatClient(cfg)

    async def stream_fn(model: Model, context: AgentContext, options: SimpleStreamOptions) -> StreamResult:
        messages = _convert_messages(context, client)
        tools = _tools_to_openai(context)
        try:
            data = await client.chat(messages, tools=tools or None)
            choice = (data.get('choices') or [{}])[0]
            message = choice.get('message') or {}
            text = message.get('content') or ''
            reasoning = message.get('reasoning_content')
            tool_calls: list[ToolCall] = []
            for tc in message.get('tool_calls') or []:
                fn = tc.get('function') or {}
                name = fn.get('name') or ''
                args = _parse_args(fn.get('arguments'))
                tid = tc.get('id') or ('call_' + uuid.uuid4().hex[:12])
                tool_calls.append(ToolCall(id=tid, name=name, arguments=args))
            if not tool_calls and text:
                text, parsed = _extract_text_tool_calls(text)
                tool_calls.extend(parsed)
            client.remember_reasoning(tool_calls, text or '', reasoning)
            events, final = _build_events(model, text or '', tool_calls)
            # Re-key after final message identity is known
            if reasoning is not None:
                client._reasoning_by_key[_assistant_key_from_message(final)] = reasoning
            stream = _ListStream(events, final)
            return {'events': stream, 'result': stream.result}
        except Exception as e:  # noqa: BLE001
            err_msg = AssistantMessage(
                content=[TextContent(text='LLM error: ' + str(e))],
                stop_reason='error',
                api=model.api,
                provider=model.provider,
                model=model.id,
                error_message=str(e),
            )
            events = [
                StreamStartEvent(partial=err_msg.model_copy(deep=True)),
                StreamErrorEvent(reason='error', error=err_msg),
            ]
            stream = _ListStream(events, err_msg)
            return {'events': stream, 'result': stream.result}

    return stream_fn


def make_llm_fn(cfg: ModelConfig):
    client = OpenAICompatClient(cfg)

    async def llm(system: str, user: str) -> str:
        data = await client.chat([
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': user},
        ])
        choice = (data.get('choices') or [{}])[0]
        msg = choice.get('message') or {}
        return msg.get('content') or ''

    return llm
