"""Native product integration using synthetic identities and a closed local endpoint.

No desktop credential files, real model calls, or user conversations are touched.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import ClientSession
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from native_bridge.core import Bridge, BridgeError
from native_bridge.runtime import RuntimeDisconnected
from native_bridge.store import Store
from native_server import DataDirectoryLock, create_runtime, make_native_app, management_state, public_url
from test_native_bridge_core import FakeRuntime


class ProductRuntime(FakeRuntime):
    def __init__(self):
        super().__init__()
        self.online = True
        self.attempted = asyncio.Event()
        self.model_entered, self.model_release = asyncio.Event(), asyncio.Event()
        self.block_models = False
        self.model_name = 'Synthetic model from upstream'

    async def connect(self):
        self.attempted.set()
        if not self.online:
            raise RuntimeDisconnected('synthetic desktop is closed')
        await super().connect()

    async def request(self, method, params=None, **kwargs):
        if method in ('project/list', 'permissionProfile/list'):
            before_send = kwargs.get('before_send')
            if before_send:
                before_send()
            self.calls.append((method,copy.deepcopy(params)))
            if method == 'project/list':
                return {'data':[{'id':'test-project', 'name':'Test project',
                                  'roots':[], 'metadata':{'ignored':'synthetic'}}]}
            return {'data':[{'id':':workspace','allowed':True},
                            {'id':':danger-full-access','allowed':False}]}
        if method == 'model/list':
            self.calls.append((method, copy.deepcopy(params)))
            result = {'data': [{'id': 'synthetic-other' if params.get('cursor') else 'synthetic-model',
                                'model': 'synthetic-native-model', 'displayName': self.model_name,
                                'isDefault': not bool(params.get('cursor'))}],
                      'nextCursor': None if params.get('cursor') else 'native-model-page-2'}
            if self.block_models:
                self.model_entered.set()
                await self.model_release.wait()
            return result
        return await super().request(method, params, **kwargs)


class NativeProductTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.web = self.root / 'web'
        self.web.mkdir()
        for name, text in {'native.html': '<!doctype html><title>Synthetic phone</title>',
                           'native.js': 'const synthetic = true;', 'mobile.css': 'body{color:#000}'}.items():
            (self.web / name).write_text(text, encoding='utf-8')
        self.runtime = ProductRuntime()
        self.store = Store(self.root / 'native.sqlite3')
        self.bridge = Bridge(self.runtime, self.store, reconnect=False)
        await self.bridge.start()
        paired = self.bridge.pair(self.bridge.issue_ticket(True)['ticket'])
        self.token = paired['token']
        self.device = self.bridge.authenticate(self.token)
        self.scope = self.bridge.scope
        self.headers = {'Authorization': 'Bearer ' + self.token}
        self.management = 'synthetic-local-management-token'
        self.client = TestClient(TestServer(make_native_app(self.bridge, self.management, web_dir=self.web,
                                                          public_origin='https://synthetic-phone.example')))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.bridge.close()
        self.store.close()
        self.temp.cleanup()

    def query(self, **kwargs):
        return {'hostId': 'local', 'accountScope': self.scope, **kwargs}

    async def test_native_assets_are_explicit_and_do_not_expose_data_files(self):
        response = await self.client.get('/')
        self.assertEqual(response.status, 200)
        self.assertIn('Synthetic phone', await response.text())
        self.assertIn("script-src 'self'", response.headers['Content-Security-Policy'])
        for path, mime in [('/native.html', 'text/html'), ('/native.js', 'text/javascript'),
                           ('/mobile.css', 'text/css')]:
            response = await self.client.get(path)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, mime)
        for path in ('/native.sqlite3', '/management-token', '/server.json', '/legacy', '/agent.py',
                     '/web/native.html', '/%2e%2e/native.sqlite3'):
            self.assertEqual((await self.client.get(path)).status, 404)

    @unittest.skipIf(os.name == 'nt', 'Windows symlink creation can require an OS privilege')
    async def test_static_symlink_cannot_escape_web_root(self):
        secret = self.root / 'synthetic-private.txt'
        secret.write_text('synthetic-private-value', encoding='utf-8')
        (self.web / 'native.js').unlink()
        (self.web / 'native.js').symlink_to(secret)
        response = await self.client.get('/native.js')
        self.assertEqual(response.status, 404)
        self.assertNotIn('synthetic-private-value', await response.text())

    async def test_capabilities_report_attachments_without_claiming_desktop_verification(self):
        health = await (await self.client.get('/v1/health')).json()
        self.assertEqual(health['backend'], 'native')
        self.assertTrue(health['connected'])
        self.assertFalse(health['sharedDesktopVerified'])
        hosts = await (await self.client.get('/v1/hosts', headers=self.headers)).json()
        host = hosts['hosts'][0]
        self.assertEqual(host['attachmentMode'], 'existing-runtime')
        self.assertTrue(host['capabilities']['independentThreads'])
        self.assertTrue(host['capabilities']['attachments'])
        self.assertFalse(host['sharedDesktopVerified'])

    async def test_real_model_pages_require_pairing_scope_and_bound_cursors(self):
        self.assertEqual((await self.client.get('/v1/models', params=self.query())).status, 401)
        self.assertEqual((await self.client.get('/v1/models', params=self.query(accountScope='old'),
                                               headers=self.headers)).status, 409)
        response = await self.client.get('/v1/models', params=self.query(limit='1'), headers=self.headers)
        self.assertEqual(response.status, 200)
        first = await response.json()
        self.assertEqual(first['data'][0]['displayName'], self.runtime.model_name)
        self.assertNotEqual(first['nextCursor'], 'native-model-page-2')
        cached = await (await self.client.get('/v1/models', params=self.query(limit='1'),
                                              headers=self.headers)).json()
        self.assertEqual(cached, first)
        second = await (await self.client.get('/v1/models', headers=self.headers,
                                               params=self.query(limit='1', cursor=first['nextCursor']))).json()
        self.assertEqual(second['data'][0]['id'], 'synthetic-other')
        self.assertIsNone(second['nextCursor'])
        self.assertEqual([p for m, p in self.runtime.calls if m == 'model/list'],
                         [{'limit': 1}, {'limit': 1, 'cursor': 'native-model-page-2'}])
        foreign = self.bridge._history_cursor(['other-host', self.scope, None, 'models', None], native='x')
        response = await self.client.get('/v1/models', params=self.query(cursor=foreign), headers=self.headers)
        self.assertEqual(response.status, 409)

    async def test_model_cache_is_invalidated_when_account_state_changes(self):
        await self.bridge.list_models(self.device, self.scope)
        self.runtime.model_name = 'Changed upstream model name'
        await self.runtime.emit('account/updated', {'reason': 'login'})
        result = await self.bridge.list_models(self.device, self.scope)
        self.assertEqual(result['data'][0]['displayName'], 'Changed upstream model name')
        self.assertEqual(sum(m == 'model/list' for m, _ in self.runtime.calls), 2)

    async def test_native_sidebar_projects_archives_and_search_keep_account_scope(self):
        self.assertEqual((await self.client.get('/v1/projects',params=self.query())).status,401)
        reply = await self.client.get('/v1/projects',headers=self.headers,params=self.query())
        self.assertEqual((await reply.json())['data'],[{'id':'test-project','name':'Test project','roots':[]}])
        reply = await self.client.get('/v1/threads',headers=self.headers,
                                      params=self.query(archived='true',search='example'))
        self.assertEqual(reply.status,200)
        method, params = self.runtime.calls[-1]
        self.assertEqual(method,'thread/list')
        self.assertIs(params['currentAccountOnly'],True)
        self.assertIs(params['archived'],True)
        self.assertEqual(params['searchTerm'],'example')

    async def test_permission_profile_requires_the_native_runtime_to_allow_it(self):
        reply = await self.client.get('/v1/permissions',headers=self.headers,
                                      params=self.query(threadId='thread-a'))
        self.assertEqual(reply.status,200)
        self.assertEqual((await reply.json())['data'][0]['id'],':workspace')
        payload = {'commandId':'permission-test','hostId':'local','accountScope':self.scope,
                   'threadId':'thread-a','operation':'turn.start','payload':{
                       'input':[{'type':'text','text':'fixture only'}],'permissions':':danger-full-access',
                   }}
        reply = await self.client.post('/v1/commands',headers=self.headers,json=payload)
        self.assertEqual(reply.status,403)
        self.assertFalse(any(method=='turn/start' for method,_ in self.runtime.calls))
        payload['payload']['permissions'] = ':workspace'
        reply = await self.client.post('/v1/commands',headers=self.headers,json=payload)
        self.assertEqual((await reply.json())['state'],'acknowledged')
        self.assertEqual(self.runtime.calls[-1][1]['permissions'],':workspace')

    async def test_route_ticket_reuses_one_device_and_requires_the_intended_origin_once(self):
        origin = 'https://lan.example'
        reply = await self.client.post('/v1/routes/ticket',headers=self.headers,
                                       params=self.query(),json={'origin':origin})
        ticket = (await reply.json())['ticket']
        self.assertNotEqual(ticket,self.token)
        payload = {'ticket':ticket,'origin':'https://other.example'}
        reply = await self.client.post('/v1/routes/claim',json=payload)
        self.assertEqual(reply.status,403)
        payload['origin'] = origin
        reply = await self.client.post('/v1/routes/claim',json=payload)
        value = await reply.json()
        self.assertEqual(value['deviceId'],self.device['id'])
        self.assertEqual(value['token'],self.token)
        reply = await self.client.post('/v1/routes/claim',json=payload)
        self.assertEqual(reply.status,403)

    async def test_late_model_response_cannot_cross_an_account_switch(self):
        self.runtime.block_models = True
        pending = asyncio.create_task(self.bridge.list_models(self.device, self.scope))
        await self.runtime.model_entered.wait()
        self.runtime.identity['account']['userId'] = 'synthetic-user-b'
        await self.runtime.emit('account/updated', {'reason': 'login'})
        self.runtime.model_release.set()
        with self.assertRaises(BridgeError) as caught:
            await pending
        self.assertEqual(caught.exception.code, 'account_or_runtime_changed')
        self.runtime.block_models = False
        current = await self.bridge.list_models(self.device, self.bridge.scope)
        self.assertEqual(current['accountScope'], self.bridge.scope)
        self.assertNotEqual(current['accountScope'], self.scope)

    async def test_origin_and_local_management_are_enforced(self):
        response = await self.client.post('/v1/pair', json={'action': 'ticket'})
        self.assertEqual(response.status, 403)
        response = await self.client.post('/v1/pair', json={'action': 'ticket'},
                                         headers={'X-Management-Token': self.management,
                                                  'Origin': 'https://untrusted.example'})
        self.assertEqual(response.status, 403)
        response = await self.client.post('/v1/pair', json={'action': 'ticket', 'followAccount': True},
                                         headers={'X-Management-Token': self.management,
                                                  'Origin': 'https://synthetic-phone.example'})
        self.assertEqual(response.status, 200)
        ticket = (await response.json())['ticket']
        paired = await self.client.post('/v1/pair', json={'ticket': ticket, 'name': 'Synthetic phone'})
        self.assertTrue((await paired.json())['followAccount'])
        self.assertEqual((await self.client.post('/v1/pair', json={'ticket': ticket})).status, 403)

    async def test_management_can_rotate_and_revoke_without_disclosing_tokens(self):
        headers = {'X-Management-Token': self.management}
        self.assertEqual((await self.client.get('/v1/manage')).status, 403)
        self.assertEqual((await self.client.get('/v1/manage', headers={**headers, 'Host': 'not-local.invalid'})).status, 403)
        one = await (await self.client.post('/v1/pair', json={'action': 'ticket'}, headers=headers)).json()
        two = await (await self.client.post('/v1/pair', json={'action': 'ticket', 'followAccount': True}, headers=headers)).json()
        self.assertEqual((await self.client.post('/v1/pair', json={'ticket': one['ticket']})).status, 403)
        paired = await (await self.client.post('/v1/pair', json={'ticket': two['ticket']})).json()
        renamed = await self.client.post('/v1/manage', json={'action': 'rename', 'name': 'Tablet QA',
                                       'deviceId': paired['deviceId']}, headers=headers)
        managed = await renamed.json()
        self.assertFalse(managed['ticketPending'])
        row = next(device for device in managed['devices'] if device['id'] == paired['deviceId'])
        self.assertEqual(row, {'id': paired['deviceId'], 'name': 'Tablet QA', 'available': True, 'followAccount': True})
        removed = await self.client.post('/v1/manage', json={'action': 'revoke', 'deviceId': paired['deviceId']}, headers=headers)
        self.assertEqual(removed.status, 200)
        restricted = await self.client.get('/v1/hosts', headers={'Authorization': 'Bearer '+paired['token']})
        self.assertEqual(restricted.status, 401)

    async def test_file_upload_is_scoped_and_turn_reuses_the_same_receipt(self):
        query = self.query(name='test notes.txt')
        data = b'notes from a paired browser'
        response = await self.client.post('/v1/uploads', data=data, params=query)
        self.assertEqual(response.status, 401)
        response = await self.client.post('/v1/uploads', data=data, params=query, headers=self.headers)
        self.assertEqual(response.status, 201)
        file = (await response.json())['attachment']
        self.assertEqual(set(file), {'id', 'name', 'size', 'image'})
        self.assertEqual(file['size'], len(data))
        png = b'\x89PNG\r\n\x1a\n' + b'header for file type detection'
        response = await self.client.post('/v1/uploads', data=png, params=self.query(name='test camera.jpg'), headers=self.headers)
        image = (await response.json())['attachment']
        self.assertTrue(image['image'])
        command = {**self.query(), 'threadId': 'thread-a', 'operation': 'turn.start',
                   'commandId': 'image-attachment', 'payload': {'input': [], 'attachmentIds': [image['id'],file['id']]}}
        other = self.bridge.pair(self.bridge.issue_ticket(True)['ticket'])
        denied = await self.client.post('/v1/commands', json=command,
            headers={'Authorization': 'Bearer ' + other['token']})
        self.assertEqual(denied.status, 404)
        for _ in range(2):
            response = await self.client.post('/v1/commands', json=command, headers=self.headers)
            self.assertTrue((await response.json())['ok'])
        calls = [params for method, params in self.runtime.calls if method == 'turn/start']
        self.assertEqual(len(calls), 1)
        inputs = calls[0]['input']
        self.assertEqual(inputs[0]['type'], 'localImage')
        self.assertEqual(Path(inputs[0]['path']).read_bytes(), png)
        self.assertEqual(inputs[1]['type'], 'text')
        self.assertIn('test notes.txt', inputs[1]['text'])
        self.assertNotIn(png.hex(), json.dumps(file))

    async def test_pairing_waits_for_known_identity_without_consuming_ticket(self):
        ticket = self.bridge.issue_ticket()['ticket']
        self.runtime.connected = False
        self.bridge._freeze('runtime_disconnected')
        response = await self.client.post('/v1/pair', json={'ticket': ticket})
        self.assertEqual(response.status, 503)
        health = await (await self.client.get('/v1/health')).json()
        self.assertFalse(health['connected'])
        self.assertEqual(health['connectionError'], 'runtime_disconnected')
        await self.runtime.connect()
        await self.bridge.refresh_account()
        response = await self.client.post('/v1/pair', json={'ticket': ticket})
        self.assertEqual(response.status, 200)

    async def test_offline_start_serves_status_and_recovers_without_restart(self):
        await self.bridge.close()
        self.runtime = ProductRuntime()
        self.runtime.online = False
        self.bridge = Bridge(self.runtime, self.store)
        await asyncio.wait_for(self.bridge.start(allow_offline=True), .2)
        self.assertTrue(self.bridge.frozen)
        with self.assertRaises(BridgeError):
            self.bridge.issue_ticket()
        await asyncio.wait_for(self.runtime.attempted.wait(), 2)
        self.runtime.online = True
        async with asyncio.timeout(4):
            while self.bridge.frozen:
                await asyncio.sleep(.02)
        self.assertEqual(self.bridge.scope, self.scope)
        self.assertIsNone(self.bridge.connection_error)
        self.assertTrue(self.bridge.issue_ticket()['ticket'])


class NativeConfigurationTests(unittest.TestCase):
    def test_management_state_refuses_remote_and_credentialed_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'server.json'
            for url in ('https://remote.example', 'http://127.0.0.1@remote.example',
                        'http://localhost:8766/forward', 'http://localhost:8766/?target=external'):
                file.write_text(json.dumps({'url': url}), encoding='utf-8')
                with self.assertRaises(ValueError):
                    management_state(directory)
            file.write_text(json.dumps({'url': 'http://127.0.0.1:8766'}), encoding='utf-8')
            self.assertEqual(management_state(directory)[2], 'http://127.0.0.1:8766')

    def test_public_url_is_an_origin_without_credentials_or_path(self):
        self.assertEqual(public_url('https://synthetic-phone.example/'), 'https://synthetic-phone.example')
        for url in ('file:///tmp', 'https://user:secret@example.test', 'https://example.test/api',
                    'https://example.test/#ticket', 'https://example.test:bad'):
            with self.assertRaises(ValueError):
                public_url(url)

    def test_data_directory_rejects_two_service_owners(self):
        with tempfile.TemporaryDirectory() as directory:
            with DataDirectoryLock(Path(directory)):
                with self.assertRaises(OSError):
                    with DataDirectoryLock(Path(directory)):
                        self.fail('second service acquired the same state database')
            with DataDirectoryLock(Path(directory)):
                pass

    def test_proxy_configuration_uses_fixed_argv_without_starting_an_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'codex.exe'
            binary.write_bytes(b'synthetic binary placeholder')
            sock = str(Path(directory) / 'desktop.sock')
            args = argparse.Namespace(endpoint=None, proxy_binary=str(binary), proxy_socket=sock,
                                      native_token_file=None)
            with patch('native_server.NativeClient') as native:
                create_runtime(args)
            supplied = native.call_args.kwargs
            self.assertEqual(supplied['proxy_command'], [str(binary), 'app-server', 'proxy', '--sock', sock])
            self.assertNotIn('command', supplied)
            self.assertNotIn('OPENAI_API_KEY', supplied['env'])


class NativeProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_keeps_phone_service_online_when_runtime_is_closed(self):
        script = Path(__file__).resolve().parents[1] / 'native_server.py'
        with tempfile.TemporaryDirectory() as directory, socket.socket() as reserved:
            reserved.bind(('127.0.0.1', 0))
            endpoint = f'ws://127.0.0.1:{reserved.getsockname()[1]}'
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(script), 'serve', '--endpoint', endpoint,
                '--data-dir', directory, '--port', '0',
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                state = json.loads(await asyncio.wait_for(process.stdout.readline(), 5))
                self.assertEqual(state['status'], 'listening')
                self.assertEqual(state['attachmentMode'], 'existing-runtime')
                self.assertFalse(state['sharedDesktopVerified'])
                async with ClientSession() as session:
                    async with session.get(state['url'] + '/v1/health') as response:
                        health = await response.json()
                        self.assertEqual(response.status, 200)
                        self.assertFalse(health['connected'])
                status = await asyncio.create_subprocess_exec(sys.executable, str(script), 'status',
                    '--data-dir', directory, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                stdout, stderr = await asyncio.wait_for(status.communicate(), 5)
                self.assertEqual(status.returncode, 0, stderr)
                self.assertFalse(json.loads(stdout)['connected'])
                pair = await asyncio.create_subprocess_exec(sys.executable, str(script), 'pair',
                    '--data-dir', directory, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                stdout, stderr = await asyncio.wait_for(pair.communicate(), 5)
                self.assertEqual(pair.returncode, 1, stderr)
                self.assertEqual(json.loads(stdout)['code'], 'account_identity_unavailable')
                self.assertIsNone(process.returncode)
            finally:
                if process.returncode is None:
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except TimeoutError:
                    process.kill()
                    await process.wait()
            if os.name != 'nt':
                self.assertEqual(process.returncode, 0)
                self.assertFalse((Path(directory) / 'server.json').exists())
            self.assertEqual(await process.stderr.read(), b'')


if __name__ == '__main__':
    unittest.main()
