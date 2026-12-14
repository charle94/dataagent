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

    @staticmethod
    def estimate_message_tokens(m: Message) -> int:
        """Fast offline token estimator (CJK ~1.5 chars/tok, ASCII ~3.5 chars/tok)."""
        text = (m.content or "") + (m.reasoning_content or "")
        for tc in m.tool_calls or []:
            text += str(tc.name) + json.dumps(tc.arguments, ensure_ascii=False)
        if not text:
            return 16
        cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
        ascii_n = len(text) - cjk
        return max(16, int(cjk / 1.4 + ascii_n / 3.5) + 16)

    def estimate_context_tokens(self) -> int:
        return sum(self.estimate_message_tokens(m) for m in self.messages)

    def compact_if_needed(
        self,
        max_messages: int = 200,
        keep_recent: int = 32,
        *,
        enabled: bool = True,
        context_window: int | None = None,
        reserve_tokens: int = 16_384,
        keep_recent_tokens: int = 32_000,
    ) -> bool:
        """Pi-agent-core style non-destructive token-budget compaction with structured checkpoint."""
        if not enabled:
            return False

        msg_trigger = len(self.messages) > max_messages
        tok_trigger = False
        if context_window is not None and context_window > 0:
            threshold = max(256, context_window - min(max(0, reserve_tokens), context_window // 2))
            tok_trigger = self.estimate_context_tokens() >= threshold

        if not msg_trigger and not tok_trigger:
            return False

        # Backward token walk (Pi-style) when token budget triggered, else message count floor
        if tok_trigger and keep_recent_tokens > 0:
            acc = 0
            split_at = len(self.messages)
            for idx in range(len(self.messages) - 1, -1, -1):
                acc += self.estimate_message_tokens(self.messages[idx])
                split_at = idx
                if acc >= keep_recent_tokens and (len(self.messages) - split_at) >= 4:
                    break
        else:
            keep_n = max(4, min(keep_recent, len(self.messages) - 1))
            split_at = len(self.messages) - keep_n

        # Never split between an assistant tool_call and its corresponding tool result(s)
        while split_at < len(self.messages) and self.messages[split_at].role == "tool":
            split_at += 1
        if split_at <= 1 or split_at >= len(self.messages):
            return False

        older = self.messages[:split_at]
        recent = self.messages[split_at:]

        user_goals: list[str] = []
        verified_notes: list[str] = []
        read_files: list[str] = []
        sql_handles: list[str] = []
        tc_args_map: dict[str, tuple[str, dict[str, Any]]] = {}

        for m in older:
            if m.role == "user" and m.content:
                txt = m.content.strip().replace("\n", " ")
                if txt.startswith("[历史对话压缩摘要"):
                    verified_notes.append(m.content.strip()[:800])
                else:
                    user_goals.append(f"- {txt[:220]}")
            elif m.role == "assistant":
                for tc in m.tool_calls or []:
                    tc_args_map[tc.id] = (tc.name, tc.arguments or {})
                if m.content and not m.tool_calls:
                    verified_notes.append(f"- 助手阶段结论: {m.content.strip().replace(chr(10), ' ')[:260]}")
            elif m.role == "tool" and not m.is_error:
                fn, args = tc_args_map.get(m.tool_call_id or "", (m.tool_name or "", {}))
                if fn == "read_file" and args.get("path"):
                    p_str = str(args["path"])
                    if p_str not in read_files:
                        read_files.append(p_str)
                elif fn == "run_sql":
                    meta = m.meta or {}
                    did = meta.get("dataset_id")
                    sql_snip = " ".join(str(args.get("sql") or "").split())[:90]
                    if did:
                        sql_handles.append(f"- {did} ({meta.get('row_count', '?')}行): {sql_snip}")

        parts = ["[历史对话压缩摘要 — Pi 风格结构化检查点]"]
        if user_goals:
            parts.append("### 用户目标与纠偏原话\n" + "\n".join(user_goals[-8:]))
        if read_files:
            parts.append("### 已查阅文件（无需重复 read_file）\n" + ", ".join(read_files[-12:]))
        if sql_handles:
            parts.append("### 已验证 SQL 与数据集句柄\n" + "\n".join(sql_handles[-8:]))
        if verified_notes:
            parts.append("### 阶段性结论与口径\n" + "\n".join(verified_notes[-6:]))

        summary_text = "\n\n".join(parts)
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
