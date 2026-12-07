"""WebSocket over an owned byte-proxy process, without starting an app-server.

Official `codex app-server proxy --sock PATH` relays raw bytes, not JSON lines.
websockets' Sans-I/O implementation handles HTTP Upgrade, masking, control
frames, and framing. This adapter supplies subprocess I/O and message assembly.
Only this client's proxy child is closed; no daemon lifecycle RPC is sent.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Callable

import aiohttp
from websockets.client import ClientProtocol
from websockets.frames import Frame, Opcode
from websockets.http11 import Response
from websockets.protocol import State
from websockets.uri import parse_uri


class ProxyTransportError(ConnectionError):
    """A sanitized proxy/handshake failure, without upstream headers or stderr."""


class ProxyWebSocket:
    MAX_MESSAGE = 16 * 1024 * 1024

    def __init__(self, process: asyncio.subprocess.Process, *,
                 on_stderr: Callable[[int], None] | None = None):
        self.process = process
        # A caller's global DEBUG logging must not expose handshake credentials.
        quiet_logger = logging.Logger("chatgpt_remote.private_proxy", logging.CRITICAL + 1)
        quiet_logger.addHandler(logging.NullHandler())
        quiet_logger.propagate = False
        self.protocol = ClientProtocol(parse_uri("ws://localhost/"),
                                       max_size=self.MAX_MESSAGE, logger=quiet_logger)
        self._opened = asyncio.get_running_loop().create_future()
        self._messages: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._queued_bytes = 0
        self._fragments = bytearray()
        self._message_opcode: Opcode | None = None
        self._reader: asyncio.Task | None = None
        self._stderr: asyncio.Task | None = None
        self._closed = False
        self._terminal_queued = False
        self.stderr_bytes = 0
        self.on_stderr = on_stderr

    @classmethod
    async def connect(cls, command: list[str], *, env: dict[str, str] | None = None,
                      cwd: str | None = None, bearer_token: str | None = None,
                      open_timeout: float = 20,
                      on_stderr: Callable[[int], None] | None = None) -> "ProxyWebSocket":
        if not command:
            raise ValueError("A proxy command is required")
        if bearer_token is not None and any(char.isspace() or ord(char) < 32 for char in bearer_token):
            raise ValueError("The proxy bearer token must not contain whitespace or control characters")
        connection = None
        try:
            async with asyncio.timeout(open_timeout):
                process = await asyncio.create_subprocess_exec(
                    *command, env=env, cwd=cwd,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                connection = cls(process, on_stderr=on_stderr)
                connection._stderr = asyncio.create_task(connection._drain_stderr())
                request = connection.protocol.connect()
                if bearer_token:
                    request.headers["Authorization"] = f"Bearer {bearer_token}"
                connection.protocol.send_request(request)
                connection._write_pending()
                connection._reader = asyncio.create_task(connection._pump())
                await asyncio.shield(connection._opened)
                return connection
        except BaseException as exc:
            if connection is not None:
                await connection.close()
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, TimeoutError):
                raise ProxyTransportError("Proxy WebSocket handshake timed out") from None
            if isinstance(exc, ProxyTransportError):
                raise
            raise ProxyTransportError("Could not open the proxy WebSocket transport") from None

    def _write_pending(self) -> None:
        """Synchronously queue complete frames before any drain/backpressure await."""
        assert self.process.stdin
        for data in self.protocol.data_to_send():
            if data:
                self.process.stdin.write(data)
            else:
                self.process.stdin.close()

    async def _drain_stderr(self) -> None:
        assert self.process.stderr
        while data := await self.process.stderr.read(65536):
            self.stderr_bytes += len(data)
            if self.on_stderr:
                self.on_stderr(len(data))

    async def _discard_stdout(self) -> None:
        # Process.wait() can wait for pipe EOF even after kill(). Keep consuming
        # bounded chunks after the protocol reader stops; never retain output.
        assert self.process.stdout
        while await self.process.stdout.read(65536):
            pass

    def _queue_frame(self, frame: Frame) -> None:
        if frame.opcode in (Opcode.TEXT, Opcode.BINARY):
            self._message_opcode = frame.opcode
            self._fragments.clear()
        if frame.opcode in (Opcode.TEXT, Opcode.BINARY, Opcode.CONT):
            self._fragments.extend(frame.data)
            if len(self._fragments) > self.MAX_MESSAGE:
                raise ProxyTransportError("Proxy WebSocket message exceeds the limit")
            if frame.fin:
                size = len(self._fragments)
                if self._queued_bytes + size > self.MAX_MESSAGE:
                    raise ProxyTransportError("Proxy WebSocket consumer queue overflow")
                if self._message_opcode == Opcode.TEXT:
                    data = bytes(self._fragments).decode("utf-8", errors="strict")
                    kind = aiohttp.WSMsgType.TEXT
                else:
                    data = bytes(self._fragments)
                    kind = aiohttp.WSMsgType.BINARY
                self._messages.put_nowait((aiohttp.WSMessage(kind, data, ""), size))
                self._queued_bytes += size
                self._fragments.clear()
                self._message_opcode = None
        # Ping/Pong/Close protocol responses are generated by Sans-I/O itself.

    def _finish(self) -> None:
        if not self._opened.done():
            self._opened.set_exception(ProxyTransportError("Proxy closed before its WebSocket handshake completed"))
        if not self._terminal_queued:
            self._terminal_queued = True
            if self._messages.full():
                _, size = self._messages.get_nowait()
                self._queued_bytes -= size
            self._messages.put_nowait((aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, ""), 0))

    async def _pump(self) -> None:
        assert self.process.stdout and self.process.stdin
        try:
            while data := await self.process.stdout.read(65536):
                self.protocol.receive_data(data)
                events = self.protocol.events_received()
                self._write_pending()
                for event in events:
                    if isinstance(event, Response):
                        if self.protocol.handshake_exc is not None:
                            # The status is useful; response bodies and headers can contain secrets.
                            raise ProxyTransportError(f"Proxy WebSocket handshake rejected (HTTP {event.status_code})")
                        if not self._opened.done():
                            self._opened.set_result(None)
                    elif isinstance(event, Frame):
                        self._queue_frame(event)
                if self.protocol.handshake_exc is not None:
                    raise ProxyTransportError("Proxy WebSocket handshake was invalid")
                if self.protocol.close_expected():
                    break
                # Bound automatic Pong/Close writes as well as application writes.
                async with asyncio.timeout(30):
                    await self.process.stdin.drain()
            self.protocol.receive_eof()
            self._write_pending()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._opened.done():
                error = exc if isinstance(exc, ProxyTransportError) else ProxyTransportError("Proxy WebSocket protocol failed")
                self._opened.set_exception(error)
        finally:
            self._finish()
            self.process.stdin.close()

    async def receive(self) -> aiohttp.WSMessage:
        if self._terminal_queued and self._messages.empty():
            return aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, "")
        message, size = await self._messages.get()
        self._queued_bytes -= size
        return message

    async def send_str(self, message: str) -> None:
        if self._closed or self.protocol.state != State.OPEN:
            raise ProxyTransportError("Proxy WebSocket is closed")
        # No await before the actual write: NativeClient's before_send guard
        # remains adjacent to dispatch, including under account-switch races.
        self.protocol.send_text(message.encode("utf-8"))
        self._write_pending()
        assert self.process.stdin
        await self.process.stdin.drain()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.protocol.state == State.OPEN:
            with contextlib.suppress(Exception):
                self.protocol.send_close(1000)
                self._write_pending()
                assert self.process.stdin
                async with asyncio.timeout(0.5):
                    await self.process.stdin.drain()
        if self._reader and not self._reader.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._reader), 0.5)
            except (TimeoutError, asyncio.CancelledError):
                self._reader.cancel()
        if self._reader:
            await asyncio.gather(self._reader, return_exceptions=True)
        if self.process.stdin:
            self.process.stdin.close()
        stdout_drain = asyncio.create_task(self._discard_stdout())
        if self._stderr is None:
            self._stderr = asyncio.create_task(self._drain_stderr())
        try:
            if self.process.returncode is None:
                try:
                    await asyncio.wait_for(self.process.wait(), 1)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        self.process.terminate()
                    try:
                        await asyncio.wait_for(self.process.wait(), 1)
                    except TimeoutError:
                        with contextlib.suppress(ProcessLookupError):
                            self.process.kill()
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(self.process.wait(), 1)
        finally:
            if self.process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self.process.kill()
            # asyncio exposes no public close() on Process/StreamReader. Closing
            # this owned subprocess transport also handles a descendant that
            # inherited a pipe and would otherwise keep EOF pending indefinitely.
            transport = getattr(self.process, '_transport', None)
            if transport is not None:
                transport.close()
            stdout_drain.cancel()
            if self._stderr:
                self._stderr.cancel()
            await asyncio.gather(stdout_drain, *([self._stderr] if self._stderr else []),
                                 return_exceptions=True)
        self._finish()
        if self._opened.done() and not self._opened.cancelled():
            self._opened.exception()  # Retrieve failures after cancelled opens.
