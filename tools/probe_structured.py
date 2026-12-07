"""Read one Codex thread through the structured source and print a summary.

Usage:
    python -B tools/probe_structured.py [threadId]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "WindowsAgent"))

from structured import StructuredSource  # noqa: E402


def main() -> int:
    source = StructuredSource()
    if not source.available():
        print(json.dumps({"ok": False, "error": "codex app-server unavailable"}))
        return 1
    try:
        rows = source.threads(5)
        print(json.dumps({"threads": [{"id": r.get("id"), "title": r.get("name"),
                                       "cwd": r.get("cwd")} for r in rows]},
                         ensure_ascii=False))
        thread_id = sys.argv[1] if len(sys.argv) > 1 else (rows[0]["id"] if rows else "")
        if not thread_id:
            return 0
        snapshot = source.conversation(thread_id)
        messages = (snapshot or {}).get("messages") or []
        print(json.dumps({
            "threadId": thread_id,
            "title": (snapshot or {}).get("title"),
            "messages": len(messages),
            "roles": [m.get("role") for m in messages[-6:]],
            "channels": [m.get("channel") or "text" for m in messages[-6:]],
            "truncated": (snapshot or {}).get("truncated"),
        }, ensure_ascii=False))
    finally:
        source.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())