"""Minimalist pi-agent-core style Agent event loop (subscribe, steer, follow_up, hooks)."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

from .llm import LLMProvider
from .session import SessionLog
from .types import AgentEvent, Message, ToolCall, ToolResult, ToolSpec


@dataclass
class HookDecision:
    allow: bool = True
    reason: str | None = None
    modified_args: dict[str, Any] | None = None


BeforeToolHook = Callable[[ToolCall, dict[str, Any]], Awaitable[HookDecision] | HookDecision]
AfterToolHook = Callable[[ToolCall, ToolResult, dict[str, Any]], Awaitable[None] | None]
EventListener = Callable[[AgentEvent], None]


class AgentLoop:
    """pi-agent-core style stateful Agent runtime with streaming events, hooks, steer & follow_up."""

    def __init__(
        self,
        llm: LLMProvider,
        tools: list[ToolSpec],
        system_prompt_fn: Callable[[], str],
        session: SessionLog | None = None,
        before_tool_call: BeforeToolHook | None = None,
        after_tool_call: AfterToolHook | None = None,
        max_tool_calls_per_turn: int = 20,
        max_context_messages: int = 200,
        compact_keep_recent: int = 32,
        compaction_enabled: bool = True,
        context_window: int | None = 256_000,
        reserve_tokens: int = 16_384,
        keep_recent_tokens: int = 32_000,
    ):
        self.llm = llm
        self.tools = {t.name: t for t in tools}
        self._tool_list = list(tools)
        self.system_prompt_fn = system_prompt_fn
        self.session = session or SessionLog()
        self.before_tool_call = before_tool_call
        self.after_tool_call = after_tool_call
        self.max_tool_calls_per_turn = max_tool_calls_per_turn
        self.max_context_messages = max_context_messages
        self.compact_keep_recent = compact_keep_recent
        self.compaction_enabled = compaction_enabled
        self.context_window = context_window
        self.reserve_tokens = reserve_tokens
        self.keep_recent_tokens = keep_recent_tokens
        self._steering_queue: deque[str] = deque()
        self._follow_up_queue: deque[str] = deque()
        self._listeners: list[EventListener] = []

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        """Subscribe to AgentEvent notifications; returns an unsubscribe callback."""
        self._listeners.append(listener)

        def _unsub() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _unsub

    def _emit(self, event: AgentEvent) -> AgentEvent:
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:
                pass
        return event

    def steer(self, text: str) -> None:
        """Interrupt/guide the agent before the next LLM step in the current turn."""
        if text.strip():
            self._steering_queue.append(text.strip())

    def follow_up(self, text: str) -> None:
        """Queue a follow-up user turn to execute automatically after the current turn finishes."""
        if text.strip():
            self._follow_up_queue.append(text.strip())

    def reset(self) -> None:
        self.session.clear()
        self._steering_queue.clear()
        self._follow_up_queue.clear()

    async def run_turn(
        self,
        user_input: str,
        images: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Run one turn (plus any queued follow_up turns), yielding real-time AgentEvents."""
        pending_inputs: deque[tuple[str, list[dict[str, Any]]]] = deque([(user_input, list(images or []))])

        while pending_inputs:
            current_input, current_images = pending_inputs.popleft()
            self.session.append(Message(role="user", content=current_input, images=current_images))
            yield self._emit(
                AgentEvent(
                    type="turn_start",
                    data={"user_input": current_input, "image_count": len(current_images)},
                )
            )

            turn_state: dict[str, Any] = {"tool_calls": 0, "sql_calls": 0, "ontology_writes": 0}

            while True:
                if self.session.compact_if_needed(
                    max_messages=self.max_context_messages,
                    keep_recent=self.compact_keep_recent,
                    enabled=self.compaction_enabled,
                    context_window=self.context_window,
                    reserve_tokens=self.reserve_tokens,
                    keep_recent_tokens=self.keep_recent_tokens,
                ):
                    yield self._emit(
                        AgentEvent(
                            type="compaction",
                            data={"remaining_messages": len(self.session.messages)},
                        )
                    )

                while self._steering_queue:
                    steer_msg = self._steering_queue.popleft()
                    self.session.append(Message(role="user", content=f"[实时补充指示] {steer_msg}"))

                system_prompt = self.system_prompt_fn()
                assistant_msg: Message | None = None

                try:
                    async for item in self.llm.stream_turn(
                        system_prompt=system_prompt,
                        messages=self.session.build_llm_messages(),
                        tools=self._tool_list,
                    ):
                        if isinstance(item, AgentEvent):
                            yield self._emit(item)
                        elif isinstance(item, Message):
                            assistant_msg = item
                except Exception as e:
                    err_text = f"模型调用失败: {e}"
                    yield self._emit(AgentEvent(type="error", data={"error": err_text}))
                    yield self._emit(
                        AgentEvent(type="turn_end", data={"answer": err_text, "turn_state": turn_state})
                    )
                    return

                if assistant_msg is None:
                    assistant_msg = Message(role="assistant", content="")
                self.session.append(assistant_msg)

                if not assistant_msg.tool_calls:
                    if not (assistant_msg.content or "").strip() and not turn_state.get("empty_answer_retried"):
                        turn_state["empty_answer_retried"] = True
                        self.session.append(
                            Message(
                                role="user",
                                content=(
                                    "你上一条回复的正文为空（可能是思考过程耗尽了输出长度）。"
                                    "请不要再调用工具或展开长推理，直接用简洁清晰的文字输出最终结论与关键数据。"
                                ),
                            )
                        )
                        retry_msg: Message | None = None
                        try:
                            async for item in self.llm.stream_turn(
                                system_prompt=system_prompt,
                                messages=self.session.build_llm_messages(),
                                tools=[],
                            ):
                                if isinstance(item, AgentEvent):
                                    yield self._emit(item)
                                elif isinstance(item, Message):
                                    retry_msg = item
                        except Exception as e:
                            retry_msg = Message(role="assistant", content=f"收尾总结失败: {e}")
                        if retry_msg is not None:
                            self.session.append(retry_msg)
                            assistant_msg = retry_msg

                    yield self._emit(
                        AgentEvent(
                            type="turn_end",
                            data={"answer": assistant_msg.content, "turn_state": turn_state},
                        )
                    )
                    break

                # Phase 1: gate & budget check each tool call in order; collect approved calls
                approved: list[tuple[ToolCall, ToolSpec, dict[str, Any]]] = []
                for tc in assistant_msg.tool_calls:
                    is_ontology_draft_write = (
                        tc.name == "write_file"
                        and str(tc.arguments.get("path") or "").replace("\\", "/").lstrip("./").startswith("ontology/drafts/")
                    )
                    if is_ontology_draft_write and turn_state["ontology_writes"] < 3:
                        turn_state["ontology_writes"] += 1
                    else:
                        turn_state["tool_calls"] += 1
                    if not (is_ontology_draft_write and turn_state["ontology_writes"] <= 3) and turn_state["tool_calls"] > self.max_tool_calls_per_turn:
                        res = ToolResult(
                            content=(
                                f"已达到单轮主工具调用上限（{self.max_tool_calls_per_turn} 次），请基于已有结果直接作答"
                                "（如本次新发现了关键表结构或踩坑经验，仍可额外调用 write_file 沉淀到 ontology/drafts/）。"
                            ),
                            is_error=True,
                        )
                        self.session.append(
                            Message(
                                role="tool",
                                content=res.content,
                                tool_call_id=tc.id,
                                tool_name=tc.name,
                                is_error=True,
                            )
                        )
                        yield self._emit(
                            AgentEvent(type="tool_blocked", data={"tool": tc.name, "reason": res.content})
                        )
                        continue

                    spec = self.tools.get(tc.name)
                    if spec is None:
                        res = ToolResult(
                            content=f"未知工具: {tc.name}。可用工具: {', '.join(self.tools)}",
                            is_error=True,
                        )
                        self.session.append(
                            Message(
                                role="tool",
                                content=res.content,
                                tool_call_id=tc.id,
                                tool_name=tc.name,
                                is_error=True,
                            )
                        )
                        yield self._emit(
                            AgentEvent(
                                type="tool_end",
                                data={"tool": tc.name, "is_error": True, "result": res.content},
                            )
                        )
                        continue

                    args = dict(tc.arguments)
                    if self.before_tool_call is not None:
                        dec = self.before_tool_call(tc, turn_state)
                        if hasattr(dec, "__await__"):
                            dec = await dec  # type: ignore[misc]
                        if not dec.allow:
                            reason = dec.reason or "工具调用被安全护栏拦截"
                            res = ToolResult(content=reason, is_error=True)
                            self.session.append(
                                Message(
                                    role="tool",
                                    content=res.content,
                                    tool_call_id=tc.id,
                                    tool_name=tc.name,
                                    is_error=True,
                                )
                            )
                            yield self._emit(
                                AgentEvent(
                                    type="tool_blocked",
                                    data={"id": tc.id, "tool": tc.name, "args": args, "reason": reason},
                                )
                            )
                            continue
                        if dec.modified_args is not None:
                            args = dec.modified_args

                    approved.append((tc, spec, args))

                # Phase 2: execute approved calls (concurrently when all are read-only)
                readonly_names = {"run_sql", "rg", "read_file"}
                can_parallel = len(approved) > 1 and all(tc.name in readonly_names for tc, _, _ in approved)

                for tc, _, args in approved:
                    yield self._emit(AgentEvent(type="tool_start", data={"id": tc.id, "tool": tc.name, "args": args}))

                async def _exec_one(spec: ToolSpec, args: dict[str, Any]) -> ToolResult:
                    try:
                        return await spec.execute(args)
                    except Exception as e:
                        return ToolResult(content=f"工具执行异常: {e}", is_error=True)

                if can_parallel:
                    results = list(await asyncio.gather(*(_exec_one(spec, args) for _, spec, args in approved)))
                else:
                    results = []
                    for _, spec, args in approved:
                        results.append(await _exec_one(spec, args))

                for (tc, _, _), res in zip(approved, results):
                    if self.after_tool_call is not None:
                        cb = self.after_tool_call(tc, res, turn_state)
                        if hasattr(cb, "__await__"):
                            await cb  # type: ignore[misc]

                    self.session.append(
                        Message(
                            role="tool",
                            content=res.content,
                            tool_call_id=tc.id,
                            tool_name=tc.name,
                            is_error=res.is_error,
                            meta=res.meta,
                        )
                    )
                    yield self._emit(
                        AgentEvent(
                            type="tool_end",
                            data={
                                "id": tc.id,
                                "tool": tc.name,
                                "is_error": res.is_error,
                                "preview": res.content[:400],
                                "meta": res.meta,
                            },
                        )
                    )

            while self._follow_up_queue:
                pending_inputs.append((self._follow_up_queue.popleft(), []))
