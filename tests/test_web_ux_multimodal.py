"""Tests for multimodal image input, drag-drop data/SQL upload, and ontology turn metadata."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import AsyncIterator

from starlette.testclient import TestClient

from dataagent.config import ProjectConfig
from dataagent.kernel.llm import _to_openai_messages
from dataagent.kernel.session import SessionLog
from dataagent.kernel.types import AgentEvent, Message, ToolCall, ToolSpec
from dataagent.runtime import DataAgent
from dataagent.web import create_web_app


_TINY_PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_openai_multimodal_message_encoding_and_folding():
    msgs = [
        Message(role="user", content="看看这张图", images=[{"name": "chart.png", "data_url": _TINY_PNG_DATA_URL}]),
        Message(role="assistant", content="好的"),
    ]
    encoded = _to_openai_messages("sys", msgs)
    assert encoded[0] == {"role": "system", "content": "sys"}
    user_content = encoded[1]["content"]
    assert isinstance(user_content, list)
    assert user_content[0] == {"type": "text", "text": "看看这张图"}
    assert user_content[1] == {"type": "image_url", "image_url": {"url": _TINY_PNG_DATA_URL}}

    # Verify SessionLog folds older images while keeping recent ones
    log = SessionLog()
    log.append(Message(role="user", content="第一张", images=[{"name": "old.png", "data_url": _TINY_PNG_DATA_URL}]))
    for idx in range(3):
        log.append(
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id=f"c{idx}", name="run_sql", arguments={"sql": "SELECT 1"})],
            )
        )
        log.append(Message(role="tool", tool_call_id=f"c{idx}", tool_name="run_sql", content="ok"))
    projected = log.build_llm_messages(keep_full_recent_turns=2)
    assert projected[0].images == []
    assert "历史图片已折叠: old.png" in projected[0].content


def test_api_data_upload_csv_and_sql(tmp_path: Path):
    (tmp_path / "data").mkdir()
    (tmp_path / "history").mkdir()
    cfg = ProjectConfig(project_dir=str(tmp_path))
    app = create_web_app(cfg)

    csv_b64 = base64.b64encode(b"id,amount\n1,100\n2,250\n").decode()
    sql_b64 = base64.b64encode(b"SELECT id, amount FROM sales_upload;\n").decode()

    with TestClient(app) as client:
        resp = client.post(
            "/api/data/upload",
            json={
                "files": [
                    {"name": "../sales_upload.csv", "content_base64": csv_b64},
                    {"name": "q1_metric.sql", "content_base64": sql_b64},
                    {"name": "evil.exe", "content_base64": csv_b64},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        uploaded_paths = {u["path"] for u in data["uploaded"]}
        assert "data/sales_upload.csv" in uploaded_paths
        assert "history/q1_metric.sql" in uploaded_paths
        assert "evil.exe" in data["skipped"]
        assert "sales_upload" in data["tables"]
        assert (tmp_path / "data" / "sales_upload.csv").is_file()
        assert (tmp_path / "history" / "q1_metric.sql").is_file()


class _FakeVisionLLM:
    def __init__(self) -> None:
        self.seen_images: list[dict] = []

    async def stream_turn(
        self,
        system_prompt: str,
        messages: list[Message],
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent | Message]:
        for m in messages:
            if m.role == "user" and m.images:
                self.seen_images.extend(m.images)
        yield AgentEvent(type="text_delta", data={"delta": "已识别图片"})
        yield Message(role="assistant", content="已识别图片")

    async def aclose(self) -> None:
        return None


def test_runtime_stream_images_and_ontology_metadata(tmp_path: Path):
    import asyncio

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "orders.csv").write_text("id,amt\n1,50\n", encoding="utf-8")
    cert_dir = tmp_path / "ontology" / "certified"
    cert_dir.mkdir(parents=True)
    (cert_dir / "table_orders.yaml").write_text(
        "table: orders\nstatus: certified\ndescription: 订单明细表\ncolumns:\n  - name: id\n  - name: amt\n",
        encoding="utf-8",
    )

    cfg = ProjectConfig(project_dir=str(tmp_path))
    llm = _FakeVisionLLM()
    agent = DataAgent(cfg=cfg, llm=llm, persist_session=False)

    async def _run():
        events = []
        async for ev in agent.stream(
            "看看 orders 这张截图",
            images=[{"name": "shot.png", "data_url": _TINY_PNG_DATA_URL}],
        ):
            events.append(ev)
        await agent.aclose()
        return events

    events = asyncio.run(_run())
    assert len(llm.seen_images) == 1
    assert llm.seen_images[0]["name"] == "shot.png"
    turn_end = [e for e in events if e.type == "turn_end"][-1]
    assert turn_end.data["certified_hits"] >= 1
    assert any(e["path"] == "certified/table_orders.yaml" for e in turn_end.data["certified_entries"])
    assert turn_end.data["new_drafts"] == []
