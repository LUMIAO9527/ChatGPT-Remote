"""Native transport tests using real local IPC and only synthetic messages."""
from __future__ import annotations

import asyncio
import os
import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import aiohttp
from aiohttp import web

from native_bridge.runtime import DeliveryUnknown, NativeClient, RpcError, RuntimeDisconnected, isolated_env


FIXTURE = Path(__file__).parent / 'fixtures' / 'native_fake_app_server.py'
SYNTHETIC_SECRET = 'fixture-secret-sentinel-never-a-real-credential'


class NativeSubprocessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='native-transport-test-')
        self.directory = Path(self.temp.name)
        self.clients: list[NativeClient] = []
        self.events: asyncio.Queue = asyncio.Queue()
        self.all_events: list[tuple[dict, int]] = []

    async def asyncTearDown(self):
        for client in reversed(self.clients):
            await client.close()
        self.temp.cleanup()

    async def new_client(self, *, write_timeout=30) -> tuple[NativeClient, Path]:
        number = len(self.clients)
        audit = self.directory / f'audit-{number}.jsonl'
        client = NativeClient(command=[sys.executable, '-u', str(FIXTURE), '--audit', str(audit)],
                              env=isolated_env(self.directory / f'profile-{number}'),
                              write_timeout=write_timeout)

        def collect(message, generation):
            item = (message, generation)
            self.all_events.append(item)
            self.events.put_nowait(item)

        client.add_listener(collect)
        self.clients.append(client)
        await client.connect()
        return client, audit

    async def event(self, method: str, *, tag=None, generation=None):
        async def get():
            while True:
                message, observed_generation = await self.events.get()
                if (message.get('method') == method
                        and (tag is None or message.get('params', {}).get('tag') == tag)
                        and (generation is None or observed_generation == generation)):
                    return message, observed_generation
        return await asyncio.wait_for(get(), 3)

    @staticmethod
    def audited(audit: Path, method: str) -> list[dict]:
        if not audit.exists():
            return []
        return [entry for line in audit.read_text().splitlines()
                if (entry := json.loads(line)).get('method') == method]

    async def test_handshake_precedes_requests_and_handles_fragmented_unicode(self):
        client, _ = await self.new_client()
        state = await client.request('fixture/state')
        self.assertTrue(state['initialized'])
        self.assertEqual([r['method'] for r in state['received'][:3]],
                         ['initialize', 'initialized', 'fixture/state'])
        self.assertEqual(state['initializeParams']['clientInfo']['name'], 'chatgpt_remote_native')
        self.assertTrue(state['initializeParams']['capabilities']['experimentalApi'])
        self.assertEqual(client.initialize_result['userAgent'], 'fake-app-server/1')
        self.assertEqual(client.attachment_mode, 'managed-runtime')
        result = await client.request('fixture/echo', {'tag': '配对🙂中文', 'fragmented': True})
        self.assertEqual(result['tag'], '配对🙂中文')

    async def test_server_method_takes_priority_over_colliding_response_id(self):
        client, _ = await self.new_client()
        approvals = []

        async def answer(message, generation):
            if message.get('method') == 'item/commandExecution/requestApproval':
                approvals.append((message['id'], generation))
                await client.respond(message['id'], {'decision': 'decline'})

        client.add_listener(answer)
        result = await client.request('fixture/collision', timeout=2)
        self.assertEqual(result['approval'], {'decision': 'decline'})
        self.assertEqual(approvals, [(result['requestId'], client.generation)])

    async def test_out_of_order_responses_route_to_the_correct_request(self):
        client, _ = await self.new_client()
        completed = []

        async def ask(tag, delay):
            result = await client.request('fixture/delayed', {'delay': delay, 'tag': tag})
            completed.append(result['tag'])
            return result

        slow, fast = await asyncio.gather(ask('slow', 0.15), ask('fast', 0))
        self.assertEqual(completed, ['fast', 'slow'])
        self.assertEqual((slow['tag'], fast['tag']), ('slow', 'fast'))

    async def test_accepted_mutation_with_lost_ack_is_unknown_and_not_replayed(self):
        client, audit = await self.new_client()
        with self.assertRaises(DeliveryUnknown):
            await client.request('fixture/ackLost', {'tag': 'accepted-once'}, timeout=2)
        self.assertEqual(len(self.audited(audit, 'fixture/ackLost')), 1)
        self.assertFalse(client.connected)
        await client.connect()
        await client.request('fixture/state')
        self.assertEqual(len(self.audited(audit, 'fixture/ackLost')), 1)

    async def test_ack_timeout_does_not_resend_and_late_reply_cannot_poison_next_request(self):
        client, audit = await self.new_client()
        with self.assertRaises(DeliveryUnknown):
            await client.request('fixture/delayed', {'delay': 0.12, 'tag': 'late'}, timeout=0.02)
        result = await client.request('fixture/delayed', {'delay': 0.18, 'tag': 'current'}, timeout=1)
        self.assertEqual(result['tag'], 'current')
        calls = self.audited(audit, 'fixture/delayed')
        self.assertEqual([call['tag'] for call in calls], ['late', 'current'])
        self.assertTrue(client.connected)

    async def test_deadline_includes_real_pipe_write_backpressure(self):
        client, audit = await self.new_client()
        await client.notify('fixture/pauseReads', {'seconds': 0.6})
        await self.event('fixture/paused')
        started = time.monotonic()
        with self.assertRaises(DeliveryUnknown):
            await asyncio.wait_for(client.request('fixture/echo',
                                                 {'tag': 'single-backpressured-write',
                                                  'payload': 'x' * (2 * 1024 * 1024)},
                                                 timeout=0.05), timeout=0.3)
        self.assertLess(time.monotonic() - started, 0.3)
        # The queued bytes may still arrive after timeout. They must arrive at
        # most once and the client must never automatically replay them.
        state = await client.request('fixture/state', timeout=2)
        self.assertEqual(state['counts']['fixture/echo'], 1)
        self.assertEqual(len(self.audited(audit, 'fixture/echo')), 1)

    async def test_deadline_includes_waiting_for_the_write_lock(self):
        client, audit = await self.new_client()
        async with client._write_lock:
            with self.assertRaises(DeliveryUnknown):
                await asyncio.wait_for(client.request('fixture/echo', {'tag': 'never-dispatched'},
                                                     timeout=0.02), timeout=0.3)
        await client.request('fixture/state')
        self.assertEqual(self.audited(audit, 'fixture/echo'), [])

    async def test_notify_default_write_deadline_bounds_real_backpressure_without_replay(self):
        client, audit = await self.new_client(write_timeout=0.05)
        await client.notify('fixture/pauseReads', {'seconds': 0.6})
        await self.event('fixture/paused')
        with self.assertRaises(DeliveryUnknown):
            await asyncio.wait_for(client.notify('fixture/notify', {
                'tag': 'notification-once', 'payload': 'x' * (2 * 1024 * 1024)}), timeout=0.3)
        state = await client.request('fixture/state', timeout=2)
        self.assertEqual(state['counts']['fixture/notify'], 1)
        self.assertEqual(len(self.audited(audit, 'fixture/notify')), 1)

    async def test_respond_override_write_deadline_bounds_real_backpressure_without_replay(self):
        client, _ = await self.new_client()
        await client.notify('fixture/pauseReads', {'seconds': 0.6})
        await self.event('fixture/paused')
        response_id = 'synthetic-server-request'
        with self.assertRaises(DeliveryUnknown):
            await asyncio.wait_for(client.respond(response_id, {
                'decision': 'decline', 'payload': 'x' * (2 * 1024 * 1024)}, timeout=0.05),
                timeout=0.3)
        state = await client.request('fixture/state', timeout=2)
        self.assertEqual(sum(entry['id'] == response_id for entry in state['received']), 1)

    async def test_notify_override_and_respond_default_also_bound_write_lock_wait(self):
        client, _ = await self.new_client(write_timeout=0.02)
        async with client._write_lock:
            with self.assertRaises(DeliveryUnknown):
                await asyncio.wait_for(client.notify('fixture/notify', timeout=0.01), timeout=0.3)
            with self.assertRaises(DeliveryUnknown):
                await asyncio.wait_for(client.respond('never-sent', {'decision': 'decline'}), timeout=0.3)
        state = await client.request('fixture/state')
        self.assertNotIn('fixture/notify', state['counts'])
        self.assertFalse(any(entry['id'] == 'never-sent' for entry in state['received']))

    async def test_send_guard_rechecks_after_lock_wait_and_rejects_without_dispatch(self):
        client, audit = await self.new_client()
        for operation in ('request', 'respond', 'notify'):
            with self.subTest(operation=operation):
                account = {'epoch': 1}
                guard_calls = []
                queued = asyncio.Event()
                denial = RuntimeError('Observed account scope changed')

                def guard():
                    guard_calls.append((client._write_lock.locked(), account['epoch']))
                    if account['epoch'] != 1:
                        raise denial

                async def invoke():
                    queued.set()
                    if operation == 'request':
                        return await client.request('fixture/echo', {'tag': 'guarded-command'},
                                                    before_send=guard)
                    if operation == 'respond':
                        return await client.respond('guarded-response', {'decision': 'decline'},
                                                    before_send=guard)
                    return await client.notify('fixture/notify', {'tag': 'guarded-notification'},
                                               before_send=guard)

                async with client._write_lock:
                    pending = asyncio.create_task(invoke())
                    # invoke runs through request/respond/notify until it is
                    # suspended on the held lock before this waiter resumes.
                    await asyncio.wait_for(queued.wait(), 1)
                    self.assertFalse(pending.done())
                    self.assertEqual(guard_calls, [])
                    account['epoch'] = 2
                with self.assertRaises(RuntimeError) as raised:
                    await asyncio.wait_for(pending, 1)
                self.assertIs(raised.exception, denial)
                self.assertEqual(guard_calls, [(True, 2)])
                # A real, subsequent round trip proves the stream remains
                # valid. The subprocess's own audit proves no guarded command
                # or response arrived after the account changed while queued.
                state = await client.request('fixture/state')
                self.assertNotIn('fixture/echo', state['counts'])
                self.assertNotIn('fixture/notify', state['counts'])
                self.assertFalse(any(entry['id'] == 'guarded-response' for entry in state['received']))
                self.assertEqual(client._pending, {})
        self.assertEqual(self.audited(audit, 'fixture/echo'), [])

    async def test_send_guard_allows_current_scope_inside_the_write_lock(self):
        client, _ = await self.new_client()
        lock_states = []

        def guard():
            lock_states.append(client._write_lock.locked())

        result = await client.request('fixture/echo', {'tag': 'current-scope'}, before_send=guard)
        await client.respond('current-scope-response', {'decision': 'decline'}, before_send=guard)
        await client.notify('fixture/notify', {'tag': 'current-scope-note'}, before_send=guard)
        state = await client.request('fixture/state')
        self.assertEqual(result['tag'], 'current-scope')
        self.assertEqual(lock_states, [True, True, True])
        self.assertEqual(sum(entry['id'] == 'current-scope-response' for entry in state['received']), 1)
        self.assertEqual(state['counts']['fixture/notify'], 1)

    async def test_guard_timeout_error_is_preserved_as_a_predispatch_rejection(self):
        client, _ = await self.new_client()
        denial = TimeoutError('Synthetic synchronous guard rejection')

        def guard():
            raise denial

        for operation in ('request', 'respond', 'notify'):
            with self.subTest(operation=operation), self.assertRaises(TimeoutError) as raised:
                if operation == 'request':
                    await client.request('fixture/echo', before_send=guard)
                elif operation == 'respond':
                    await client.respond('timeout-guard-response', {}, before_send=guard)
                else:
                    await client.notify('fixture/notify', before_send=guard)
            self.assertIs(raised.exception, denial)
        state = await client.request('fixture/state')
        self.assertNotIn('fixture/echo', state['counts'])
        self.assertNotIn('fixture/notify', state['counts'])
        self.assertFalse(any(entry['id'] == 'timeout-guard-response' for entry in state['received']))

    async def test_async_guard_is_rejected_without_dispatch_or_unawaited_coroutine(self):
        client, audit = await self.new_client()

        async def invalid_guard():
            raise RuntimeError('An async guard must never be accepted')

        with self.assertRaisesRegex(TypeError, 'must be synchronous'):
            await client.request('fixture/echo', before_send=invalid_guard)
        await client.request('fixture/state')
        self.assertEqual(self.audited(audit, 'fixture/echo'), [])

    async def test_disconnect_fails_all_dispatched_pending_requests(self):
        client, _ = await self.new_client()
        waiting = [asyncio.create_task(client.request('fixture/noAck', {'tag': tag}, timeout=3))
                   for tag in ('one', 'two')]
        await self.event('fixture/received', tag='one')
        await self.event('fixture/received', tag='two')
        await client.notify('fixture/drop')
        results = await asyncio.wait_for(asyncio.gather(*waiting, return_exceptions=True), 2)
        self.assertTrue(all(isinstance(result, DeliveryUnknown) for result in results))
        disconnected, _ = await self.event('bridge/runtimeDisconnected')
        self.assertEqual(disconnected['params']['reason'], 'transport_closed')
        with self.assertRaises(RuntimeDisconnected):
            await client.request('fixture/echo')

    async def test_reconnect_separates_generations_and_rejects_stale_responses(self):
        client, _ = await self.new_client()
        first = await client.request('fixture/echo', {'tag': 'generation-one'})
        await client.notify('fixture/drop')
        await self.event('bridge/runtimeDisconnected', generation=1)
        await client.connect()
        second = await client.request('fixture/replay', {'staleId': first['requestId']})
        self.assertEqual(second['tag'], 'current-response')
        self.assertTrue(first['requestId'].startswith('b1:'))
        self.assertTrue(second['requestId'].startswith('b2:'))
        _, generation = await self.event('fixture/ready', generation=2)
        self.assertEqual(generation, 2)

    async def test_reconnect_cancels_old_generation_consumer(self):
        client, _ = await self.new_client()
        entered = asyncio.Event()
        release = asyncio.Event()
        old_completed = []

        async def slow_consumer(message, generation):
            if message.get('method') == 'fixture/note' and generation == 1:
                entered.set()
                await release.wait()
                old_completed.append(message)

        client.add_listener(slow_consumer)
        await client.request('fixture/notify', {'tag': 'old'})
        await asyncio.wait_for(entered.wait(), 2)
        with self.assertRaises(DeliveryUnknown):
            await client.request('fixture/ackLost')
        await client.connect()
        release.set()
        await client.request('fixture/notify', {'tag': 'new'})
        _, generation = await self.event('fixture/note', tag='new', generation=2)
        self.assertEqual(generation, 2)
        self.assertEqual(old_completed, [])

    async def test_close_only_reaps_owned_child_and_fails_its_pending_request(self):
        first, _ = await self.new_client()
        second, _ = await self.new_client()
        first_process = first._process
        second_pid = (await second.request('fixture/state'))['pid']
        pending = asyncio.create_task(first.request('fixture/noAck', {'tag': 'closing'}, timeout=3))
        await self.event('fixture/received', tag='closing')
        await first.close()
        with self.assertRaises(DeliveryUnknown):
            await pending
        self.assertIsNotNone(first_process.returncode)
        self.assertEqual((await second.request('fixture/state'))['pid'], second_pid)
        self.assertTrue(second.connected)
        await first.close()  # Idempotent cleanup must not affect the other process.

    async def test_stderr_and_malformed_rpc_contents_never_leak(self):
        output, errors = io.StringIO(), io.StringIO()
        client, _ = await self.new_client()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            with self.assertRaises(DeliveryUnknown) as raised:
                await client.request('fixture/stderrThenInvalid', timeout=2)
            event, _ = await self.event('bridge/runtimeDisconnected')
        self.assertGreater(client.stderr_bytes, 0)
        self.assertEqual(event['params']['reason'], 'transport_or_protocol_error')
        diagnostics = output.getvalue() + errors.getvalue() + str(raised.exception) + json.dumps(self.all_events)
        self.assertNotIn(SYNTHETIC_SECRET, diagnostics)

    async def test_rpc_error_redacts_tokens_without_losing_error_code(self):
        client, _ = await self.new_client()
        with self.assertRaises(RpcError) as raised:
            await client.request('fixture/rpcError')
        self.assertEqual(raised.exception.code, -32000)
        self.assertEqual(raised.exception.data['detail'], 'safe-detail')
        self.assertEqual(raised.exception.data['accessToken'], '[REDACTED]')
        self.assertNotIn(SYNTHETIC_SECRET, str(raised.exception))
        self.assertTrue(client.connected)


class EndpointValidationTests(unittest.TestCase):
    def test_rejects_userinfo_prefix_bypass_and_nonlocal_plaintext(self):
        for endpoint in (
            'ws://127.0.0.1:123@remote.invalid/',
            'ws://localhost:123@remote.invalid/',
            'ws://remote.invalid:123/',
            'wss://user:password@remote.invalid/',
            'ws://127.0.0.1:123/#fragment',
            'ws://127.0.0.1:65536/',
            'ws://127.0.0.1:not-a-port/',
            'wss://',
            'http://127.0.0.1:123/',
            'unix://relative.sock',
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                NativeClient(endpoint=endpoint)

    def test_accepts_loopback_and_tls_websocket_forms(self):
        for endpoint in ('ws://127.0.0.1:123/', 'ws://localhost:123/',
                         'ws://[::1]:123/', 'wss://remote.invalid/'):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(NativeClient(endpoint=endpoint).attachment_mode, 'existing-runtime')

    def test_unix_endpoint_uses_the_platform_transport(self):
        endpoint = 'unix:///tmp/synthetic-fixture.sock'
        if os.name == 'nt':
            with self.assertRaisesRegex(ValueError, 'official byte proxy'):
                NativeClient(endpoint=endpoint)
        else:
            self.assertEqual(NativeClient(endpoint=endpoint).attachment_mode, 'existing-runtime')


class NativeWebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_closing_attachment_preserves_external_server_and_second_client(self):
        methods = []
        authorizations = []
        sockets = set()
        initialized_count = 0

        async def websocket(request):
            nonlocal initialized_count
            authorizations.append(request.headers.get('Authorization'))
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            sockets.add(ws)
            try:
                async for frame in ws:
                    if frame.type != aiohttp.WSMsgType.TEXT:
                        continue
                    message = json.loads(frame.data)
                    methods.append(message.get('method'))
                    if message.get('method') == 'initialize':
                        result = {'userAgent': 'loopback-fixture/1'}
                    elif message.get('method') == 'initialized':
                        initialized_count += 1
                        continue
                    else:
                        result = message.get('params', {})
                    await ws.send_json({'id': message['id'], 'result': result})
            finally:
                sockets.discard(ws)
            return ws

        async def health(request):
            return web.json_response({'alive': True})

        app = web.Application()
        app.router.add_get('/rpc', websocket)
        app.router.add_get('/health', health)
        runner = web.AppRunner(app)
        await runner.setup()
        clients = []
        try:
            site = web.TCPSite(runner, '127.0.0.1', 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            endpoint = f'ws://127.0.0.1:{port}/rpc'
            first = NativeClient(endpoint=endpoint, bearer_token='fixture-only-token')
            second = NativeClient(endpoint=endpoint)
            clients.extend((first, second))
            await first.connect()
            await second.connect()
            self.assertEqual(await first.request('fixture/echo', {'tag': 'first'}), {'tag': 'first'})
            self.assertEqual(first.attachment_mode, 'existing-runtime')
            self.assertIsNone(first._process)
            await first.close()
            self.assertEqual(await second.request('fixture/echo', {'tag': 'survives'}), {'tag': 'survives'})
            async with aiohttp.ClientSession() as session:
                async with session.get(f'http://127.0.0.1:{port}/health') as response:
                    self.assertEqual(await response.json(), {'alive': True})
            third = NativeClient(endpoint=endpoint)
            clients.append(third)
            await third.connect()
            self.assertEqual(await third.request('fixture/echo', {'tag': 'reattached'}), {'tag': 'reattached'})
            self.assertEqual(initialized_count, 3)
            self.assertEqual(authorizations, ['Bearer fixture-only-token', None, None])
            self.assertFalse(any(method and ('shutdown' in method or 'stop' in method) for method in methods))
        finally:
            for client in clients:
                await client.close()
            for ws in list(sockets):
                await ws.close()
            await runner.cleanup()


if __name__ == '__main__':
    unittest.main()
