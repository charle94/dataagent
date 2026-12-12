"""Append-only JSONL session persistence and non-destructive context compaction."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .types import Message


class SessionLog:
    """Append-only JSONL log. Compaction writes a summary entry without deleting history."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.messages: list[Message] = []
        if self.path and self.path.exists():
            self._load()

    def _load(self) -> None:
        assert self.path is not None
        loaded: list[Message] = []
        for raw in self.path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            kind = rec.get("kind")
            if kind == "message":
                loaded.append(Message.model_validate(rec["payload"]))
            elif kind == "compaction":
                # Keep summary message + any messages appended after compaction
                summary = Message(role="user", content=rec["summary"])
                keep_ids = set(rec.get("kept_indices") or [])
                kept = [m for idx, m in enumerate(loaded) if idx in keep_ids]
                loaded = [summary, *kept]
        self.messages = loaded

    def _append_record(self, rec: dict[str, Any]) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.time(), **rec}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def append(self, msg: Message) -> None:
        self.messages.append(msg)
        self._append_record({"kind": "message", "payload": msg.model_dump()})

    def clear(self) -> None:
        self.messages.clear()
        if self.path and self.path.exists():
            self.path.unlink()

    def compact_if_needed(self, max_messages: int = 40, keep_recent: int = 12) -> bool:
        """Non-destructive compaction: summarize older turns into a single context block."""
        if len(self.messages) <= max_messages:
            return False
        keep_recent = max(4, min(keep_recent, len(self.messages) - 1))
        split_at = len(self.messages) - keep_recent
        # Ensure we don't split right between an assistant tool_call and its tool result
        while split_at < len(self.messages) and self.messages[split_at].role == "tool":
            split_at += 1
        if split_at <= 1:
            return False

        older = self.messages[:split_at]
        recent = self.messages[split_at:]
        summary_lines = ["[历史对话压缩摘要 — 保留关键结论与已验证口径]"]
        for m in older:
            if m.role == "user" and m.content:
                summary_lines.append(f"- 用户: {m.content[:180]}")
            elif m.role == "assistant" and m.content:
                summary_lines.append(f"- 助手: {m.content[:240]}")
            elif m.role == "tool" and m.tool_name == "run_sql" and not m.is_error:
                summary_lines.append(f"- 已执行 SQL 成功（摘要略）")
        summary_text = "\n".join(summary_lines[:30])
        kept_indices = list(range(split_at, len(self.messages)))
        self._append_record({"kind": "compaction", "summary": summary_text, "kept_indices": kept_indices})
        self.messages = [Message(role="user", content=summary_text), *recent]
        return True

    def build_llm_messages(self, keep_full_recent_turns: int = 2) -> list[Message]:
        """View-only projection for LLM: fold older large run_sql previews into 1-line data handles."""
        # Find indices of assistant messages that issued tool_calls
        tool_turn_starts = [
            idx for idx, m in enumerate(self.messages) if m.role == "assistant" and m.tool_calls
        ]
        if len(tool_turn_starts) <= keep_full_recent_turns:
            return list(self.messages)

        cutoff_idx = tool_turn_starts[-keep_full_recent_turns]
        projected: list[Message] = []
        for idx, m in enumerate(self.messages):
            if idx < cutoff_idx and m.role == "user" and m.images:
                names = ", ".join(str(im.get("name") or "image") for im in m.images)
                note = f"{m.content}\n[历史图片已折叠: {names}]" if m.content else f"[历史图片已折叠: {names}]"
                projected.append(m.model_copy(update={"content": note, "images": []}))
                continue
            if idx < cutoff_idx and m.role == "tool" and not m.is_error and m.tool_name == "run_sql":
                meta = m.meta or {}
                if meta.get("is_profile"):
                    tbl = meta.get("table") or "table"
                    projected.append(
                        m.model_copy(
                            update={"content": f"[folded: DESCRIBE {tbl} | 已固定至 working_state]"}
                        )
                    )
                    continue
                row_count = int(meta.get("row_count") or 0)
                cache_path = meta.get("cache_path")
                if cache_path and (row_count > 5 or len(m.content) > 600):
                    did = meta.get("dataset_id") or "ds"
                    cols = meta.get("columns") or []
                    cols_str = ",".join(str(c) for c in cols[:12])
                    if len(cols) > 12:
                        cols_str += f",…(+{len(cols) - 12})"
                    projected.append(
                        m.model_copy(
                            update={
                                "content": f"[folded: {did} | {row_count}行 | cols: {cols_str} | path: {cache_path}]"
                            }
                        )
                    )
                    continue
            projected.append(m)
        return projected
