"""Structured conversation source backed by the local Codex app-server.

Why this exists: reading the ChatGPT desktop window through UI Automation is the
only way to see exactly what the user sees, but it is slow and breaks when the
window layout changes. The desktop already keeps the same conversations in a
typed runtime (``codex app-server``) and in local SQLite. This module exposes
that typed data as one normalized snapshot so the phone can read conversations
without scraping the UI.

Design rules:
- read-only: no thread/turn is created or steered from here;
- bounded: only public text, item labels, status and durations leave this module;
- fail soft: callers get ``None``/``[]`` when Codex is missing or the protocol
  returns an unexpected shape, and the existing UI path stays authoritative.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from typing import Any

from message_content import markdown_blocks

PROTOCOL_VERSION = "0.2.0"
CLIENT_NAME = "chatgpt-remote"
DEFAULT_TIMEOUT = 20.0
MAX_TEXT = 40000
MAX_TURNS = 8
MAX_IMAGE_BYTES = 12 * 1024 * 1024
IMAGE_SUFFIXES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                  '.webp': 'image/webp', '.gif': 'image/gif'}

# Item types that are shown as a collapsed activity line, never with raw output.
ACTIVITY_LABELS = {
    "commandExecution": ("terminal", "运行命令"),
    "fileChange": ("edit", "编辑文件"),
    "mcpToolCall": ("tools", "使用工具"),
    "webSearch": ("search", "搜索网页"),
    "imageView": ("image", "查看图片"),
}


class AppServerError(RuntimeError):
    pass



class AppServerUnavailable(AppServerError):
    pass


def app_server_available() -> bool:
    """Cheap probe: the CLI must exist and answer ``--version``."""
    binary = shutil.which("codex") or shutil.which("codex.cmd")
    if not binary:
        return False
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True,
                             timeout=8, encoding="utf-8", errors="replace")
        return out.returncode == 0 and "codex" in (out.stdout or "").lower()
    except (OSError, subprocess.SubprocessError):
        return False


class AppServerClient:
    """Newline-delimited JSON-RPC client for ``codex app-server --listen stdio://``."""

    def __init__(self, command: str | None = None):
        self.command = command or os.environ.get("CR_APP_SERVER_COMMAND") or \
            "codex app-server --listen stdio://"
        self.process: subprocess.Popen | None = None
        self.messages: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self.stderr_tail: list[str] = []
        self._next_id = 0
        self._lock = threading.RLock()
        self._ready = False
        self._reader: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self.process and self.process.poll() is None:
                return
            try:
                self.process = subprocess.Popen(
                    self.command, shell=isinstance(self.command, str),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise AppServerUnavailable(str(exc)) from exc
            self._reader = threading.Thread(target=self._read_stdout, daemon=True)
            self._reader.start()
            threading.Thread(target=self._read_stderr, daemon=True).start()
            response = self.request("initialize", {
                "clientInfo": {"name": CLIENT_NAME, "title": "ChatGPT Remote",
                               "version": PROTOCOL_VERSION},
                "capabilities": {"experimentalApi": True},
            }, timeout=15)
            if not isinstance(response, dict):
                raise AppServerUnavailable("initialize failed")
            self.notify("initialized", {})
            self._ready = True

    def _read_stdout(self) -> None:
        assert self.process and self.process.stdout
        for line in self.process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                continue

    def _read_stderr(self) -> None:
        assert self.process and self.process.stderr
        for line in self.process.stderr:
            self.stderr_tail.append(line.strip()[-300:])
            del self.stderr_tail[:-8]

    def close(self) -> None:
        with self._lock:
            if self.process and self.process.poll() is None:
                try:
                    self.process.terminate()
                    self.process.wait(timeout=3)
                except (OSError, subprocess.SubprocessError):
                    try:
                        self.process.kill()
                    except OSError:
                        pass
            if self.process:
                for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                    try:
                        if stream:
                            stream.close()
                    except OSError:
                        pass
            self.process = None
            self._ready = False

    # -- protocol ----------------------------------------------------------
    def _send(self, payload: dict[str, Any]) -> None:
        if not self.process or not self.process.stdin:
            raise AppServerUnavailable("app-server is not running")
        try:
            self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise AppServerUnavailable(str(exc)) from exc

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict[str, Any] | None = None,
                timeout: float = DEFAULT_TIMEOUT) -> Any:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method,
                        "params": params or {}})
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    message = self.messages.get(timeout=0.25)
                except queue.Empty:
                    if self.process and self.process.poll() is not None:
                        raise AppServerUnavailable("app-server exited")
                    continue
                if message.get("id") != request_id:
                    # Notifications and server requests are not part of a read path.
                    continue
                if "error" in message:
                    error = message.get("error") or {}
                    raise AppServerError(str(error.get("message") or error)[:300])
                return message.get("result")
            raise AppServerTimeout("app-server did not answer " + method)

    # -- convenience -------------------------------------------------------
    def list_threads(self, limit: int = 20) -> list[dict[str, Any]]:
        result = self.request("thread/list", {"limit": max(1, min(limit, 50))})
        if isinstance(result, dict):
            rows = result.get("data")
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
        return []

    def read_thread(self, thread_id: str, include_turns: bool = True) -> dict[str, Any] | None:
        result = self.request("thread/read", {"threadId": thread_id,
                                              "includeTurns": include_turns}, timeout=40)
        if isinstance(result, dict):
            thread = result.get("thread")
            if isinstance(thread, dict):
                return thread
        return None



# -- normalization ---------------------------------------------------------

def _text_parts(content: Any, item_id: str = "") -> tuple[str, list[dict[str, Any]]]:
    text: list[str] = []
    attachments: list[dict[str, Any]] = []
    images = 0
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind in ("text", "input_text") and isinstance(part.get("text"), str):
            text.append(part["text"])
        elif kind in ("image", "localImage", "input_image"):
            attachments.append({"id": "image-" + str(len(attachments)), "kind": "image",
                                "name": os.path.basename(str(part.get("path") or "图片"))[:180],
                                "itemId": item_id, "index": images})
            images += 1
        elif kind in ("file", "localFile", "input_file"):
            name = os.path.basename(str(part.get("name") or part.get("path") or "文件"))
            attachments.append({"id": "file-" + str(len(attachments)), "kind": "file",
                                "name": name[:180]})
    return "\n".join(text), attachments[:20]


def _activity(item: dict[str, Any], turn_status: str) -> dict[str, Any] | None:
    kind = str(item.get("type") or "")
    label = ACTIVITY_LABELS.get(kind)
    if not label:
        return None
    icon, name = label
    status = str(item.get("status") or "")
    detail = ""
    if kind == "commandExecution" and isinstance(item.get("command"), str):
        detail = item["command"][:160]
    elif kind == "mcpToolCall":
        detail = (str(item.get("server") or "") + "." + str(item.get("tool") or "")).strip(".")
    duration = item.get("durationMs")
    message: dict[str, Any] = {
        "id": "act-" + str(item.get("id") or name),
        "sourceId": str(item.get("id") or ""),
        "role": "assistant",
        "channel": "activity",
        "phase": "activity",
        "text": name if not detail else name + " · " + detail,
        "blocks": [],
        "complete": status in ("completed", "failed", "declined", "interrupted"),
        "work": {"status": "working" if status in ("inProgress", "running") else "worked"},
    }
    if isinstance(duration, (int, float)) and duration >= 0:
        message["work"]["durationMs"] = round(duration)
    if turn_status == "interrupted":
        message["work"]["status"] = "stopped"
    return message


REQUEST_MARKER = "## My request:"


def clean_user_text(text: str) -> str:
    """Drop the desktop's injected attachment preamble, keep the user's request."""
    if REQUEST_MARKER in text:
        text = text.split(REQUEST_MARKER, 1)[1]
    return text.strip()


def normalize_thread(thread: dict[str, Any], *, max_turns: int = MAX_TURNS,
                     before: str = "") -> dict[str, Any]:
    """Map an app-server thread into the same message schema used by /api/conversation.

    ``before`` is a turn id: when given, only turns strictly older than it are
    returned, so the phone can page backwards with the previous ``historyBefore``.
    """
    turns = thread.get("turns") if isinstance(thread.get("turns"), list) else []
    end = len(turns)
    if before:
        for index, turn in enumerate(turns):
            if isinstance(turn, dict) and str(turn.get("id") or "") == before:
                end = index
                break
    size = max(1, max_turns)
    start = max(0, end - size)
    visible_turns = turns[start:end]
    messages: list[dict[str, Any]] = []
    for turn in visible_turns:
        if not isinstance(turn, dict):
            continue
        turn_id = str(turn.get("id") or "")
        turn_status = str(turn.get("status") or "")
        items = turn.get("items") if isinstance(turn.get("items"), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "")
            item_id = str(item.get("id") or "")
            if kind == "userMessage":
                text, attachments = _text_parts(item.get("content"), item_id)
                text = clean_user_text(text)
                message: dict[str, Any] = {
                    "id": item_id, "sourceId": item_id, "turnId": turn_id, "role": "user",
                    "text": text[:MAX_TEXT], "complete": True,
                    "blocks": [{"kind": "paragraph", "text": text[:MAX_TEXT]}] if text else [],
                }
                if attachments:
                    message["attachments"] = attachments
                messages.append(message)
            elif kind == "agentMessage":
                text = str(item.get("text") or "")
                if not text:
                    continue
                phase = str(item.get("phase") or "")
                message = {
                    "id": item_id, "sourceId": item_id, "turnId": turn_id, "role": "assistant",
                    "text": text[:MAX_TEXT], "complete": turn_status in ("completed", "failed"),
                    "blocks": markdown_blocks(text[:MAX_TEXT], "" if phase != "analysis" else "reasoning"),
                }
                if phase == "analysis":
                    message["channel"] = "reasoning"
                messages.append(message)
            elif kind == "imageGeneration":
                saved = item.get("savedPath")
                if not isinstance(saved, str) or not saved:
                    continue
                status = str(item.get("status") or "")
                messages.append({
                    "id": item_id, "sourceId": item_id, "turnId": turn_id, "role": "assistant",
                    "channel": "image", "phase": "image", "text": "", "blocks": [],
                    "complete": status == "completed",
                    "attachments": [{"id": "image-" + item_id, "kind": "image",
                                     "name": os.path.basename(saved)[:180],
                                     "itemId": item_id, "index": 0}],
                })
            elif kind == "reasoning":
                summary = item.get("summary")
                text = "\n".join(str(part) for part in summary) if isinstance(summary, list) else ""
                if not text:
                    continue
                messages.append({
                    "id": item_id, "sourceId": item_id, "turnId": turn_id, "role": "assistant",
                    "channel": "reasoning", "phase": "reasoning", "text": text[:8000],
                    "blocks": [], "complete": True,
                })
            else:
                activity = _activity(item, turn_status)
                if activity:
                    activity["turnId"] = turn_id
                    messages.append(activity)
    return {
        "source": "app-server",
        "threadId": str(thread.get("id") or ""),
        "title": str(thread.get("name") or ""),
        "cwd": str(thread.get("cwd") or ""),
        "updatedAt": thread.get("updatedAt"),
        "messages": messages,
        "truncated": start > 0,
        **({"historyBefore": str(turns[start].get("id") or "")}
           if start > 0 and isinstance(turns[start], dict) else {}),
    }


def attachment_path(thread: dict[str, Any], item_id: str, index: int) -> str:
    """Only paths that a thread item itself referenced; never a client-supplied path."""
    for turn in thread.get("turns") or []:
        if not isinstance(turn, dict):
            continue
        for item in turn.get("items") or []:
            if not isinstance(item, dict) or str(item.get("id") or "") != item_id:
                continue
            if item.get("type") == "imageGeneration" and index == 0:
                saved = item.get("savedPath")
                return saved if isinstance(saved, str) else ""
            if item.get("type") == "userMessage":
                seen = -1
                for part in item.get("content") or []:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") in ("image", "localImage", "input_image"):
                        seen += 1
                        if seen == index:
                            path = part.get("path")
                            return path if isinstance(path, str) else ""
    return ""


class StructuredSource:
    """Lazy singleton around AppServerClient with a bounded idle lifetime."""

    def __init__(self, idle_seconds: float = 120.0):
        self.idle_seconds = idle_seconds
        self.client: AppServerClient | None = None
        self.lock = threading.RLock()
        self.last_used = 0.0
        self._probe = False
        self._probe_at = 0.0
        self._thread_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def available(self) -> bool:
        now = time.monotonic()
        if self._probe and now - self._probe_at < 60:
            return self._probe
        self._probe = app_server_available()
        self._probe_at = now
        return self._probe

    def _client(self) -> AppServerClient:
        with self.lock:
            now = time.monotonic()
            if self.client and now - self.last_used > self.idle_seconds:
                self.client.close()
                self.client = None
            if not self.client:
                self.client = AppServerClient()
                self.client.start()
            self.last_used = now
            return self.client

    def threads(self, limit: int = 20) -> list[dict[str, Any]]:
        return self._client().list_threads(limit)

    def _thread(self, thread_id: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with self.lock:
            cached = self._thread_cache.get(thread_id)
        if cached and now - cached[0] < 5:
            return cached[1]
        thread = self._client().read_thread(thread_id)
        if thread:
            with self.lock:
                self._thread_cache[thread_id] = (now, thread)
                while len(self._thread_cache) > 4:
                    self._thread_cache.pop(next(iter(self._thread_cache)))
        return thread

    def conversation(self, thread_id: str, before: str = "") -> dict[str, Any] | None:
        thread = self._thread(thread_id)
        if not thread:
            return None
        return normalize_thread(thread, before=before)

    def image(self, thread_id: str, item_id: str, index: int) -> tuple[str, str] | None:
        """Return (path, content_type) for one image referenced by this thread."""
        thread = self._thread(thread_id)
        if not thread:
            return None
        path = attachment_path(thread, item_id, index)
        if not path or not os.path.isfile(path):
            return None
        suffix = os.path.splitext(path)[1].lower()
        content_type = IMAGE_SUFFIXES.get(suffix)
        if not content_type:
            return None
        try:
            if os.path.getsize(path) > MAX_IMAGE_BYTES:
                return None
        except OSError:
            return None
        return path, content_type

    def close(self) -> None:
        with self.lock:
            if self.client:
                self.client.close()
                self.client = None