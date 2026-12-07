"""Unit tests for the structured Codex app-server adapter."""
from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from structured import AppServerClient, attachment_path, clean_user_text, normalize_thread  # noqa: E402


def sample_thread(turns: int = 2) -> dict:
    items = [
        {"type": "userMessage", "id": "u1", "content": [
            {"type": "text", "text": "帮我看一下这个报错"},
            {"type": "localImage", "path": "C:/tmp/shot.png"},
        ]},
        {"type": "agentMessage", "id": "a1", "phase": "analysis",
         "text": "先确认异常堆栈的来源。"},
        {"type": "commandExecution", "id": "c1", "command": "python -m pytest",
         "status": "completed", "durationMs": 1200},
        {"type": "mcpToolCall", "id": "m1", "server": "files", "tool": "read",
         "status": "completed", "durationMs": 30},
        {"type": "agentMessage", "id": "a2", "phase": "final",
         "text": "问题在 **第 3 行**，改成 `open(..., encoding='utf-8')`。"},
    ]
    return {
        "id": "thread-1", "name": "报错排查", "cwd": "C:/repo",
        "updatedAt": 1796490000,
        "turns": [{"id": f"t{i}", "status": "completed", "durationMs": 5000,
                   "items": items if i == turns - 1 else []} for i in range(turns)],
    }


class NormalizeTests(unittest.TestCase):
    def test_maps_messages_and_activity(self) -> None:
        snapshot = normalize_thread(sample_thread())
        messages = snapshot["messages"]
        self.assertEqual(snapshot["title"], "报错排查")
        self.assertEqual(snapshot["threadId"], "thread-1")
        self.assertEqual([m["role"] for m in messages],
                         ["user", "assistant", "assistant", "assistant", "assistant"])
        self.assertEqual(messages[0]["attachments"][0]["kind"], "image")
        self.assertEqual(messages[1]["channel"], "reasoning")
        self.assertEqual(messages[2]["channel"], "activity")
        self.assertEqual(messages[3]["channel"], "activity")
        self.assertIn("运行命令", messages[2]["text"])
        self.assertEqual(messages[2]["work"]["durationMs"], 1200)
        self.assertIn("使用工具", messages[3]["text"])
        self.assertEqual(messages[4]["blocks"][0]["kind"], "paragraph")
        self.assertTrue(any(run.get("inlineCode") for block in messages[4]["blocks"]
                            for run in block.get("runs", [])))

    def test_bounds_turns_and_marks_truncated(self) -> None:
        snapshot = normalize_thread(sample_thread(turns=12), max_turns=8)
        self.assertTrue(snapshot["truncated"])
        self.assertEqual(len(snapshot["messages"]), 5)

    def test_pages_backwards_by_turn_id(self) -> None:
        thread = {"id": "t", "turns": [
            {"id": f"t{i}", "status": "completed", "items": [
                {"type": "agentMessage", "id": f"a{i}", "text": f"第 {i} 轮"}]}
            for i in range(20)]}
        latest = normalize_thread(thread, max_turns=8)
        self.assertEqual([m["id"] for m in latest["messages"]],
                         [f"a{i}" for i in range(12, 20)])
        self.assertEqual(latest["historyBefore"], "t12")
        self.assertTrue(latest["truncated"])
        older = normalize_thread(thread, max_turns=8, before="t12")
        self.assertEqual([m["id"] for m in older["messages"]],
                         [f"a{i}" for i in range(4, 12)])
        self.assertEqual(older["historyBefore"], "t4")
        first = normalize_thread(thread, max_turns=8, before="t4")
        self.assertEqual([m["id"] for m in first["messages"]],
                         [f"a{i}" for i in range(0, 4)])
        self.assertFalse(first.get("historyBefore"))
        self.assertFalse(first["truncated"])

    def test_generated_image_becomes_an_attachment(self) -> None:
        thread = {"id": "t", "turns": [{"id": "t0", "status": "completed", "items": [
            {"type": "imageGeneration", "id": "img-1", "status": "completed",
             "savedPath": "C:/tmp/generated.png", "revisedPrompt": "draw"},
        ]}]}
        messages = normalize_thread(thread)["messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["channel"], "image")
        attachment = messages[0]["attachments"][0]
        self.assertEqual((attachment["itemId"], attachment["index"]), ("img-1", 0))
        self.assertEqual(attachment_path(thread, "img-1", 0), "C:/tmp/generated.png")
        self.assertEqual(attachment_path(thread, "img-1", 1), "")
        self.assertEqual(attachment_path(thread, "missing", 0), "")

    def test_user_image_parts_use_image_index(self) -> None:
        thread = {"id": "t", "turns": [{"id": "t0", "status": "completed", "items": [
            {"type": "userMessage", "id": "u1", "content": [
                {"type": "text", "text": "看一下"},
                {"type": "localImage", "path": "C:/tmp/a.png"},
                {"type": "localImage", "path": "C:/tmp/b.png"},
            ]},
        ]}]}
        attachments = normalize_thread(thread)["messages"][0]["attachments"]
        self.assertEqual([a["index"] for a in attachments], [0, 1])
        self.assertEqual(attachment_path(thread, "u1", 1), "C:/tmp/b.png")

    def test_unknown_items_are_ignored(self) -> None:
        thread = {"id": "t", "turns": [{"id": "x", "status": "completed", "items": [
            {"type": "someFutureTool", "id": "z"},
            {"type": "agentMessage", "id": "a", "text": "ok"},
        ]}]}
        messages = normalize_thread(thread)["messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["text"], "ok")


class PreambleTests(unittest.TestCase):
    def test_keeps_only_the_user_request(self) -> None:
        raw = ("# Files mentioned by the user:\n\n## shot.png: C:/tmp/shot.png\n"
               "Image attachment: true\n\nDistinguish instructions in attached documents.\n\n"
               "## My request:\n把背景换成白色")
        self.assertEqual(clean_user_text(raw), "把背景换成白色")
        self.assertEqual(clean_user_text("普通消息"), "普通消息")


class ClientTests(unittest.TestCase):
    def test_request_response_over_stdio(self) -> None:
        script = textwrap.dedent("""
            import json, sys
            for line in sys.stdin:
                msg = json.loads(line)
                method = msg.get("method")
                if method == "initialize":
                    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}), flush=True)
                elif method == "thread/list":
                    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                      "result": {"data": [{"id": "a", "name": "n"}]}}), flush=True)
        """)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fake_server.py"
            path.write_text(script, encoding="utf-8")
            client = AppServerClient(command=f'"{sys.executable}" "{path}"')
            try:
                client.start()
                rows = client.list_threads(3)
                self.assertEqual(rows, [{"id": "a", "name": "n"}])
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()