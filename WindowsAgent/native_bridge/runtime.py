"""Bidirectional App Server transport with explicit lifecycle ownership.

An attached socket is never replaced with a newly spawned engine. The managed
stdio mode is for isolated validation, and is reported as such to consumers.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import aiohttp

from .proxy_transport import ProxyWebSocket


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class RuntimeDisconnected(Exception):
    """The transport was unavailable before a request could be sent."""


class DeliveryUnknown(Exception):
    """A write may have reached the runtime; never retry a mutation blindly."""


def redact(value: Any) -> Any:
    """Defense in depth for diagnostic artifacts, not an auth boundary."""
    if isinstance(value, dict):
        return {k: ('[REDACTED]' if re.search(r'token|authorization|cookie|password|secret|email', k, re.I)
                    else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r'Bearer\s+\S+', 'Bearer [REDACTED]', value, flags=re.I)
        value = re.sub(r'eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[REDACTED_JWT]', value)
        return value
    return value


def isolated_env(codex_home: str | Path) -> dict[str, str]:
    """Do not inherit the controlling agent's OpenAI or executor credentials."""
    names = ('PATH', 'HOME', 'USERPROFILE', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP',
             'TMPDIR', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
             'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
             'WS_PROXY', 'WSS_PROXY', 'http_proxy', 'https_proxy', 'all_proxy',
             'no_proxy', 'ws_proxy', 'wss_proxy')
    env = {k: os.environ[k] for k in names if k in os.environ}
    env['CODEX_HOME'] = str(Path(codex_home).resolve())
    env['TERM'] = 'dumb'
    env['NO_COLOR'] = '1'
    return env


class NativeClient:
    def __init__(self, *, command: list[str] | None = None,
                 env: dict[str, str] | None = None, endpoint: str | None = None,
                 proxy_command: list[str] | None = None,
                 bearer_token: str | None = None, cwd: str | None = None,
                 write_timeout: float = 30, verify_listener: Callable[[], bool] | None = None):
        if sum(map(bool, (command, endpoint, proxy_command))) != 1:
            raise ValueError('Select exactly one of command, endpoint, or proxy_command')
        if not math.isfinite(write_timeout) or write_timeout <= 0:
            raise ValueError('The default write timeout must be positive and finite')
        if endpoint:
            parsed = urlsplit(endpoint)
            if parsed.scheme == 'unix':
                if os.name == 'nt':
                    raise ValueError('Windows AF_UNIX requires the official byte proxy')
                if (parsed.netloc or not Path(parsed.path).is_absolute()
                        or parsed.query or parsed.fragment):
                    raise ValueError('A Unix socket URL must contain an absolute local path')
            else:
                # Validate the parsed host, not a prefix that can be bypassed
                # with userinfo such as 127.0.0.1:123@another-host.
                if (parsed.scheme not in ('ws', 'wss') or not parsed.hostname
                        or parsed.username is not None or parsed.password is not None
                        or parsed.fragment):
                    raise ValueError('Use a loopback WebSocket or TLS WebSocket without URL credentials')
                if parsed.scheme == 'ws' and parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
                    raise ValueError('Plain WebSocket connections must use a loopback host')
                # Accessing port rejects malformed and out-of-range values.
                parsed.port
        self.command, self.env, self.endpoint = command, env, endpoint
        self.proxy_command = proxy_command
        self.bearer_token, self.cwd = bearer_token, cwd
        self.verify_listener = verify_listener
        self.write_timeout = write_timeout
        self.attachment_mode = 'managed-runtime' if command else 'existing-runtime'
        if verify_listener:
            self.attachment_mode = 'desktop-owned-runtime'
        self.connected = False
        self.generation = 0
        self.initialize_result: dict[str, Any] = {}
        self.stderr_bytes = 0
        self._process: asyncio.subprocess.Process | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | ProxyWebSocket | None = None
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._event_task: asyncio.Task | None = None
        self._event_queue: asyncio.Queue = asyncio.Queue(maxsize=4096)
        self._listeners: list[Callable] = []
        self._pending: dict[str, asyncio.Future] = {}
        self._sequence = 0
        self._write_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._closing = False

    def add_listener(self, callback: Callable) -> None:
        self._listeners.append(callback)

    async def connect(self) -> None:
        async with self._connect_lock:
            if self.connected:
                return
            if self.verify_listener and not self.verify_listener():
                raise RuntimeDisconnected('desktop_listener_unavailable')
            await self._cleanup_transport()
            self._closing = False
            self.generation += 1
            self._sequence = 0
            self._event_queue = asyncio.Queue(maxsize=4096)
            self._event_task = asyncio.create_task(self._event_loop())
            try:
                if self.command:
                    self._process = await asyncio.create_subprocess_exec(
                        *self.command, env=self.env, cwd=self.cwd,
                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024)
                    self._stderr_task = asyncio.create_task(self._drain_stderr())
                elif self.proxy_command:
                    self._ws = await ProxyWebSocket.connect(
                        self.proxy_command, env=self.env, cwd=self.cwd,
                        bearer_token=self.bearer_token, on_stderr=self._count_proxy_stderr)
                else:
                    endpoint = self.endpoint or ''
                    connector = None
                    if endpoint.startswith('unix://'):
                        socket = Path(endpoint[7:])
                        if not socket.is_absolute():
                            raise ValueError('A Unix socket path must be absolute')
                        st = socket.stat()
                        if os.name != 'nt' and (st.st_uid != os.getuid() or st.st_mode & 0o077):
                            raise PermissionError('Socket must be private and owned by the current user')
                        connector = aiohttp.UnixConnector(path=str(socket))
                        endpoint = 'http://localhost/'
                    self._session = aiohttp.ClientSession(connector=connector)
                    headers = {'Authorization': f'Bearer {self.bearer_token}'} if self.bearer_token else {}
                    self._ws = await self._session.ws_connect(endpoint, headers=headers,
                                                              heartbeat=20, max_msg_size=16*1024*1024)
                self.connected = True
                generation = self.generation
                self._reader_task = asyncio.create_task(self._read_loop(generation))
                self.initialize_result = await self.request('initialize', {
                    'clientInfo': {'name': 'chatgpt_remote_native', 'version': '0.1.0'},
                    'capabilities': {'experimentalApi': True}}, timeout=20)
                await self.notify('initialized')
            except BaseException:
                self.connected = False
                await self._cleanup_transport()
                raise

    async def _drain_stderr(self) -> None:
        assert self._process and self._process.stderr
        while data := await self._process.stderr.read(65536):
            self.stderr_bytes += len(data)

    def _count_proxy_stderr(self, count: int) -> None:
        self.stderr_bytes += count

    async def _event_loop(self) -> None:
        while True:
            message, generation = await self._event_queue.get()
            for callback in list(self._listeners):
                try:
                    result = callback(message, generation)
                    if inspect.isawaitable(result):
                        await result
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # A failed consumer must not stop RPC response routing.
                    continue

    async def _read_loop(self, generation: int) -> None:
        reason = 'transport_closed'
        try:
            while True:
                if self._process:
                    assert self._process.stdout
                    raw = await self._process.stdout.readline()
                    if not raw:
                        break
                    message = json.loads(raw)
                else:
                    assert self._ws
                    frame = await self._ws.receive()
                    if frame.type == aiohttp.WSMsgType.TEXT:
                        message = json.loads(frame.data)
                    elif frame.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED,
                                         aiohttp.WSMsgType.ERROR):
                        break
                    else:
                        continue
                if not isinstance(message, dict):
                    raise ValueError('Invalid RPC message')
                # Server requests may have the same id as a client request.
                if 'method' in message:
                    try:
                        self._event_queue.put_nowait((message, generation))
                    except asyncio.QueueFull:
                        reason = 'consumer_overflow_resync_required'
                        break
                elif 'id' in message and ('result' in message or 'error' in message):
                    future = self._pending.pop(str(message['id']), None)
                    if future and not future.done():
                        if 'error' in message:
                            error = message['error']
                            future.set_exception(RpcError(error.get('code', -1),
                                                          redact(str(error.get('message', 'RPC error'))),
                                                          redact(error.get('data'))))
                        else:
                            future.set_result(message['result'])
        except asyncio.CancelledError:
            return
        except Exception:
            reason = 'transport_or_protocol_error'
        finally:
            if generation == self.generation:
                self.connected = False
                for future in self._pending.values():
                    if not future.done():
                        future.set_exception(DeliveryUnknown('Runtime disconnected after request dispatch'))
                self._pending.clear()
                if not self._closing:
                    event = {'method': 'bridge/runtimeDisconnected', 'params': {'reason': reason}}
                    if self._event_queue.full():
                        while not self._event_queue.empty():
                            self._event_queue.get_nowait()
                    self._event_queue.put_nowait((event, generation))

    async def _write(self, message: dict,
                     *, before_send: Callable[[], None] | None = None) -> None:
        if not self.connected:
            raise RuntimeDisconnected('Runtime is disconnected')
        async with self._write_lock:
            if not self.connected:
                raise RuntimeDisconnected('Runtime is disconnected')
            # A command may have waited while the observed account or runtime
            # generation changed. Revalidate with no intervening await before
            # serializing and handing bytes to the transport. This does not
            # guard against a remote account switch not yet observed locally.
            if before_send is not None:
                result = before_send()
                if inspect.isawaitable(result):
                    if inspect.iscoroutine(result):
                        result.close()
                    raise TypeError('before_send must be synchronous')
            encoded = json.dumps(message, separators=(',', ':'), ensure_ascii=False)
            try:
                if self._process:
                    assert self._process.stdin
                    self._process.stdin.write((encoded + '\n').encode())
                    await self._process.stdin.drain()
                else:
                    assert self._ws
                    await self._ws.send_str(encoded)
            except (BrokenPipeError, ConnectionError, OSError, RuntimeError) as exc:
                raise DeliveryUnknown('Transport failed during write') from exc

    async def request(self, method: str, params: dict | None = None, timeout: float = 30,
                      *, before_send: Callable[[], None] | None = None) -> Any:
        if not self.connected:
            raise RuntimeDisconnected('Runtime is disconnected')
        self._sequence += 1
        request_id = f'b{self.generation}:{self._sequence}'
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            deadline = asyncio.timeout(timeout)
            try:
                # One deadline covers the write lock, transport backpressure,
                # and acknowledgement. A timed-out write may still be received.
                async with deadline:
                    await self._write({'id': request_id, 'method': method, 'params': params or {}},
                                      before_send=before_send)
                    return await asyncio.shield(future)
            except asyncio.TimeoutError as exc:
                if not deadline.expired():
                    raise  # Preserve a synchronous guard's own exception.
                raise DeliveryUnknown(f'No acknowledgement for {method}; outcome is unknown') from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def _write_with_deadline(self, message: dict, timeout: float | None,
                                   *, before_send: Callable[[], None] | None = None) -> None:
        seconds = self.write_timeout if timeout is None else timeout
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('The write timeout must be positive and finite')
        deadline = asyncio.timeout(seconds)
        try:
            async with deadline:
                await self._write(message, before_send=before_send)
        except asyncio.TimeoutError as exc:
            if not deadline.expired():
                raise
            # Notifications and server-request replies have no ACK to await,
            # but a cancelled drain/send can still reach the peer later.
            raise DeliveryUnknown('Transport write exceeded deadline; delivery is unknown') from exc

    async def notify(self, method: str, params: dict | None = None,
                     *, timeout: float | None = None,
                     before_send: Callable[[], None] | None = None) -> None:
        message = {'method': method}
        if params is not None:
            message['params'] = params
        await self._write_with_deadline(message, timeout, before_send=before_send)

    async def respond(self, request_id: str | int, result: dict,
                      *, timeout: float | None = None,
                      before_send: Callable[[], None] | None = None) -> None:
        await self._write_with_deadline({'id': request_id, 'result': result}, timeout,
                                        before_send=before_send)

    async def _cleanup_transport(self) -> None:
        current = asyncio.current_task()
        for task in (self._reader_task, self._event_task, self._stderr_task):
            if task and task is not current:
                task.cancel()
        tasks = [t for t in (self._reader_task, self._event_task, self._stderr_task)
                 if t and t is not current]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader_task = self._event_task = self._stderr_task = None
        if self._ws:
            await self._ws.close()
            self._ws = None
        if self._session:
            await self._session.close()
            self._session = None
        # Only a process created by this client is ever terminated.
        if self._process:
            proc, self._process = self._process, None
            if proc.stdin:
                proc.stdin.close()
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except asyncio.TimeoutError:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 3)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()

    async def close(self) -> None:
        self._closing = True
        self.connected = False
        for future in self._pending.values():
            if not future.done():
                future.set_exception(DeliveryUnknown('Client closed during request'))
        self._pending.clear()
        await self._cleanup_transport()
