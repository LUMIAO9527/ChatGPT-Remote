"""Real WebSocket server + real raw byte proxy subprocess, no account/network API."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from native_bridge.proxy_transport import ProxyTransportError, ProxyWebSocket
from native_bridge.runtime import DeliveryUnknown, NativeClient


FIXTURE = Path(__file__).parent / "fixtures" / "native_byte_proxy.py"


class ProxyTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clients = []
        self.calls = []
        self.handshakes = []
        self.pongs = []
        self.closed_connections = 0
        self.server = await serve(self.handle, "127.0.0.1", 0, compression=None)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for client in reversed(self.clients):
            await client.close()
        self.server.close()
        await self.server.wait_closed()

    async def handle(self, ws):
        self.handshakes.append(dict(ws.request.headers))
        try:
            async for raw in ws:
                message = json.loads(raw)
                self.calls.append(message)
                method = message.get("method")
                if method == "fixture/noAck":
                    continue
                if "id" not in message:
                    continue
                if method == "initialize":
                    result = {"userAgent": "synthetic-native-proxy/1"}
                else:
                    result = message.get("params", {})
                encoded = json.dumps({"id": message["id"], "result": result}, ensure_ascii=False).encode()
                if method == "fixture/fragmented":
                    # Intentionally split a UTF-8 codepoint across WS fragments.
                    split = encoded.index("配".encode()) + 1

                    async def fragments():
                        yield encoded[:split]
                        pong = await ws.ping(b"proxy-ping")
                        yield encoded[split:]
                        self.pongs.append(await asyncio.wait_for(pong, 2))

                    await ws.send(fragments(), text=True)
                else:
                    await ws.send(encoded.decode())
        finally:
            self.closed_connections += 1

    def proxy_command(self):
        return [sys.executable, "-u", str(FIXTURE), "--port", str(self.port)]

    async def client(self, **kwargs):
        client = NativeClient(proxy_command=self.proxy_command(), **kwargs)
        self.clients.append(client)
        await client.connect()
        return client

    async def test_upgrade_masking_auth_and_fragmented_unicode(self):
        client = await self.client(bearer_token="synthetic-test-token")
        result = await client.request("fixture/fragmented", {"text": "配对🙂中文"})
        self.assertEqual(result, {"text": "配对🙂中文"})
        self.assertEqual(client.initialize_result["userAgent"], "synthetic-native-proxy/1")
        self.assertEqual(client.attachment_mode, "existing-runtime")
        self.assertIsNone(client.command)
        self.assertIsNone(client._process)
        self.assertEqual(self.handshakes[0]["authorization"], "Bearer synthetic-test-token")
        self.assertEqual(self.handshakes[0]["host"], "localhost")
        self.assertNotIn("origin", self.handshakes[0])
        self.assertNotIn("cookie", self.handshakes[0])
        self.assertEqual([call.get("method") for call in self.calls[:3]],
                         ["initialize", "initialized", "fixture/fragmented"])
        for _ in range(20):
            if self.pongs:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(len(self.pongs), 1)
        self.assertGreater(client.stderr_bytes, 0)

    async def test_close_reaps_only_owned_proxy_and_upstream_remains_alive(self):
        client = await self.client()
        proxy = client._ws.process
        await client.close()
        self.assertIsNotNone(proxy.returncode)
        # A separate client still reaches the exact same upstream server.
        async with connect(f"ws://127.0.0.1:{self.port}/", proxy=None) as independent:
            await independent.send(json.dumps({"id": 99, "method": "fixture/alive", "params": {"alive": True}}))
            self.assertEqual(json.loads(await independent.recv())["result"], {"alive": True})
        self.assertFalse(any("daemon/" in str(call.get("method")) for call in self.calls))

    async def test_ack_timeout_never_replays_through_proxy(self):
        client = await self.client()
        with self.assertRaises(DeliveryUnknown):
            await client.request("fixture/noAck", {"once": True}, timeout=0.03)
        await client.request("fixture/alive")
        self.assertEqual(sum(call.get("method") == "fixture/noAck" for call in self.calls), 1)

    async def test_guard_denied_after_write_lock_wait_sends_no_frame(self):
        client = await self.client()
        allowed = True

        def guard():
            if not allowed:
                raise PermissionError("observed account changed")

        async with client._write_lock:
            task = asyncio.create_task(client.request("fixture/stale", before_send=guard))
            await asyncio.sleep(0)
            allowed = False
        with self.assertRaises(PermissionError):
            await task
        await client.request("fixture/barrier")
        self.assertFalse(any(call.get("method") == "fixture/stale" for call in self.calls))

    async def test_proxy_handshake_timeout_is_bounded_and_redacted(self):
        started = time.monotonic()
        with self.assertRaises(ProxyTransportError) as raised:
            await ProxyWebSocket.connect([sys.executable, "-u", str(FIXTURE), "--stall"], open_timeout=0.05)
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn("timed out", str(raised.exception))
        self.assertNotIn("synthetic-proxy-stderr-sentinel", str(raised.exception))

    async def test_rejected_upgrade_surfaces_status_without_body_or_headers(self):
        async def reject(connection, request):
            response = connection.respond(401, "synthetic-secret-response-body")
            response.headers["X-Private"] = "synthetic-private-header"
            return response

        rejected = await serve(self.handle, "127.0.0.1", 0, process_request=reject)
        try:
            port = rejected.sockets[0].getsockname()[1]
            with self.assertRaises(ProxyTransportError) as raised:
                await ProxyWebSocket.connect([sys.executable, "-u", str(FIXTURE), "--port", str(port)])
            self.assertIn("HTTP 401", str(raised.exception))
            self.assertNotIn("secret", str(raised.exception))
            self.assertNotIn("private", str(raised.exception))
        finally:
            rejected.close()
            await rejected.wait_closed()

    def test_transport_modes_are_mutually_exclusive(self):
        with self.assertRaises(ValueError):
            NativeClient(proxy_command=self.proxy_command(), endpoint="ws://127.0.0.1:1/")
        with self.assertRaises(ValueError):
            NativeClient(proxy_command=self.proxy_command(), command=["unused"])


if __name__ == "__main__":
    unittest.main()
