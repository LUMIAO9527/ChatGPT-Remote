"""Small authenticated HTTP surface; no arbitrary RPC forwarding or UI control."""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import secrets
from urllib.parse import urlsplit

from aiohttp import web

from .core import Bridge, BridgeError


def make_app(bridge: Bridge, management_token: str, *, public_origin: str | None = None) -> web.Application:
    if not isinstance(management_token, str) or len(management_token) < 24:
        raise ValueError('Management token must have at least 24 characters')

    @web.middleware
    async def errors(request, handler):
        try:
            origin = request.headers.get('Origin')
            allowed_origins = {f'{request.scheme}://{request.host}'}
            if public_origin:
                allowed_origins.add(public_origin)
            if origin and origin not in allowed_origins:
                raise BridgeError(403, 'cross_origin_request')
            response = await handler(request)
            if not response.prepared:
                response.headers['Cache-Control'] = 'no-store'
                response.headers['X-Content-Type-Options'] = 'nosniff'
            return response
        except BridgeError as exc:
            return web.json_response({'ok': False, 'code': exc.code, 'error': str(exc)},
                                     status=exc.status, headers={'Cache-Control': 'no-store'})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError):
            return web.json_response({'ok': False, 'code': 'invalid_request'}, status=400)

    app = web.Application(middlewares=[errors], client_max_size=256 * 1024)

    def device(request):
        header = request.headers.get('Authorization', '')
        if not header.startswith('Bearer '):
            raise BridgeError(401, 'pairing_required')
        return bridge.authenticate(header[7:])

    def target(request):
        scope, host = request.query.get('accountScope'), request.query.get('hostId')
        if not scope or not host:
            raise BridgeError(400, 'host_and_account_scope_required')
        return scope, host

    async def body(request):
        if request.content_type != 'application/json':
            raise BridgeError(415, 'json_required')
        value = await request.json()
        if not isinstance(value, dict):
            raise BridgeError(400, 'object_required')
        return value

    async def health(request):
        return web.json_response({'ok': True, 'service': 'desktop-bridge', 'protocol': 1,
                                  'connected': bridge.runtime.connected and not bridge.frozen,
                                  'backend': 'native', 'hostId': bridge.host_id, 'independentThreads': True,
                                  'sharedDesktopVerified': False, 'connectionError': bridge.connection_error})

    async def hosts(request):
        return web.json_response({'ok': True, 'hosts': bridge.hosts(device(request))})

    def require_management(request):
        try:
            remote = ipaddress.ip_address(request.remote or '')
            host = ipaddress.ip_address(request.url.host) if request.url.host != 'localhost' else remote
            local = remote.is_loopback and host.is_loopback
        except ValueError:
            local = False
        supplied = request.headers.get('X-Management-Token', '')
        if not local or not secrets.compare_digest(supplied, management_token):
            raise BridgeError(403, 'local_management_required')

    async def manage(request):
        require_management(request)
        if request.method == 'GET':
            return web.json_response({'ok': True, **bridge.device_state()})
        value = await body(request)
        action = value.get('action')
        if action == 'cancelTicket' and set(value) == {'action'}:
            bridge.store.clear_tickets()
        elif action == 'rename' and set(value) == {'action', 'deviceId', 'name'}:
            bridge.rename_device(value['deviceId'], value['name'])
        elif action == 'revoke' and set(value) == {'action', 'deviceId'}:
            bridge.revoke_device(value['deviceId'])
        else:
            raise BridgeError(400, 'invalid_management_request')
        return web.json_response({'ok': True, **bridge.device_state()})

    async def pair(request):
        value = await body(request)
        if value.get('action') == 'ticket':
            require_management(request)
            if set(value) - {'action', 'followAccount'}:
                raise BridgeError(400, 'invalid_ticket_request')
            result = bridge.issue_ticket(value.get('followAccount', False))
        else:
            if set(value) - {'ticket', 'name'}:
                raise BridgeError(400, 'invalid_pairing_request')
            result = bridge.pair(value.get('ticket'), value.get('name', 'Phone'))
        return web.json_response({'ok': True, **result})

    def route_origin(value):
        if not isinstance(value, str) or len(value) > 300:
            raise BridgeError(400, 'invalid_route_origin')
        url = urlsplit(value)
        if (url.scheme != 'https' or not url.hostname or url.username or url.password
                or url.path or url.query or url.fragment or url.port == 0):
            raise BridgeError(400, 'invalid_route_origin')
        return f'https://{url.netloc}'

    async def route_ticket(request):
        who = device(request)
        scope, host = target(request)
        value = await body(request)
        origin = route_origin(value.get('origin'))
        ticket = bridge.route_ticket(who, scope, host, request.headers['Authorization'][7:], origin)
        return web.json_response({'ok': True, 'ticket': ticket})

    async def claim_route(request):
        value = await body(request)
        result = bridge.claim_route(value.get('ticket'), route_origin(value.get('origin')))
        return web.json_response({'ok': True, **result})

    async def threads(request):
        who = device(request)
        scope, host = target(request)
        archived = request.query.get('archived', 'false')
        if archived not in ('true', 'false'):
            raise BridgeError(400, 'invalid_archived_filter')
        result = await bridge.list_threads(who, scope, cursor=request.query.get('cursor'),
                                           limit=int(request.query.get('limit', '30')), host_id=host,
                                           archived=archived == 'true', search=request.query.get('search'))
        return web.json_response({'ok': True, **result})

    async def projects(request):
        who = device(request)
        scope, host = target(request)
        result = await bridge.list_projects(who, scope, cursor=request.query.get('cursor'),
                                             limit=int(request.query.get('limit', '50')), host_id=host)
        return web.json_response({'ok': True, **result})

    async def permissions(request):
        who = device(request)
        scope, host = target(request)
        result = await bridge.list_permissions(who, scope, thread=request.query.get('threadId'),
                                                cursor=request.query.get('cursor'), host_id=host)
        return web.json_response({'ok': True, **result})

    async def models(request):
        who = device(request)
        scope, host = target(request)
        result = await bridge.list_models(who, scope, cursor=request.query.get('cursor'),
                                          limit=int(request.query.get('limit', '50')), host_id=host)
        return web.json_response({'ok': True, **result})

    async def thread(request):
        who = device(request)
        scope, host = target(request)
        result = await bridge.read_thread(who, scope, request.match_info['thread'], host_id=host)
        return web.json_response({'ok': True, **result})

    async def upload(request):
        who = device(request)
        scope, host = target(request)
        result = await bridge.upload(who, scope, host, request.query.get('name'), request.content_length,
                                     request.content.iter_chunked(65536))
        return web.json_response({'ok': True, 'attachment': result}, status=201)

    async def command(request):
        who = device(request)
        result = await bridge.command(who, await body(request))
        return web.json_response({'ok': True, **result}, status=202 if result['state'] == 'dispatching' else 200)

    async def history(request):
        who = device(request)
        scope, host = target(request)
        result = await bridge.history_page(who, scope, request.match_info['thread'], request.match_info['kind'],
                                           cursor=request.query.get('cursor'), limit=int(request.query.get('limit', '30')),
                                           sort_direction=request.query.get('sortDirection'),
                                           turn_id=request.query.get('turnId'), host_id=host)
        return web.json_response({'ok': True, **result})

    async def command_status(request):
        who = device(request)
        scope, host = target(request)
        result = await bridge.reconcile_command(who, scope, request.match_info['command'], host_id=host)
        return web.json_response({'ok': True, **result})

    async def events(request):
        who = device(request)
        scope, host = target(request)
        threads = request.query.get('threadIds', '').split(',')
        after = request.headers.get('Last-Event-ID') or request.query.get('after')
        sub, backlog, cursor = await bridge.subscribe(who, scope, threads, after, host_id=host)
        response = web.StreamResponse(headers={
            'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-store',
            'X-Accel-Buffering': 'no', 'X-Content-Type-Options': 'nosniff'})

        async def write(event):
            value = json.dumps(event, ensure_ascii=False, separators=(',', ':'))
            prefix = f"id: {event['cursor']}\n" if event.get('cursor') else ''
            packet = (prefix + 'data: ' + value + '\n\n').encode()
            if len(packet) > 2 * 1024 * 1024:
                terminal = {'type': 'resync_required', 'terminal': True,
                            'data': {'reason': 'event_too_large', 'resumeAfter': event.get('cursor')}}
                packet = ('data: ' + json.dumps(terminal) + '\n\n').encode()
                await asyncio.wait_for(response.write(packet), 10)
                raise ConnectionError('Snapshot resynchronization required')
            await asyncio.wait_for(response.write(packet), 10)

        try:
            await response.prepare(request)
            await write({'type': 'ready', 'data': {'cursor': cursor, 'accountScope': scope}})
            for event in backlog:
                if sub.closed:
                    break
                await write(event)
            while True:
                try:
                    event = await asyncio.wait_for(sub.queue.get(), 15)
                except TimeoutError:
                    await asyncio.wait_for(response.write(b': keepalive\n\n'), 10)
                    continue
                await write(event)
                if event.get('terminal'):
                    break
        except (ConnectionError, TimeoutError, RuntimeError):
            pass
        finally:
            bridge.unsubscribe(sub)
            with contextlib.suppress(ConnectionError, RuntimeError, TimeoutError):
                await asyncio.wait_for(response.write_eof(), 2)
        return response

    app.add_routes([web.get('/v1/health', health), web.post('/v1/pair', pair),
                    web.get('/v1/manage', manage), web.post('/v1/manage', manage),
                    web.get('/v1/hosts', hosts), web.get('/v1/threads', threads),
                    web.get('/v1/models', models), web.get('/v1/projects', projects),
                    web.get('/v1/permissions', permissions),
                    web.post('/v1/routes/ticket', route_ticket), web.post('/v1/routes/claim', claim_route),
                    web.get('/v1/threads/{thread}', thread), web.get('/v1/events', events),
                    web.get('/v1/threads/{thread}/{kind:turns|items}', history),
                    web.post('/v1/uploads', upload), web.post('/v1/commands', command), web.get('/v1/commands/{command}', command_status)])
    return app
