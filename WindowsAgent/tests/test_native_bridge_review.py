"""Independent account-boundary regressions with the real transport write lock.

Only account/catalog responses are synthetic. No process, credential, model, or
network connection is used; mutations traverse NativeClient.request/respond and
its actual write lock into an in-memory writer.
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from types import SimpleNamespace

from native_bridge.core import Bridge, BridgeError
from native_bridge.runtime import NativeClient
from native_bridge.store import Store


class CaptureWriter:
    def __init__(self, client):
        self.client, self.messages = client, []

    def write(self, data):
        message = json.loads(data)
        self.messages.append(message)
        future = self.client._pending.get(str(message.get('id')))
        if future and not future.done():
            future.set_result({'turn': {'id': 'synthetic-run'}})

    async def drain(self):
        pass


class SyntheticNativeClient(NativeClient):
    def __init__(self):
        super().__init__(command=['never-launched'])
        self.connected, self.generation = True, 1
        self.user = 'synthetic-account-a'
        self.writer = CaptureWriter(self)
        self._process = SimpleNamespace(stdin=self.writer)
        self.write_entered = asyncio.Event()

    async def connect(self):
        pass

    async def close(self):
        self.connected = False

    async def _write(self, message, **kwargs):
        self.write_entered.set()
        return await super()._write(message, **kwargs)

    async def request(self, method, params=None, timeout=30, **kwargs):
        if method in ('account/read', 'thread/list', 'thread/resume'):
            guard = kwargs.get('before_send')
            if guard:
                guard()
            if method == 'account/read':
                return {'userId': self.user, 'workspaceRouting': {'chatgptAccountId': self.user}}
            if method == 'thread/list':
                return {'data': [{'id': 'synthetic-thread'}]}
            return {'thread': {'id': 'synthetic-thread'}}
        return await super().request(method, params, timeout=timeout, **kwargs)


class QueuedWriteAccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='bridge-review-')
        self.store = Store(Path(self.temp.name) / 'bridge.sqlite')
        self.runtime = SyntheticNativeClient()
        self.bridge = Bridge(self.runtime, self.store, reconnect=False)
        await self.bridge.start()
        paired = self.bridge.pair(self.bridge.issue_ticket(True)['ticket'])
        self.device = self.bridge.authenticate(paired['token'])
        self.scope = self.bridge.scope
        self.pending = None

    async def asyncTearDown(self):
        if self.pending and not self.pending.done():
            self.pending.cancel()
            await asyncio.gather(self.pending, return_exceptions=True)
        if self.runtime._write_lock.locked():
            self.runtime._write_lock.release()
        await self.bridge.close()
        self.store.close()
        self.temp.cleanup()

    def command(self, operation, payload):
        return {'hostId': 'local', 'accountScope': self.scope,
                'commandId': 'synthetic-command', 'threadId': 'synthetic-thread',
                'operation': operation, 'payload': payload}

    async def switch_while_write_is_queued(self, body):
        await self.runtime._write_lock.acquire()
        self.pending = asyncio.create_task(self.bridge.command(self.device, body))
        await asyncio.wait_for(self.runtime.write_entered.wait(), 1)
        self.runtime.user = 'synthetic-account-b'
        await self.bridge._on_message(
            {'method': 'account/updated', 'params': {'reason': 'login'}}, 1)
        self.assertNotEqual(self.bridge.scope, self.scope)
        self.runtime._write_lock.release()
        with self.assertRaises(BridgeError):
            await asyncio.wait_for(self.pending, 1)
        self.assertEqual(self.runtime.writer.messages, [],
                         'Old-account data crossed the write boundary after the switch')

    async def test_queued_turn_is_not_written_after_account_change(self):
        await self.switch_while_write_is_queued(self.command(
            'turn.start', {'input': [{'type': 'text', 'text': 'synthetic old-account input'}]}))

    async def test_queued_approval_is_not_written_after_account_change(self):
        await self.bridge.authorize_thread(self.device, self.scope, 'synthetic-thread')
        await self.bridge._on_message({
            'id': 7, 'method': 'item/commandExecution/requestApproval',
            'params': {'threadId': 'synthetic-thread', 'turnId': 'synthetic-turn',
                       'availableDecisions': ['accept', 'decline']}}, 1)
        request_id = next(iter(self.bridge.approvals))
        await self.switch_while_write_is_queued(self.command(
            'approval.respond', {'requestId': request_id, 'decision': 'accept'}))


if __name__ == '__main__':
    unittest.main()
