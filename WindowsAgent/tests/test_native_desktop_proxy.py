"""Real desktop pipes -> wrapper process -> independent synthetic WS upstream."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from native_desktop_proxy import WrapperError, classify_arguments


WRAPPER = Path(__file__).resolve().parents[1] / "native_desktop_proxy.py"
BYTE_PROXY = Path(__file__).parent / "fixtures" / "native_byte_proxy.py"


class DesktopWrapperTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="desktop-proxy-test-")
        self.directory = Path(self.temp.name)
        self.processes = []
        self.connections = asyncio.Queue()
        self.received = asyncio.Queue()
        self.connection_count = 0
        self.server = await serve(self.handle, "127.0.0.1", 0, compression=None)
        self.port = self.server.sockets[0].getsockname()[1]
        self.config = {"schemaVersion": 1, "mode": "existing-runtime", "realCodexBinary": sys.executable,
                       "endpoint": f"ws://127.0.0.1:{self.port}/"}

    async def asyncTearDown(self):
        for process in self.processes:
            if process.returncode is None:
                process.stdin.close()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    process.kill()
            await process.communicate()
        self.server.close()
        await self.server.wait_closed()
        self.temp.cleanup()

    async def handle(self, ws):
        self.connection_count += 1
        await self.connections.put(ws)
        with contextlib.suppress(ConnectionClosed):
            async for raw in ws:
                await self.received.put(raw)

    async def start_wrapper(self, *arguments, config=None, extra_env=None):
        path = self.directory / f"config-{len(self.processes)}.json"
        path.write_text(json.dumps(config or self.config), encoding="utf-8")
        environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                       if key in os.environ}
        environment.update(extra_env or {})
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-u", str(WRAPPER), "--bridge-config", str(path), "--", *arguments,
            env=environment, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        self.processes.append(process)
        return process

    async def websocket(self):
        return await asyncio.wait_for(self.connections.get(), 3)

    async def upstream_message(self):
        return await asyncio.wait_for(self.received.get(), 3)

    async def desktop_message(self, process):
        return await asyncio.wait_for(process.stdout.readline(), 3)

    async def send_desktop(self, process, value):
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        process.stdin.write(raw.encode() + b"\n")
        await process.stdin.drain()
        return raw

    async def test_initialize_and_colliding_server_approval_ids_are_fully_transparent(self):
        process = await self.start_wrapper("app-server")
        ws = await self.websocket()
        # Opening the wrapper must not manufacture an initialize request.
        await asyncio.sleep(0.03)
        self.assertTrue(self.received.empty())
        initialize = {"id": "same-id", "method": "initialize", "params": {
            "clientInfo": {"name": "synthetic-desktop-identity", "version": "fixture"},
            "capabilities": {"experimentalApi": True}, "opaque": [1, "配对🙂"]}}
        raw = await self.send_desktop(process, initialize)
        self.assertEqual(await self.upstream_message(), raw)
        approval = {"id": "same-id", "method": "item/commandExecution/requestApproval",
                    "params": {"threadId": "synthetic-thread", "opaque": {"noRewrite": True}}}
        await ws.send(json.dumps(approval))
        self.assertEqual(json.loads(await self.desktop_message(process)), approval)
        reply = {"id": "same-id", "result": {"decision": "decline", "opaque": 9007199254740993}}
        self.assertEqual(await self.send_desktop(process, reply), await self.upstream_message())
        result = {"id": "same-id", "result": {"userAgent": "synthetic-native/1"}}
        await ws.send(json.dumps(result))
        self.assertEqual(json.loads(await self.desktop_message(process)), result)
        self.assertTrue(self.received.empty())

    async def test_fragmented_unicode_multiline_json_and_precise_number_lexemes_survive(self):
        process = await self.start_wrapper("app-server", "--listen", "stdio://")
        ws = await self.websocket()
        raw = '{\n"id":1234567890123456789012345,\n"result":{"value":0.1234567890123456789012345,"text":"配对🙂\\nline"}\n}'
        encoded = raw.encode()
        split = encoded.index("配".encode()) + 1
        await ws.send([encoded[:split], encoded[split:]], text=True)
        line = await self.desktop_message(process)
        self.assertEqual(line.decode(), raw.replace("\n", "") + "\n")
        self.assertIn(b"0.1234567890123456789012345", line)
        pong = await ws.ping(b"desktop-wrapper-ping")
        await asyncio.wait_for(pong, 2)

    async def test_desktop_eof_closes_only_wrapper_connection_and_upstream_stays_alive(self):
        process = await self.start_wrapper("app-server")
        await self.websocket()
        process.stdin.close()
        self.assertEqual(await asyncio.wait_for(process.wait(), 3), 0)
        self.assertEqual(await process.stderr.read(), b"")
        async with connect(f"ws://127.0.0.1:{self.port}/", proxy=None) as other:
            await other.send('{"method":"fixture/alive"}')
            self.assertEqual(await self.upstream_message(), '{"method":"fixture/alive"}')

    async def test_disconnect_exits_with_gui_stdin_open_and_never_replays_mutation(self):
        process = await self.start_wrapper("app-server")
        ws = await self.websocket()
        await self.send_desktop(process, {"id": 4, "method": "turn/start", "params": {"once": True}})
        self.assertEqual(json.loads(await self.upstream_message())["method"], "turn/start")
        await ws.close()
        # stdin remains open: no executor/thread join may prevent process exit.
        self.assertNotEqual(await asyncio.wait_for(process.wait(), 3), 0)
        error = await process.stderr.read()
        self.assertIn(b"upstream_disconnected_no_replay", error)
        self.assertEqual(self.connection_count, 1)
        self.assertTrue(self.received.empty())

    async def test_standard_desktop_flags_fail_before_connection_without_echoing_values(self):
        process = await self.start_wrapper("-c", "features.code_mode_host=true", "app-server",
                                           "--analytics-default-enabled", "-c", "private=synthetic-secret")
        _, stderr = await asyncio.wait_for(process.communicate(), 3)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(self.connection_count, 0)
        self.assertIn(b"arguments_cannot_be_applied", stderr)
        self.assertNotIn(b"synthetic-secret", stderr)

    async def test_read_only_version_query_is_forwarded_without_opening_runtime(self):
        # Python serves as the explicit synthetic binary for this query test.
        process = await self.start_wrapper("--version")
        stdout, stderr = await asyncio.wait_for(process.communicate(), 3)
        self.assertEqual(process.returncode, 0)
        self.assertTrue(stdout.startswith(b"Python "))
        self.assertEqual(stderr, b"")
        self.assertEqual(self.connection_count, 0)

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture; Windows native packaging remains a separate check")
    async def test_native_query_environment_is_preserved_and_raw_stderr_is_suppressed(self):
        binary = self.directory / "synthetic-codex.exe"
        binary.write_text(f"#!{sys.executable}\n" +
            "import json,os,sys\n" +
            "print(json.dumps({'args':sys.argv[1:],'sandbox':os.environ.get('CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY'),'identity':os.environ.get('CODEX_INTERNAL_ORIGINATOR_OVERRIDE')}))\n" +
            "sys.stderr.write('synthetic-stderr-must-not-escape')\n" +
            "sys.exit(7)\n")
        binary.chmod(0o700)
        process = await self.start_wrapper("--version", config={**self.config, "realCodexBinary": str(binary)},
            extra_env={"CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY": "synthetic-family",
                       "CODEX_INTERNAL_ORIGINATOR_OVERRIDE": "synthetic-inherited-value"})
        stdout, stderr = await asyncio.wait_for(process.communicate(), 3)
        self.assertEqual(process.returncode, 7)
        self.assertEqual(json.loads(stdout), {"args": ["--version"], "sandbox": "synthetic-family",
                                             "identity": "synthetic-inherited-value"})
        self.assertNotIn(b"synthetic-stderr-must-not-escape", stderr)
        self.assertIn(b"stderrSuppressedBytes", stderr)

    async def test_handshake_failure_does_not_echo_private_response_body(self):
        async def reject(connection, request):
            return connection.respond(401, "synthetic-private-response-body")

        denied = await serve(self.handle, "127.0.0.1", 0, process_request=reject)
        try:
            port = denied.sockets[0].getsockname()[1]
            process = await self.start_wrapper("app-server", config={**self.config, "endpoint": f"ws://127.0.0.1:{port}/"})
            _, stderr = await asyncio.wait_for(process.communicate(), 3)
            self.assertEqual(process.returncode, 1)
            self.assertIn(b'"httpStatus": 401', stderr)
            self.assertNotIn(b"synthetic-private", stderr)
        finally:
            denied.close()
            await denied.wait_closed()

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture; Windows official binary invocation remains to verify")
    async def test_wrapper_owns_raw_proxy_child_but_not_external_ws_server(self):
        binary = self.directory / "synthetic-codex.exe"
        socket_file = self.directory / "synthetic-control.sock"
        pid_file = self.directory / "synthetic-proxy.pid"
        socket_file.write_text(str(self.port))
        code = (f"#!{sys.executable}\nimport os,sys,runpy\nfrom pathlib import Path\n"
                "assert sys.argv[1:4] == ['app-server','proxy','--sock']\n"
                f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
                "port=Path(sys.argv[4]).read_text()\n"
                f"sys.argv=[{str(BYTE_PROXY)!r},'--port',port]\n"
                f"runpy.run_path({str(BYTE_PROXY)!r},run_name='__main__')\n")
        binary.write_text(code)
        binary.chmod(0o700)
        process = await self.start_wrapper("app-server", config={"realCodexBinary": str(binary), "proxySocket": str(socket_file)})
        ws = await self.websocket()
        await self.send_desktop(process, {"id": 1, "method": "initialize", "params": {"opaque": "unchanged"}})
        self.assertEqual(json.loads(await self.upstream_message())["params"], {"opaque": "unchanged"})
        await ws.send('{"id":1,"result":{"ready":true}}')
        self.assertTrue(json.loads(await self.desktop_message(process))["result"]["ready"])
        proxy_pid = int(pid_file.read_text())
        process.stdin.close()
        self.assertEqual(await asyncio.wait_for(process.wait(), 4), 0)
        self.assertNotIn(b"synthetic-proxy-stderr-sentinel", await process.stderr.read())
        with self.assertRaises(ProcessLookupError):
            os.kill(proxy_pid, 0)
        async with connect(f"ws://127.0.0.1:{self.port}/", proxy=None) as alive:
            await alive.send('{"method":"fixture/still-alive"}')
            self.assertEqual(await self.upstream_message(), '{"method":"fixture/still-alive"}')


class ArgumentTests(unittest.TestCase):
    def test_only_explicit_stdio_and_read_only_queries_are_supported(self):
        self.assertEqual(classify_arguments(["app-server"]), "relay")
        self.assertEqual(classify_arguments(["app-server", "--listen=stdio://"]), "relay")
        self.assertEqual(classify_arguments(["app-server", "--help"]), "query")
        for args in (["app-server", "daemon", "start"], ["app-server", "bootstrap"],
                     ["app-server", "--listen", "ws://127.0.0.1:9999"],
                     ["app-server", "--analytics-default-enabled"],
                     ["app-server", "--mcp-launch-cwd", "anything"], ["login"], ["exec", "anything"]):
            with self.subTest(args=args), self.assertRaises(WrapperError):
                classify_arguments(args)


if __name__ == "__main__":
    unittest.main()
