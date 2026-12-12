"""OpenAI-compatible streaming LLM gateway (reusable client pool, retry, DeepSeek thinking support)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator, Protocol

import httpx

from ..config import ModelConfig
from .types import AgentEvent, Message, ToolCall, ToolSpec

_RETRYABLE_STATUS = {429, 502, 503, 504}


class LLMProvider(Protocol):
    async def stream_turn(
        self,
        system_prompt: str,
        messages: list[Message],
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent | Message]: ...

    async def aclose(self) -> None: ...


def _to_openai_messages(
    system_prompt: str,
    messages: list[Message],
    *,
    require_reasoning_content: bool = False,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system_prompt:
        out.append({"role": "system", "content": system_prompt})
    for m in messages:
        if m.role == "user":
            if m.images:
                parts: list[dict[str, Any]] = []
                if m.content:
                    parts.append({"type": "text", "text": m.content})
                for img in m.images:
                    url = img.get("data_url") or img.get("url")
                    if url:
                        parts.append({"type": "image_url", "image_url": {"url": url}})
                out.append({"role": "user", "content": parts if parts else m.content})
            else:
                out.append({"role": "user", "content": m.content})
        elif m.role == "assistant":
            item: dict[str, Any] = {"role": "assistant", "content": m.content or ""}
            if m.reasoning_content is not None:
                item["reasoning_content"] = m.reasoning_content
            elif require_reasoning_content:
                item["reasoning_content"] = ""
            if m.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for tc in m.tool_calls
                ]
            out.append(item)
        elif m.role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": m.tool_call_id or "",
                    "content": m.content,
                }
            )
    return out


def _to_openai_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        }
        for t in tools
    ]


def _parse_json_args(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except Exception:
        return {"_raw": raw}


class OpenAICompatLLM:
    """True SSE streaming client with persistent httpx pool and transient-error retries."""

    def __init__(self, cfg: ModelConfig, max_retries: int = 2):
        self.cfg = cfg
        self.max_retries = max_retries
        self._client = httpx.AsyncClient(timeout=cfg.timeout_seconds)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = self.cfg.resolve_api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _endpoint(self) -> str:
        base = self.cfg.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def _build_payload(
        self, system_prompt: str, messages: list[Message], tools: list[ToolSpec]
    ) -> dict[str, Any]:
        require_rc = (
            self.cfg.provider_style == "deepseek"
            and self.cfg.thinking_enabled
            and bool(tools)
        )
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": _to_openai_messages(
                system_prompt,
                messages,
                require_reasoning_content=require_rc,
            ),
            "max_tokens": (
                max(self.cfg.max_tokens, 16384)
                if self.cfg.provider_style == "deepseek" and self.cfg.thinking_enabled
                else self.cfg.max_tokens
            ),
            "stream": self.cfg.stream,
        }
        if self.cfg.provider_style == "deepseek":
            if self.cfg.thinking_enabled:
                payload["thinking"] = {"type": "enabled"}
                if self.cfg.reasoning_effort:
                    payload["reasoning_effort"] = self.cfg.reasoning_effort
            else:
                payload["temperature"] = self.cfg.temperature
        else:
            payload["temperature"] = self.cfg.temperature
            if self.cfg.reasoning_effort:
                payload["reasoning_effort"] = self.cfg.reasoning_effort

        if tools:
            payload["tools"] = _to_openai_tools(tools)
            payload["tool_choice"] = "auto"
        return payload

    async def stream_turn(
        self,
        system_prompt: str,
        messages: list[Message],
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent | Message]:
        payload = self._build_payload(system_prompt, messages, tools)
        url = self._endpoint()
        headers = self._headers()

        for attempt in range(self.max_retries + 1):
            emitted_any = False
            try:
                if not self.cfg.stream:
                    resp = await self._client.post(url, headers=headers, json=payload)
                    if resp.status_code in _RETRYABLE_STATUS and attempt < self.max_retries:
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    if resp.status_code >= 400:
                        raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:600]}")
                    data = resp.json()
                    msg_obj = (data.get("choices") or [{}])[0].get("message") or {}
                    content = msg_obj.get("content") or ""
                    reasoning = msg_obj.get("reasoning_content")
                    if reasoning:
                        yield AgentEvent(type="reasoning_delta", data={"delta": reasoning})
                    if content:
                        yield AgentEvent(type="text_delta", data={"delta": content})
                    tcs = [
                        ToolCall(
                            id=tc.get("id") or f"call_{uuid.uuid4().hex[:10]}",
                            name=(tc.get("function") or {}).get("name") or "",
                            arguments=_parse_json_args((tc.get("function") or {}).get("arguments") or ""),
                        )
                        for tc in (msg_obj.get("tool_calls") or [])
                    ]
                    yield Message(role="assistant", content=content, reasoning_content=reasoning, tool_calls=tcs)
                    return

                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                tc_acc: dict[int, dict[str, str]] = {}

                async with self._client.stream("POST", url, headers=headers, json=payload) as resp:
                    if resp.status_code in _RETRYABLE_STATUS and attempt < self.max_retries:
                        await resp.aread()
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        raise RuntimeError(f"LLM HTTP {resp.status_code}: {body[:600]}")
                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except ValueError:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        r_delta = delta.get("reasoning_content")
                        if r_delta:
                            emitted_any = True
                            reasoning_parts.append(r_delta)
                            yield AgentEvent(type="reasoning_delta", data={"delta": r_delta})
                        c_delta = delta.get("content")
                        if c_delta:
                            emitted_any = True
                            content_parts.append(c_delta)
                            yield AgentEvent(type="text_delta", data={"delta": c_delta})
                        for tc_delta in delta.get("tool_calls") or []:
                            emitted_any = True
                            idx = int(tc_delta.get("index", 0))
                            slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc_delta.get("id"):
                                slot["id"] = tc_delta["id"]
                            fn = tc_delta.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]

                tcs = [
                    ToolCall(
                        id=slot["id"] or f"call_{uuid.uuid4().hex[:10]}",
                        name=slot["name"],
                        arguments=_parse_json_args(slot["arguments"]),
                    )
                    for _, slot in sorted(tc_acc.items())
                    if slot["name"]
                ]
                yield Message(
                    role="assistant",
                    content="".join(content_parts),
                    reasoning_content="".join(reasoning_parts) if reasoning_parts else None,
                    tool_calls=tcs,
                )
                return
            except httpx.TransportError:
                if not emitted_any and attempt < self.max_retries:
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                raise


class ScriptedLLM:
    """Deterministic multi-step LLM for automated end-to-end tests."""

    def __init__(self, turns: list[Message]):
        self._turns = list(turns)
        self.calls: list[list[Message]] = []

    async def aclose(self) -> None:
        return None

    async def stream_turn(
        self,
        system_prompt: str,
        messages: list[Message],
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent | Message]:
        self.calls.append(list(messages))
        if not self._turns:
            msg = Message(role="assistant", content="(scripted turns exhausted)")
        else:
            msg = self._turns.pop(0)
        if msg.reasoning_content:
            yield AgentEvent(type="reasoning_delta", data={"delta": msg.reasoning_content})
        if msg.content:
            yield AgentEvent(type="text_delta", data={"delta": msg.content})
        yield msg
