"""Core typed data structures for the minimalist Agent kernel."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    images: list[dict[str, Any]] = Field(default_factory=list)
    reasoning_content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    is_error: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    content: str
    is_error: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    execute: Callable[[dict[str, Any]], Awaitable[ToolResult]]


@dataclass
class AgentEvent:
    type: Literal[
        "turn_start",
        "reasoning_delta",
        "text_delta",
        "tool_start",
        "tool_blocked",
        "tool_end",
        "compaction",
        "turn_end",
        "error",
    ]
    data: dict[str, Any] = field(default_factory=dict)
