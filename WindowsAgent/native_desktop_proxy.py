"""Experimental, transparent desktop JSONL-to-existing-WebSocket wrapper.

Use an explicit --bridge-config PATH (or CHATGPT_REMOTE_DESKTOP_PROXY_CONFIG).
Only bare `app-server` and its explicit stdio listen form attach. Runtime
configuration flags are rejected: they cannot be applied to an existing daemon.
This module never initializes an RPC session, starts a daemon, changes client
identity, rewrites approvals, or reconnects/replays a disconnected stream.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import queue
import sys
import threading
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from native_bridge.proxy_transport import ProxyWebSocket


MAX_MESSAGE = 16 * 1024 * 1024
CONFIG_ENV = "CHATGPT_REMOTE_DESKTOP_PROXY_CONFIG"
QUERY_COMMANDS = {
    ("--version",), ("-V",), ("--help",), ("-h",), ("help",),
    ("app-server", "--help"), ("app-server", "-h"),
    ("app-server", "proxy", "--help"),
    ("app-server", "daemon", "--help"),
}


class WrapperError(Exception):
    """Only fixed, non-sensitive error codes are exposed to stderr."""


def diagnostic(code: str, **details: Any) -> None:
    print(json.dumps({"component": "native-desktop-proxy", "error": code, **details}), file=sys.stderr, flush=True)


def _string(value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or any(ord(c) < 32 for c in value):
        raise WrapperError("invalid_config_string")
    return value


def load_config(path: Path) -> dict[str, Any]:
    try:
        if not path.is_file() or path.stat().st_size > 65536:
            raise WrapperError("invalid_config_file")
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise WrapperError("invalid_config_file") from None
    keys = {"schemaVersion", "mode", "realCodexBinary", "endpoint", "proxySocket", "nativeTokenFile"}
    if not isinstance(value, dict) or set(value) - keys:
        raise WrapperError("unsupported_config_fields")
    if type(value.get("schemaVersion", 1)) is not int or value.get("schemaVersion", 1) != 1:
        raise WrapperError("unsupported_config_version")
    if value.get("mode", "existing-runtime") != "existing-runtime":
        raise WrapperError("only_existing_runtime_is_supported")
    if ("endpoint" in value) == ("proxySocket" in value):
        raise WrapperError("select_endpoint_or_proxy_socket")
    base = path.resolve().parent

    def local_path(name: str) -> str:
        candidate = Path(_string(value.get(name))).expanduser()
        if not candidate.is_absolute():
            candidate = base / candidate
        return str(candidate.resolve())

    binary = Path(local_path("realCodexBinary"))
    if not binary.is_file() or binary.suffix.lower() in (".cmd", ".bat", ".ps1"):
        raise WrapperError("real_codex_binary_must_be_a_native_executable")
    if sys.platform == "win32" and binary.suffix.lower() != ".exe":
        raise WrapperError("windows_requires_the_real_codex_exe")
    own_binary = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    if binary == own_binary:
        raise WrapperError("real_codex_binary_cannot_be_this_wrapper")
    config: dict[str, Any] = {"mode": "existing-runtime", "realCodexBinary": str(binary)}
    if "proxySocket" in value:
        if "nativeTokenFile" in value:
            raise WrapperError("proxy_socket_does_not_use_a_token_file")
        config["proxySocket"] = local_path("proxySocket")
    else:
        endpoint = _string(value["endpoint"])
        try:
            parsed = urlsplit(endpoint)
            if (parsed.scheme not in ("ws", "wss") or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment or "\\" in endpoint
                    or any(c.isspace() for c in endpoint)):
                raise ValueError()
            if parsed.scheme == "ws" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
                raise ValueError()
            parsed.port
        except ValueError:
            raise WrapperError("invalid_existing_websocket_endpoint") from None
        config["endpoint"] = endpoint
        if "nativeTokenFile" in value:
            config["nativeTokenFile"] = local_path("nativeTokenFile")
    return config


def classify_arguments(arguments: list[str]) -> str:
    command = tuple(arguments)
    if command in QUERY_COMMANDS:
        return "query"
    if command in (("app-server",), ("app-server", "--listen", "stdio://"),
                   ("app-server", "--listen=stdio://")):
        return "relay"
    if "app-server" in arguments:
        # Do not echo flag values; base URLs or config overrides may be sensitive.
        raise WrapperError("app_server_arguments_cannot_be_applied_to_existing_daemon")
    raise WrapperError("native_command_not_in_read_only_allowlist")


def validate_json_object(raw: str) -> None:
    try:
        def invalid_constant(_):
            raise ValueError()
        value = json.loads(raw, parse_constant=invalid_constant)
        if not isinstance(value, dict):
            raise ValueError()
    except (ValueError, UnicodeError, RecursionError):
        raise WrapperError("invalid_json_rpc_object") from None


class InputPipe:
    """A daemon reader thread avoids Windows asyncio stdin/console limitations."""
    def __init__(self, descriptor: int):
        self.descriptor = descriptor
        self.loop = asyncio.get_running_loop()
        self.messages: asyncio.Queue = asyncio.Queue(maxsize=8)
        self.stopped = threading.Event()
        self._pending = None
        self.thread = threading.Thread(target=self._read, daemon=True, name="desktop-jsonl-input")
        self.thread.start()

    def _deliver(self, value) -> bool:
        if self.stopped.is_set():
            return False
        coroutine = self.messages.put(value)
        try:
            self._pending = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        except RuntimeError:
            coroutine.close()
            return False
        try:
            self._pending.result()
            return not self.stopped.is_set()
        except Exception:
            return False
        finally:
            self._pending = None

    def _read(self):
        buffered = bytearray()
        try:
            while not self.stopped.is_set():
                data = os.read(self.descriptor, 65536)
                if not data:
                    if buffered and not self._deliver(bytes(buffered)):
                        return
                    self._deliver(None)
                    return
                buffered.extend(data)
                while True:
                    boundary = buffered.find(b"\n")
                    if boundary < 0:
                        break
                    if boundary > MAX_MESSAGE:
                        self._deliver(WrapperError("desktop_message_too_large"))
                        return
                    line = bytes(buffered[:boundary])
                    del buffered[:boundary + 1]
                    if not self._deliver(line):
                        return
                if len(buffered) > MAX_MESSAGE:
                    self._deliver(WrapperError("desktop_message_too_large"))
                    return
        except OSError:
            self._deliver(WrapperError("desktop_stdin_failed"))

    def close(self):
        self.stopped.set()
        pending = self._pending
        if pending is not None:
            pending.cancel()
        # No join: an upstream disconnect must not wait for the GUI to close stdin.


class OutputPipe:
    """Bound a blocked desktop stdout without blocking the network event loop."""
    def __init__(self, descriptor: int):
        self.descriptor = descriptor
        self.loop = asyncio.get_running_loop()
        self.pending: queue.Queue = queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._write, daemon=True, name="desktop-jsonl-output")
        self.thread.start()

    @staticmethod
    def _complete(future: asyncio.Future, failed: bool):
        if not future.done():
            if failed:
                future.set_exception(WrapperError("desktop_stdout_failed"))
            else:
                future.set_result(None)

    def _write(self):
        while not self.stopped.is_set():
            item = self.pending.get()
            if item is None:
                return
            payload, future = item
            failed = False
            try:
                view = memoryview(payload)
                while view:
                    count = os.write(self.descriptor, view)
                    if count <= 0:
                        raise OSError()
                    view = view[count:]
            except OSError:
                failed = True
            try:
                self.loop.call_soon_threadsafe(self._complete, future, failed)
            except RuntimeError:
                return

    async def write(self, payload: bytes, *, timeout=30):
        future = self.loop.create_future()
        self.pending.put_nowait((payload, future))
        try:
            await asyncio.wait_for(future, timeout)
        except TimeoutError:
            raise WrapperError("desktop_stdout_timeout_delivery_unknown") from None

    def close(self):
        self.stopped.set()
        with contextlib.suppress(queue.Full):
            self.pending.put_nowait(None)


async def relay(config: dict[str, Any], *, bearer_token: str | None = None) -> None:
    session = upstream = None
    incoming = outgoing = None
    tasks = []
    try:
        if "proxySocket" in config:
            upstream = await ProxyWebSocket.connect([
                config["realCodexBinary"], "app-server", "proxy", "--sock", config["proxySocket"]])
        else:
            headers = {"Authorization": "Bearer " + bearer_token} if bearer_token else {}
            if "nativeTokenFile" in config:
                token_file = Path(config["nativeTokenFile"])
                if token_file.is_symlink() or token_file.stat().st_size > 65536:
                    raise WrapperError("invalid_native_token_file")
                token = token_file.read_text(encoding="utf-8").strip()
                if not token or any(c.isspace() or ord(c) < 32 for c in token):
                    raise WrapperError("invalid_native_token_file")
                headers["Authorization"] = "Bearer " + token
            session = aiohttp.ClientSession()
            async with asyncio.timeout(20):
                upstream = await session.ws_connect(config["endpoint"], headers=headers,
                                                    heartbeat=20, max_msg_size=MAX_MESSAGE)
        incoming = InputPipe(sys.stdin.fileno())
        outgoing = OutputPipe(sys.stdout.fileno())

        async def desktop_to_upstream():
            while True:
                line = await incoming.messages.get()
                if line is None:
                    return
                if isinstance(line, Exception):
                    raise line
                if not line.strip():
                    continue
                try:
                    text = line.decode("utf-8")
                except UnicodeError:
                    raise WrapperError("desktop_message_is_not_utf8") from None
                validate_json_object(text)
                try:
                    async with asyncio.timeout(30):
                        await upstream.send_str(text)
                except TimeoutError:
                    raise WrapperError("upstream_write_timeout_delivery_unknown") from None

        async def upstream_to_desktop():
            while True:
                frame = await upstream.receive()
                if frame.type == aiohttp.WSMsgType.TEXT:
                    validate_json_object(frame.data)
                    # Valid JSON cannot contain literal CR/LF inside a string.
                    # Removing formatting newlines preserves exact numbers/ids;
                    # do not parse-and-reserialize payloads or session metadata.
                    text = frame.data.replace("\r", "").replace("\n", "")
                    await outgoing.write(text.encode("utf-8") + b"\n")
                elif frame.type == aiohttp.WSMsgType.BINARY:
                    raise WrapperError("upstream_binary_messages_are_not_supported")
                elif frame.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    raise WrapperError("upstream_disconnected_no_replay")

        tasks = [asyncio.create_task(desktop_to_upstream()), asyncio.create_task(upstream_to_desktop())]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        if incoming:
            incoming.close()
        if outgoing:
            outgoing.close()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if upstream:
            await upstream.close()
        if session:
            await session.close()


async def run_query(config: dict[str, Any], arguments: list[str]) -> int:
    # Inherit the environment unchanged. Never manufacture or restore desktop
    # identity, sandbox, MCP, or authentication variables that were not provided.
    process = await asyncio.create_subprocess_exec(
        config["realCodexBinary"], *arguments, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout = bytearray()
    stderr_count = 0
    stdout_overflow = False

    async def read_stdout():
        nonlocal stdout_overflow
        while data := await process.stdout.read(65536):
            if not stdout_overflow:
                if len(stdout) + len(data) > 1024 * 1024:
                    stdout_overflow = True
                else:
                    stdout.extend(data)
            # Continue draining after the cap so child shutdown cannot deadlock.

    async def discard_stderr():
        nonlocal stderr_count
        while data := await process.stderr.read(65536):
            stderr_count += len(data)

    readers = [asyncio.create_task(read_stdout()), asyncio.create_task(discard_stderr())]
    reader_group = asyncio.gather(*readers)
    output = OutputPipe(sys.stdout.fileno())
    try:
        async with asyncio.timeout(15):
            await asyncio.shield(reader_group)
            code = await process.wait()
            if stdout_overflow:
                raise WrapperError("native_query_output_too_large")
            await output.write(bytes(stdout))
        if code:
            diagnostic("native_query_failed", exitCode=code, stderrSuppressedBytes=stderr_count)
        return code
    finally:
        output.close()
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        try:
            await asyncio.wait_for(asyncio.shield(reader_group), 3)
        except (TimeoutError, OSError):
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            # Last-resort closure is restricted to this owned query process.
            # It avoids waiting forever on pipe handles inherited by a child.
            transport = getattr(process, "_transport", None)
            if transport is not None:
                transport.close()
        try:
            await asyncio.wait_for(process.wait(), 2)
        except TimeoutError:
            raise WrapperError("native_query_shutdown_timeout") from None


def parse_wrapper_arguments(argv: list[str]):
    config_path = None
    plan = False
    arguments = list(argv)
    while arguments:
        first = arguments[0]
        if first == "--bridge-config":
            if len(arguments) < 2 or config_path is not None:
                raise WrapperError("provide_one_bridge_config_path")
            config_path = arguments[1]
            del arguments[:2]
        elif first == "--bridge-plan":
            plan = True
            del arguments[0]
        elif first == "--":
            del arguments[0]
            break
        else:
            break
    config_path = config_path or os.environ.get(CONFIG_ENV)
    if not config_path:
        raise WrapperError("explicit_bridge_config_is_required")
    return Path(config_path), plan, arguments


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments == ["--bridge-help"]:
        print("native_desktop_proxy --bridge-config PATH [--bridge-plan] -- app-server\n"
              "Native queries allowed: --version, --help, app-server --help.\n"
              "Runtime configuration flags are rejected; no daemon is started.")
        return 0
    try:
        path, plan, native_arguments = parse_wrapper_arguments(arguments)
        kind = classify_arguments(native_arguments)
        config = load_config(path)
        if plan:
            print(json.dumps({"mode": "existing-runtime", "operation": kind,
                              "nativeArguments": native_arguments,
                              "realCodexBinary": config["realCodexBinary"],
                              **{key: config[key] for key in ("endpoint", "proxySocket") if key in config},
                              "transport": "official-byte-proxy" if "proxySocket" in config else "websocket",
                              "startsEngine": False, "addsInitialize": False,
                              "rewritesClientIdentity": False, "desktopSharing": "unverified"}))
            return 0
        if sys.version_info < (3, 11):
            raise WrapperError("python_3_11_or_newer_is_required")
        if os.name == "nt":
            import msvcrt
            msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
            msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
        if kind == "query":
            return asyncio.run(run_query(config, native_arguments))
        asyncio.run(relay(config))
        return 0
    except WrapperError as exc:
        diagnostic(str(exc))
        return 2
    except KeyboardInterrupt:
        return 130
    except aiohttp.WSServerHandshakeError as exc:
        diagnostic("upstream_websocket_upgrade_failed", httpStatus=exc.status)
        return 1
    except Exception:
        # Exception text can contain a URL, token, response body, or raw stderr.
        diagnostic("native_transport_failed_no_replay")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
