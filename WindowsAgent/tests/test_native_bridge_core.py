"""Synthetic protocol tests: no credentials, desktop mutations, or model calls."""
import asyncio
from contextlib import AsyncExitStack
import copy
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from native_bridge.core import Bridge, BridgeError
from native_bridge.http_server import make_app
from native_bridge.runtime import DeliveryUnknown, RpcError
from native_bridge.store import Store, canonical, digest
from aiohttp.test_utils import TestClient, TestServer


class FakeRuntime:
    def __init__(self):
        self.generation, self.connected = 0, False
        self.attachment_mode = 'existing-runtime'
        self.identity = {'account': {'userId': 'synthetic-user-a'},
                         'workspaceRouting': {'chatgptAccountId': 'synthetic-account-a'}}
        self.threads = {'thread-a', 'thread-b'}
        self.listeners, self.calls, self.responses = [], [], []
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.block_thread = None
        self.block_before_write = None
        self.unknown = False
        self.saved_pages = None
        self.user_event_before_loss = False
        self.persist_new_threads = True
        self.block_create_reply = False

    def add_listener(self, callback):
        self.listeners.append(callback)

    async def connect(self):
        if not self.connected:
            self.generation += 1
            self.connected = True

    async def close(self):
        self.connected = False

    async def emit(self, method, params, ident=None, generation=None):
        msg = {'method': method, 'params': params}
        if ident is not None:
            msg['id'] = ident
        for listener in self.listeners:
            await listener(msg, generation or self.generation)

    async def request(self, method, params=None, timeout=30, before_send=None):
        if self.block_before_write == method:
            self.entered.set()
            await self.release.wait()
        if before_send:
            before_send()
        self.calls.append((method, copy.deepcopy(params)))
        if method == 'account/read':
            return copy.deepcopy(self.identity)
        if method == 'thread/list':
            assert params.get('currentAccountOnly') is True
            chosen = set(params.get('includedThreadIds', self.threads)) & self.threads
            return {'data': [{'id': t} for t in sorted(chosen)], 'nextCursor': None}
        if method == 'thread/resume' and params['threadId'] not in self.threads:
            raise RpcError(-32600, 'no rollout found for thread id')
        if method in ('thread/read', 'thread/resume'):
            return {'thread': {'id': params['threadId'], 'turns': []}}
        if method == 'thread/turns/list':
            page = params.get('cursor')
            return {'data': [{'id': 'turn-older' if page else 'turn-newest', 'items': [], 'status': 'completed',
                              'itemsView': 'summary'}], 'nextCursor': None if page else 'synthetic-next-turns',
                    'backwardsCursor': 'synthetic-reverse-turns'}
        if method == 'thread/items/list':
            if self.saved_pages is not None:
                return copy.deepcopy(self.saved_pages.get(params.get('cursor'), {'data': [], 'nextCursor': None}))
            return {'data': [{'turnId': params.get('turnId', 'turn-newest'),
                              'item': {'id': 'item-1', 'type': 'agentMessage', 'text': 'synthetic saved text'}}],
                    'nextCursor': None, 'backwardsCursor': 'synthetic-reverse-items'}
        if method == 'thread/start':
            if self.persist_new_threads:
                self.threads.add('thread-new')
            if self.block_create_reply:
                self.entered.set()
                await self.release.wait()
            return {'thread': {'id': 'thread-new'}}
        if method == 'turn/start':
            if self.block_thread == params['threadId']:
                self.entered.set()
                await self.release.wait()
            if self.unknown:
                if self.user_event_before_loss:
                    await self.emit('item/completed', {'threadId': params['threadId'], 'turnId': 'turn-proven',
                                                       'item': {'type': 'userMessage', 'id': 'item-proven',
                                                                'clientId': params['clientUserMessageId'], 'content': []}})
                raise DeliveryUnknown('synthetic ACK loss')
            return {'turn': {'id': 'turn-1'}}
        if method == 'turn/steer':
            if self.unknown:
                raise DeliveryUnknown('synthetic steer ACK loss')
            return {'turnId': params['expectedTurnId']}
        return {}

    async def respond(self, request_id, result, before_send=None):
        if before_send:
            before_send()
        self.responses.append((request_id, result))


class CoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'bridge.sqlite'
        self.store = Store(self.path)
        self.runtime = FakeRuntime()
        self.bridge = Bridge(self.runtime, self.store, reconnect=False)
        await self.bridge.start()
        self.device, self.token = self.new_device(True)
        self.scope = self.bridge.scope

    def new_device(self, follow=False):
        ticket = self.bridge.issue_ticket(follow)['ticket']
        paired = self.bridge.pair(ticket)
        return self.bridge.authenticate(paired['token']), paired['token']

    def command(self, ident='command-a', thread='thread-a', operation='turn.start', payload=None):
        return {'commandId': ident, 'hostId': 'local', 'accountScope': self.scope,
                'threadId': thread, 'operation': operation,
                'payload': payload if payload is not None else {'input': [{'type': 'text', 'text': 'synthetic message'}]}}

    async def asyncTearDown(self):
        await self.bridge.close()
        self.store.close()
        self.tmp.cleanup()

    async def test_independent_subscriptions_attach_explicit_threads(self):
        a, _, _ = await self.bridge.subscribe(self.device, self.scope, ['thread-a'])
        b, _, _ = await self.bridge.subscribe(self.device, self.scope, ['thread-b'])
        await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'a'})
        self.assertEqual((await a.queue.get())['threadId'], 'thread-a')
        self.assertTrue(b.queue.empty())
        resumes = [params for method, params in self.runtime.calls if method == 'thread/resume']
        self.assertEqual(resumes, [{'threadId': 'thread-a', 'excludeTurns': True},
                                   {'threadId': 'thread-b', 'excludeTurns': True}])

    async def test_created_thread_is_usable_before_catalog_persistence(self):
        self.runtime.persist_new_threads = False
        result = await self.bridge.command(self.device, self.command('create', thread=None, operation='thread.create',
                                                                     payload={'textOnly': True}))
        self.assertEqual(result['state'], 'acknowledged')
        self.assertEqual(result['result']['thread']['id'], 'thread-new')
        self.assertNotIn('thread-new', self.runtime.threads)
        self.assertEqual([p for m, p in self.runtime.calls if m == 'thread/start'], [{'environments': []}])
        before = len(self.runtime.calls)
        sub, _, _ = await self.bridge.subscribe(self.device, self.scope, ['thread-new'])
        self.assertFalse(sub.closed)
        self.assertEqual(self.runtime.calls[before:], [])
        read = await self.bridge.read_thread(self.device, self.scope, 'thread-new')
        self.assertEqual(read['thread']['id'], 'thread-new')
        self.assertTrue(read['firstTurnPending'])
        first_turn = await self.bridge.command(self.device, self.command('first-turn', thread='thread-new'))
        self.assertEqual(first_turn['state'], 'acknowledged')
        self.assertFalse((await self.bridge.read_thread(self.device, self.scope, 'thread-new'))['firstTurnPending'])
        self.assertEqual(sum(method == 'thread/resume' for method, _ in self.runtime.calls), 0)
        self.assertEqual(sum(method == 'turn/start' for method, _ in self.runtime.calls), 1)
        with self.assertRaises(BridgeError):
            await self.bridge.authorize_thread(self.device, self.scope, 'unproven-new-thread')
        await self.runtime.emit('account/updated', {'reason': 'login'})
        self.assertEqual(self.bridge.fresh_created, {})
        with self.assertRaises(BridgeError) as caught:
            await self.bridge.authorize_thread(self.device, self.scope, 'thread-new')
        self.assertEqual(caught.exception.code, 'thread_not_authorized')

    async def test_first_turn_hint_is_only_for_untouched_local_creation(self):
        normal = await self.bridge.read_thread(self.device, self.scope, 'thread-a')
        self.assertFalse(normal['firstTurnPending'])
        await self.bridge.command(self.device, self.command('new-empty', thread=None,
            operation='thread.create', payload={'textOnly': True}))
        self.assertTrue((await self.bridge.read_thread(self.device, self.scope, 'thread-new'))['firstTurnPending'])
        # An independently initiated turn, not only this phone's own send, clears the hint.
        await self.runtime.emit('turn/started', {'threadId': 'thread-new', 'turn': {'id': 'external-turn'}})
        self.assertFalse((await self.bridge.read_thread(self.device, self.scope, 'thread-new'))['firstTurnPending'])
        self.assertIn('thread-new', self.bridge.fresh_created)

    async def test_first_turn_hint_does_not_survive_account_or_runtime_changes(self):
        await self.bridge.command(self.device, self.command('new-empty', thread=None,
            operation='thread.create', payload={}))
        self.assertTrue((await self.bridge.read_thread(self.device, self.scope, 'thread-new'))['firstTurnPending'])
        await self.runtime.emit('account/updated', {'reason': 'login'})
        self.assertFalse((await self.bridge.read_thread(self.device, self.scope, 'thread-new'))['firstTurnPending'])

    async def test_created_thread_late_response_does_not_grant_new_account_access(self):
        self.runtime.persist_new_threads = False
        self.runtime.block_create_reply = True
        pending = asyncio.create_task(self.bridge.command(self.device, self.command('create-old', thread=None,
                                      operation='thread.create', payload={'textOnly': True})))
        await self.runtime.entered.wait()
        self.runtime.identity['account']['userId'] = 'synthetic-user-b'
        await self.runtime.emit('account/updated', {'reason': 'login'})
        self.runtime.release.set()
        with self.assertRaises(BridgeError):
            await pending
        self.assertEqual(self.bridge.fresh_created, {})
        self.assertNotIn('thread-new', self.bridge.owned)

    async def test_text_only_is_boolean_and_does_not_expose_environment_configuration(self):
        for value in ('true', 1, None, []):
            with self.assertRaises(BridgeError) as caught:
                await self.bridge.command(self.device, self.command('invalid-create', thread=None,
                                          operation='thread.create', payload={'textOnly': value}))
            self.assertEqual(caught.exception.code, 'invalid_text_only')
        with self.assertRaises(BridgeError):
            await self.bridge.command(self.device, self.command('environments', thread=None,
                                      operation='thread.create', payload={'environments': []}))
        result = await self.bridge.command(self.device, self.command('normal-create', thread=None,
                                          operation='thread.create', payload={'textOnly': False}))
        self.assertEqual(result['state'], 'acknowledged')
        self.assertEqual([p for m, p in self.runtime.calls if m == 'thread/start'], [{}])

    async def test_read_and_mutation_reject_foreign_thread(self):
        with self.assertRaises(BridgeError) as caught:
            await self.bridge.read_thread(self.device, self.scope, 'foreign-thread')
        self.assertEqual(caught.exception.code, 'thread_not_authorized')
        self.assertFalse(any(m == 'thread/read' for m, _ in self.runtime.calls))
        with self.assertRaises(BridgeError):
            await self.bridge.command(self.device, self.command(thread='foreign-thread'))
        self.assertFalse(any(m == 'turn/start' for m, _ in self.runtime.calls))

    async def test_native_history_pages_and_bound_cursors(self):
        read = await self.bridge.read_thread(self.device, self.scope, 'thread-a')
        self.assertTrue(read['historyPaged'])
        self.assertEqual([p for m, p in self.runtime.calls if m == 'thread/read'][-1]['includeTurns'], False)
        first = await self.bridge.history_page(self.device, self.scope, 'thread-a', 'turns', limit=1)
        self.assertEqual(first['data'][0]['id'], 'turn-newest')
        self.assertNotEqual(first['nextCursor'], 'synthetic-next-turns')
        second = await self.bridge.history_page(self.device, self.scope, 'thread-a', 'turns', cursor=first['nextCursor'])
        self.assertEqual(second['data'][0]['id'], 'turn-older')
        self.assertIsNone(second['nextCursor'])
        items = await self.bridge.history_page(self.device, self.scope, 'thread-a', 'items', turn_id='turn-newest')
        self.assertEqual(items['data'][0]['turnId'], 'turn-newest')
        for thread, kind, cursor in [('thread-b', 'turns', first['nextCursor']),
                                     ('thread-a', 'items', first['nextCursor']),
                                     ('thread-a', 'turns', first['nextCursor'] + 'tampered')]:
            with self.assertRaises(BridgeError) as caught:
                await self.bridge.history_page(self.device, self.scope, thread, kind, cursor=cursor)
            self.assertEqual(caught.exception.code, 'invalid_or_foreign_history_cursor')
        other_scope = self.bridge.scope + '-changed'
        with self.assertRaises(BridgeError):
            self.bridge._history_cursor(['local', other_scope, 'thread-a', 'turns', None], encoded=first['nextCursor'])

    async def test_history_http_routes_are_read_only_and_paged(self):
        async with TestClient(TestServer(make_app(self.bridge, 'synthetic-management-token-for-tests'))) as client:
            query = {'hostId': 'local', 'accountScope': self.scope, 'limit': '1'}
            headers = {'Authorization': 'Bearer ' + self.token}
            first = await client.get('/v1/threads/thread-a/turns', params=query, headers=headers)
            value = await first.json()
            self.assertEqual(first.status, 200)
            query['cursor'] = value['nextCursor']
            second = await client.get('/v1/threads/thread-a/turns', params=query, headers=headers)
            self.assertEqual((await second.json())['data'][0]['id'], 'turn-older')
            items = await client.get('/v1/threads/thread-a/items', params={'hostId': 'local', 'accountScope': self.scope,
                                                                         'turnId': 'turn-newest'}, headers=headers)
            self.assertEqual(items.status, 200)
            self.assertFalse(any(method in ('thread/resume', 'turn/start') for method, _ in self.runtime.calls))

    async def test_duplicate_inflight_command_and_parallel_threads(self):
        self.runtime.block_thread = 'thread-a'
        first = asyncio.create_task(self.bridge.command(self.device, self.command()))
        await self.runtime.entered.wait()
        duplicate = await self.bridge.command(self.device, self.command())
        self.assertEqual(duplicate['state'], 'dispatching')
        second = await self.bridge.command(self.device, self.command('command-b', 'thread-b'))
        self.assertEqual(second['state'], 'acknowledged')
        self.runtime.release.set()
        self.assertEqual((await first)['state'], 'acknowledged')
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 2)
        conflict = self.command(payload={'input': [{'type': 'text', 'text': 'changed'}]})
        with self.assertRaises(BridgeError) as caught:
            await self.bridge.command(self.device, conflict)
        self.assertEqual(caught.exception.code, 'command_conflict')

    async def test_ack_loss_never_retries_and_crash_marks_dispatch_unknown(self):
        self.runtime.unknown = True
        first = await self.bridge.command(self.device, self.command())
        self.assertEqual(first['state'], 'unknown')
        self.assertEqual((await self.bridge.command(self.device, self.command()))['state'], 'unknown')
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 1)
        self.store.reserve(self.device['id'], self.scope, 'crash', digest('x'), 'thread-b', 'turn.start')
        self.store.close()
        self.store = Store(self.path)
        self.bridge.store = self.store
        self.assertEqual(self.store.command(self.device['id'], self.scope, 'crash')['state'], 'unknown')

    async def test_start_and_steer_receipts_expose_exact_client_message_correlation(self):
        start = await self.bridge.command(self.device, self.command('start-correlated'))
        steer = await self.bridge.command(self.device, self.command('steer-correlated', operation='turn.steer',
            payload={'input': [{'type': 'text', 'text': 'synthetic follow-up'}], 'expectedTurnId': 'turn-1'}))
        sent = {m: p for m, p in self.runtime.calls if m in ('turn/start', 'turn/steer')}
        self.assertEqual(start['result']['clientUserMessageId'], sent['turn/start']['clientUserMessageId'])
        self.assertEqual(steer['result']['clientUserMessageId'], sent['turn/steer']['clientUserMessageId'])
        self.assertNotEqual(start['result']['clientUserMessageId'], steer['result']['clientUserMessageId'])
        self.assertEqual(steer['result']['turnId'], 'turn-1')
        self.assertEqual(steer['state'], 'acknowledged')

    async def test_unknown_steer_requires_exact_client_id_even_with_the_same_turn(self):
        self.runtime.unknown = True
        body = self.command('steer-lost', operation='turn.steer',
            payload={'input': [{'type': 'text', 'text': 'synthetic follow-up'}], 'expectedTurnId': 'turn-existing'})
        initial = await self.bridge.command(self.device, body)
        self.assertEqual(initial['state'], 'unknown')
        sent_id = next(p['clientUserMessageId'] for m, p in self.runtime.calls if m == 'turn/steer')
        entry = {'turnId': 'turn-existing', 'item': {'type': 'userMessage', 'id': 'same-turn-old-message',
                                                   'clientId': 'unrelated-older-message', 'content': []}}
        self.runtime.saved_pages = {None: {'data': [entry], 'nextCursor': None}}
        unknown = await self.bridge.reconcile_command(self.device, self.scope, 'steer-lost')
        self.assertEqual(unknown['state'], 'unknown')
        with self.assertRaises(BridgeError) as caught:
            await self.bridge.command(self.device, self.command('blocked-by-steer'))
        self.assertEqual(caught.exception.code, 'thread_dispatch_pending')
        entry['item'].update(id='exact-steered-message', clientId=sent_id)
        recovered = await self.bridge.reconcile_command(self.device, self.scope, 'steer-lost')
        self.assertEqual(recovered['state'], 'acknowledged')
        self.assertEqual(recovered['result']['evidence']['itemId'], 'exact-steered-message')
        self.assertEqual(recovered['result']['clientUserMessageId'], sent_id)
        self.assertEqual(sum(m == 'turn/steer' for m, _ in self.runtime.calls), 1)
        self.runtime.unknown = False
        after = await self.bridge.command(self.device, self.command('unblocked-after-exact-proof'))
        self.assertEqual(after['state'], 'acknowledged')

    async def test_create_and_steer_acknowledgements_can_be_recovered_from_http_ledger(self):
        async with TestClient(TestServer(make_app(self.bridge, 'synthetic-management-token-for-tests'))) as client:
            headers = {'Authorization': 'Bearer ' + self.token}
            query = {'hostId': 'local', 'accountScope': self.scope}
            create = self.command('create-http-ack', thread=None, operation='thread.create', payload={'textOnly': True})
            steer = self.command('steer-http-ack', operation='turn.steer',
                payload={'input': [{'type': 'text', 'text': 'synthetic follow-up'}], 'expectedTurnId': 'turn-1'})
            for body in (create, steer):
                response = await client.post('/v1/commands', headers=headers, json=body)
                self.assertEqual(response.status, 200)
                # Ignore the POST receipt as a disconnected mobile client would.
                response.release()
                recovered = await (await client.get('/v1/commands/' + body['commandId'],
                                                    params=query, headers=headers)).json()
                self.assertEqual(recovered['state'], 'acknowledged')
                self.assertEqual(recovered['operation'], body['operation'])
            self.assertEqual(sum(m == 'thread/start' for m, _ in self.runtime.calls), 1)
            self.assertEqual(sum(m == 'turn/steer' for m, _ in self.runtime.calls), 1)

    async def test_unknown_send_reconciles_from_matching_authoritative_history_without_resend(self):
        self.runtime.unknown = True
        initial = await self.bridge.command(self.device, self.command())
        self.assertEqual(initial['state'], 'unknown')
        supplied_id = next(p['clientUserMessageId'] for m, p in self.runtime.calls if m == 'turn/start')
        self.runtime.saved_pages = {
            None: {'data': [{'turnId': 'turn-other', 'item': {'type': 'userMessage', 'id': 'other',
                                                           'clientId': 'unrelated', 'content': []}}], 'nextCursor': 'next'},
            'next': {'data': [{'turnId': 'turn-proven', 'item': {'type': 'userMessage', 'id': 'item-proven',
                                                              'clientId': supplied_id, 'content': []}}], 'nextCursor': None}}
        recovered = await self.bridge.reconcile_command(self.device, self.scope, 'command-a')
        self.assertEqual(recovered['state'], 'acknowledged')
        self.assertEqual(recovered['result']['evidence']['source'], 'native_history')
        self.assertEqual(recovered['result']['turn']['id'], 'turn-proven')
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 1)
        self.runtime.unknown = False
        next_command = await self.bridge.command(self.device, self.command('next-explicit-command'))
        self.assertEqual(next_command['state'], 'acknowledged')
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 2)

    async def test_unknown_send_no_match_stays_unknown_and_scan_is_bounded(self):
        self.runtime.unknown = True
        await self.bridge.command(self.device, self.command())
        self.runtime.saved_pages = {None: {'data': [], 'nextCursor': 'one'},
                                    'one': {'data': [], 'nextCursor': 'two'},
                                    'two': {'data': [], 'nextCursor': 'three'}}
        recovered = await self.bridge.reconcile_command(self.device, self.scope, 'command-a')
        self.assertEqual(recovered['state'], 'unknown')
        self.assertEqual(sum(m == 'thread/items/list' for m, _ in self.runtime.calls), 3)
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 1)
        with self.assertRaises(BridgeError):
            await self.bridge.command(self.device, self.command('different-command'))
        old_scope = self.scope
        self.runtime.identity['account']['userId'] = 'synthetic-user-b'
        await self.runtime.emit('account/updated', {'reason': 'login'})
        before = len(self.runtime.calls)
        with self.assertRaises(BridgeError):
            await self.bridge.reconcile_command(self.device, old_scope, 'command-a')
        self.assertEqual(len(self.runtime.calls), before)

    async def test_authoritative_event_evidence_survives_later_ack_timeout(self):
        self.runtime.unknown = True
        self.runtime.user_event_before_loss = True
        result = await self.bridge.command(self.device, self.command())
        self.assertEqual(result['state'], 'acknowledged')
        self.assertEqual(result['result']['evidence']['source'], 'native_event')
        self.assertEqual(result['result']['evidence']['meaning'], 'message_observed_not_turn_completed')
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 1)

    async def test_get_command_status_reconciles_read_only(self):
        self.runtime.unknown = True
        await self.bridge.command(self.device, self.command())
        supplied_id = next(p['clientUserMessageId'] for m, p in self.runtime.calls if m == 'turn/start')
        self.runtime.saved_pages = {None: {'data': [{'turnId': 'turn-http',
            'item': {'type': 'userMessage', 'id': 'item-http', 'clientId': supplied_id, 'content': []}}], 'nextCursor': None}}
        async with TestClient(TestServer(make_app(self.bridge, 'synthetic-management-token-for-tests'))) as client:
            response = await client.get('/v1/commands/command-a', params={'hostId': 'local', 'accountScope': self.scope},
                                        headers={'Authorization': 'Bearer ' + self.token})
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())['state'], 'acknowledged')
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 1)

    async def test_account_change_isolates_devices_events_and_old_responses(self):
        bound, _ = self.new_device(False)
        sub, _, _ = await self.bridge.subscribe(self.device, self.scope, ['thread-a'])
        self.runtime.block_thread = 'thread-a'
        pending = asyncio.create_task(self.bridge.command(self.device, self.command()))
        await self.runtime.entered.wait()
        self.runtime.identity['account']['userId'] = 'synthetic-user-b'
        self.runtime.threads = {'thread-c'}
        await self.runtime.emit('account/updated', {'reason': 'login'})
        self.assertNotEqual(self.bridge.scope, self.scope)
        self.assertTrue(sub.closed)
        self.assertEqual((await sub.queue.get())['type'], 'account_changed')
        with self.assertRaises(BridgeError):
            self.bridge.hosts(bound)
        self.assertEqual(self.bridge.hosts(self.device)[0]['accountScope'], self.bridge.scope)
        await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'late-old'})
        self.assertTrue(sub.queue.empty())
        self.runtime.release.set()
        with self.assertRaises(BridgeError):
            await pending
        receipt = self.store.command(self.device['id'], self.scope, 'command-a')
        self.assertEqual(receipt['state'], 'unknown')
        self.assertNotIn('turn', receipt['result'])

    async def test_same_owner_workspace_ready_preserves_scope(self):
        await self.runtime.emit('account/updated', {'reason': 'workspaceRoutingReady'})
        self.assertEqual(self.bridge.scope, self.scope)
        self.assertFalse(self.bridge.frozen)

    async def test_account_change_while_queued_prevents_mutation_dispatch(self):
        self.runtime.block_before_write = 'turn/start'
        pending = asyncio.create_task(self.bridge.command(self.device, self.command()))
        await self.runtime.entered.wait()
        self.runtime.identity['account']['userId'] = 'synthetic-user-b'
        await self.runtime.emit('account/updated', {'reason': 'login'})
        self.runtime.release.set()
        with self.assertRaises(BridgeError):
            await pending
        self.assertEqual(sum(m == 'turn/start' for m, _ in self.runtime.calls), 0)
        receipt = self.store.command(self.device['id'], self.scope, 'command-a')
        self.assertEqual(receipt['state'], 'rejected')
        self.assertFalse(receipt['result']['dispatched'])

    async def test_identity_change_commits_owner_and_scope_atomically(self):
        old_owner = self.store.meta('owner')
        self.store.db.executescript("""
            CREATE TRIGGER reject_new_scope BEFORE INSERT ON meta
            WHEN NEW.key='scope' BEGIN SELECT RAISE(ABORT,'synthetic persistence failure'); END;
        """)
        self.runtime.identity['account']['userId'] = 'synthetic-user-b'
        with self.assertRaises(sqlite3.IntegrityError):
            await self.bridge.refresh_account()
        self.assertEqual(self.store.meta('owner'), old_owner)
        self.assertEqual(self.store.meta('scope'), self.scope)
        self.assertEqual(self.bridge.owner, old_owner)
        self.assertEqual(self.bridge.scope, self.scope)
        self.assertTrue(self.bridge.frozen)

    async def test_bridge_database_is_private_on_posix(self):
        if os.name != 'nt':
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            for suffix in ('-wal', '-shm'):
                sidecar = Path(str(self.path) + suffix)
                if sidecar.exists():
                    self.assertEqual(sidecar.stat().st_mode & 0o077, 0)

    async def test_missing_account_identity_fails_closed(self):
        self.runtime.identity = {'account': {'type': 'chatgpt'}}
        with self.assertRaises(BridgeError):
            await self.bridge.refresh_account()
        self.assertTrue(self.bridge.frozen)
        with self.assertRaises(BridgeError):
            self.bridge.issue_ticket()

    async def test_read_thread_recovers_pending_approval_without_replaying_a_request(self):
        await self.bridge.authorize_thread(self.device, self.scope, 'thread-a')
        await self.runtime.emit('item/commandExecution/requestApproval',
            {'threadId': 'thread-a', 'turnId': 'turn-1', 'command': 'synthetic test command',
             'availableDecisions': ['accept', 'decline']}, ident='synthetic-native-request')
        read = await self.bridge.read_thread(self.device, self.scope, 'thread-a')
        self.assertEqual(len(read['pendingApprovals']), 1)
        approval = read['pendingApprovals'][0]
        self.assertEqual(approval['state'], 'waiting')
        self.assertEqual(approval['decisions'], ['accept', 'decline'])
        self.assertEqual(approval['request']['command'], 'synthetic test command')
        other = await self.bridge.read_thread(self.device, self.scope, 'thread-b')
        self.assertEqual(other['pendingApprovals'], [])
        await self.bridge.command(self.device, self.command('approve-readback', operation='approval.respond',
            payload={'requestId': approval['requestId'], 'decision': 'accept'}))
        read = await self.bridge.read_thread(self.device, self.scope, 'thread-a')
        self.assertEqual(read['pendingApprovals'][0]['state'], 'response_written')
        await self.runtime.emit('serverRequest/resolved',
                               {'threadId': 'thread-a', 'requestId': 'synthetic-native-request'})
        self.assertEqual((await self.bridge.read_thread(self.device, self.scope, 'thread-a'))['pendingApprovals'], [])
        self.assertEqual(len(self.runtime.responses), 1)

    async def test_approval_snapshot_is_cleared_on_account_change(self):
        await self.bridge.authorize_thread(self.device, self.scope, 'thread-a')
        await self.runtime.emit('item/fileChange/requestApproval',
                               {'threadId': 'thread-a', 'turnId': 'turn-1'}, ident=9)
        self.assertEqual(len((await self.bridge.read_thread(self.device, self.scope, 'thread-a'))['pendingApprovals']), 1)
        self.runtime.identity['account']['userId'] = 'synthetic-user-b'
        await self.runtime.emit('account/updated', {'reason': 'login'})
        with self.assertRaises(BridgeError):
            await self.bridge.read_thread(self.device, self.scope, 'thread-a')
        current = await self.bridge.read_thread(self.device, self.bridge.scope, 'thread-a')
        self.assertEqual(current['pendingApprovals'], [])

    async def test_approval_single_attempt_and_duplicate_notification(self):
        other, _ = self.new_device(True)
        await self.bridge.authorize_thread(self.device, self.scope, 'thread-a')
        params = {'threadId': 'thread-a', 'turnId': 'turn-1', 'itemId': 'item-1',
                  'availableDecisions': ['accept', 'decline']}
        await self.runtime.emit('item/commandExecution/requestApproval', params, ident=7)
        await self.runtime.emit('item/commandExecution/requestApproval', params, ident=7)
        self.assertEqual(len(self.bridge.approvals), 1)
        request = next(iter(self.bridge.approvals))
        payload = {'requestId': request, 'decision': 'accept'}
        results = await asyncio.gather(self.bridge.command(self.device, self.command('approval-a', operation='approval.respond', payload=payload)),
                                       self.bridge.command(other, self.command('approval-b', operation='approval.respond', payload=payload)))
        self.assertEqual(len(self.runtime.responses), 1)
        self.assertEqual(sorted(r['state'] for r in results), ['rejected', 'response_written'])
        self.assertFalse(next(r for r in results if r['state'] == 'response_written')['result']['upstreamAcknowledged'])

    async def test_sse_replay_and_slow_consumer_bounded(self):
        sub, _, cursor = await self.bridge.subscribe(self.device, self.scope, ['thread-a'])
        await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'same'})
        await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'same'})
        self.bridge.unsubscribe(sub)
        restored, backlog, _ = await self.bridge.subscribe(self.device, self.scope, ['thread-a'], cursor)
        self.assertEqual(len(backlog), 2)
        self.assertLess(backlog[0]['seq'], backlog[1]['seq'])
        for _ in range(130):
            await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'x'})
        self.assertTrue(restored.closed)
        self.assertEqual(restored.queue.qsize(), 1)
        self.assertEqual((await restored.queue.get())['type'], 'resync_required')

    async def test_resolved_approval_is_not_available_for_late_response(self):
        await self.bridge.authorize_thread(self.device, self.scope, 'thread-a')
        params = {'threadId': 'thread-a', 'turnId': 'turn-1', 'itemId': 'item-1'}
        await self.runtime.emit('item/fileChange/requestApproval', params, ident=7)
        request = next(iter(self.bridge.approvals))
        await self.runtime.emit('serverRequest/resolved', {'threadId': 'thread-a', 'requestId': '7'})
        self.assertIn(request, self.bridge.approvals)
        await self.runtime.emit('serverRequest/resolved', {'threadId': 'thread-a', 'requestId': 7})
        self.assertNotIn(request, self.bridge.approvals)
        with self.assertRaises(BridgeError) as caught:
            await self.bridge.command(self.device, self.command('late-approval', operation='approval.respond',
                                                               payload={'requestId': request, 'decision': 'accept'}))
        self.assertEqual(caught.exception.code, 'approval_expired')
        self.assertEqual(self.runtime.responses, [])

    async def test_disconnect_drops_old_generation_and_requires_resync(self):
        sub, _, _ = await self.bridge.subscribe(self.device, self.scope, ['thread-a'])
        old_generation = self.runtime.generation
        self.runtime.connected = False
        await self.runtime.emit('bridge/runtimeDisconnected', {'reason': 'synthetic_disconnect'})
        self.assertTrue(self.bridge.frozen)
        self.assertTrue(sub.closed)
        await self.runtime.connect()
        await self.bridge.refresh_account()
        restored, _, _ = await self.bridge.subscribe(self.device, self.scope, ['thread-a'])
        await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'stale'},
                                generation=old_generation)
        self.assertTrue(restored.queue.empty())
        await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'fresh'})
        self.assertEqual((await restored.queue.get())['data']['delta'], 'fresh')

    async def test_expired_and_foreign_cursor_fail_explicitly(self):
        self.store.event_limit = 2
        sub, _, cursor = await self.bridge.subscribe(self.device, self.scope, ['thread-a'])
        for _ in range(3):
            await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'x'})
        with self.assertRaises(BridgeError) as caught:
            await self.bridge.subscribe(self.device, self.scope, ['thread-a'], cursor)
        self.assertEqual(caught.exception.code, 'resync_required')
        with self.assertRaises(BridgeError) as caught:
            await self.bridge.subscribe(self.device, self.scope, ['thread-a'], 'foreign:0')
        self.assertEqual(caught.exception.code, 'invalid_or_foreign_cursor')

    async def test_large_sse_event_explains_snapshot_recovery(self):
        async with TestClient(TestServer(make_app(self.bridge, 'synthetic-management-token-for-tests'))) as client:
            response = await client.get('/v1/events', params={'hostId': 'local', 'accountScope': self.scope,
                                                             'threadIds': 'thread-a'},
                                        headers={'Authorization': 'Bearer ' + self.token})
            await response.content.readuntil(b'\n\n')
            await self.runtime.emit('item/agentMessage/delta', {'threadId': 'thread-a', 'delta': 'x' * (2*1024*1024)})
            terminal = await response.content.readuntil(b'\n\n')
            self.assertIn(b'resync_required', terminal)
            self.assertIn(b'event_too_large', terminal)
            self.assertIn(b'resumeAfter', terminal)
            await response.read()

    async def test_http_management_ticket_single_use_and_scoped_reads(self):
        management = 'synthetic-management-token-for-tests'
        async with TestClient(TestServer(make_app(self.bridge, management))) as client:
            response = await client.post('/v1/pair', json={'action': 'ticket'})
            self.assertEqual(response.status, 403)
            response = await client.post('/v1/pair', json={'action': 'ticket', 'followAccount': True},
                                         headers={'X-Management-Token': management})
            ticket = (await response.json())['ticket']
            first = await client.post('/v1/pair', json={'ticket': ticket})
            token = (await first.json())['token']
            second = await client.post('/v1/pair', json={'ticket': ticket})
            self.assertEqual(second.status, 403)
            headers = {'Authorization': 'Bearer ' + token}
            good = await client.get('/v1/threads', params={'hostId': 'local', 'accountScope': self.scope}, headers=headers)
            self.assertEqual(good.status, 200)
            stale = await client.get('/v1/threads', params={'hostId': 'local', 'accountScope': 'old'}, headers=headers)
            self.assertEqual(stale.status, 409)

    async def test_nx_host_pairing_works_before_an_account_connects(self):
        runtime = FakeRuntime()
        management = {'X-Management-Token': 'synthetic-management-token-for-tests'}
        async with AsyncExitStack() as stack:
            store = Store(self.path.parent / 'offline' / 'native.sqlite3')
            stack.callback(store.close)
            bridge = Bridge(runtime, store, host_id='nx-test', reconnect=False, host_pairing=True)
            stack.push_async_callback(bridge.close)
            client = await stack.enter_async_context(TestClient(TestServer(make_app(bridge, management['X-Management-Token']))))
            bound = await client.post('/v1/pair', json={'action': 'ticket'}, headers=management)
            self.assertEqual(bound.status, 503)
            denied = await client.post('/v1/pair', json={'action': 'ticket', 'followAccount': True})
            self.assertEqual(denied.status, 403)
            issued = await client.post('/v1/pair', json={'action': 'ticket', 'followAccount': True}, headers=management)
            self.assertEqual(issued.status, 200)
            ticket = (await issued.json())['ticket']
            status = await (await client.get('/v1/manage', headers=management)).json()
            self.assertFalse(status['accountReady'])
            self.assertTrue(status['pairingReady'])
            self.assertTrue(status['ticketPending'])
            paired = await client.post('/v1/pair', json={'ticket': ticket})
            self.assertEqual(paired.status, 200)
            device = await paired.json()
            self.assertTrue(device['followAccount'])
            self.assertEqual((await client.post('/v1/pair', json={'ticket': ticket})).status, 403)
            status = await (await client.get('/v1/manage', headers=management)).json()
            self.assertFalse(status['ticketPending'])
            self.assertEqual(status['devices'][0]['id'], device['deviceId'])
            headers = {'Authorization': 'Bearer ' + device['token']}
            hosts = await (await client.get('/v1/hosts', headers=headers)).json()
            self.assertEqual(hosts['hosts'][0]['status'], 'unavailable')
            self.assertIsNone(hosts['hosts'][0]['accountScope'])
            target = {'hostId': 'nx-test', 'accountScope': 'unknown'}
            self.assertEqual((await client.get('/v1/threads', params=target, headers=headers)).status, 503)
            self.assertFalse(runtime.calls)
            await bridge.start()
            target['accountScope'] = bridge.scope
            self.assertEqual((await client.get('/v1/threads', params=target, headers=headers)).status, 200)
            runtime.identity['account']['userId'] = 'synthetic-user-b'
            await bridge.refresh_account()
            self.assertEqual((await client.get('/v1/threads', params=target, headers=headers)).status, 409)
            target['accountScope'] = bridge.scope
            self.assertEqual((await client.get('/v1/threads', params=target, headers=headers)).status, 200)


if __name__ == '__main__':
    unittest.main()
