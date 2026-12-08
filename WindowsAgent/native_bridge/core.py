"""Account-scoped, focus-independent commands and durable event delivery."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field

from .runtime import DeliveryUnknown, RpcError, RuntimeDisconnected, redact
from .store import Store, canonical, digest


class BridgeError(Exception):
    def __init__(self, status: int, code: str, message: str | None = None):
        super().__init__(message or code)
        self.status, self.code = status, code


class DispatchRejected(BridgeError):
    """The transport's final pre-write guard rejected the request; zero dispatch."""


@dataclass(eq=False)
class Subscription:
    scope: str
    threads: set[str]
    device_id: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=128))
    closed: bool = False


class Bridge:
    APPROVALS = {'item/commandExecution/requestApproval', 'item/fileChange/requestApproval'}
    OPERATIONS = {'thread.create', 'turn.start', 'turn.interrupt', 'turn.steer', 'approval.respond'}
    ACCOUNT_EVENTS = {'account/updated', 'account/login/completed', 'account/logout/completed',
                      'account/workspaceRouting/updated'}
    THREAD_SOURCES = ['appServer', 'cli', 'vscode', 'exec', 'unknown']

    def __init__(self, runtime, store: Store, host_id: str = 'local', *, reconnect=True, host_pairing=False):
        self.runtime, self.store, self.host_id = runtime, store, host_id
        self.pairing_owner = f'host:{host_id}' if host_pairing else None
        self.owner = self.store.meta('owner')
        self.scope = self.store.meta('scope')
        self.generation = 0
        self.frozen = True
        self.revision = 0
        self.owned: set[str] = set()
        self.fresh_created: dict[str, tuple] = {}
        self.first_turn_pending: set[str] = set()
        self.approvals: dict[str, dict] = {}
        self.subscriptions: set[Subscription] = set()
        self.account_lock = asyncio.Lock()
        self.reconnect = reconnect
        self._supervisor = None
        self._closed = False
        self.connection_error = 'not_connected'
        self._model_pages = {}
        self._route_tickets = {}
        self._cursor_key = self.store.meta('history_cursor_key')
        if not self._cursor_key:
            self._cursor_key = self.store.meta('history_cursor_key', secrets.token_hex(32))
        self.runtime.add_listener(self._on_message)

    async def start(self, *, allow_offline=False):
        if allow_offline:
            if self._supervisor is None:
                self._supervisor = asyncio.create_task(self._watch_runtime())
            return
        await self.runtime.connect()
        self.generation = self.runtime.generation
        await self.refresh_account()
        if self.reconnect:
            self._supervisor = asyncio.create_task(self._watch_runtime())

    async def _watch_runtime(self):
        delay = .5
        while not self._closed:
            await asyncio.sleep(delay)
            try:
                if not self.runtime.connected:
                    self._freeze('runtime_disconnected')
                    await self.runtime.connect()
                    self.generation = self.runtime.generation
                    await self.refresh_account()
                    self._publish(None, 'resync_required', {'reason': 'upstream_reconnected'})
                elif self.frozen:
                    await self.refresh_account()
                delay = 1
            except Exception as exc:
                self.connection_error = exc.code if isinstance(exc, BridgeError) else 'runtime_unavailable'
                delay = min(delay * 2, 8)

    def _finish_subscription(self, sub, reason):
        if sub.closed:
            return
        sub.closed = True
        while not sub.queue.empty():
            sub.queue.get_nowait()
        sub.queue.put_nowait({'type': reason, 'accountScope': sub.scope, 'terminal': True,
                             'data': {'reason': reason}})

    def _freeze(self, reason):
        self.frozen = True
        self.connection_error = reason
        self.revision += 1
        self.owned.clear()
        self.fresh_created.clear()
        self.first_turn_pending.clear()
        self._model_pages.clear()
        self._route_tickets.clear()
        self.approvals.clear()
        for sub in list(self.subscriptions):
            self._finish_subscription(sub, reason)

    async def refresh_account(self):
        async with self.account_lock:
            generation, revision = self.runtime.generation, self.revision
            try:
                result = await self.runtime.request('account/read', {})
                if generation != self.runtime.generation or revision != self.revision:
                    raise BridgeError(409, 'account_changed')
                account = result.get('account') or {}
                user = account.get('userId') or result.get('userId')
                routing = result.get('workspaceRouting') or account.get('workspaceRouting') or {}
                account_id = routing.get('chatgptAccountId')
                if not isinstance(user, str) or not user or not isinstance(account_id, str) or not account_id:
                    raise BridgeError(503, 'account_identity_unavailable')
                owner = digest(canonical([user, account_id]))
                if owner != self.owner or not self.scope:
                    self._freeze('account_changed')
                    new_scope = secrets.token_hex(16)
                    self.store.set_identity(owner, new_scope)
                    self.owner, self.scope = owner, new_scope
                self.generation = generation
                self.frozen = False
                self.connection_error = None
            except BaseException:
                self._freeze('account_unavailable')
                raise

    def authenticate(self, token: str):
        if not token or len(token) > 256:
            raise BridgeError(401, 'pairing_required')
        device = self.store.device(token)
        if not device:
            raise BridgeError(401, 'pairing_required')
        return device

    def _require_device(self, device_id: str):
        if not self.store.has_device(device_id):
            raise BridgeError(401, 'pairing_required')

    def _guard(self, device, scope: str, host_id: str | None = None):
        self._require_device(device['id'])
        if host_id is not None and host_id != self.host_id:
            raise BridgeError(404, 'host_not_found')
        if self.frozen or not self.runtime.connected or self.generation != self.runtime.generation:
            raise BridgeError(503, 'runtime_or_account_unavailable')
        if not device['follow_account'] and device['owner'] != self.owner:
            raise BridgeError(403, 'device_account_mismatch')
        if scope != self.scope:
            raise BridgeError(409, 'account_changed')
        return self.scope, self.generation, self.revision

    def _same(self, stamp):
        if self.frozen or not self.runtime.connected or stamp != (self.scope, self.runtime.generation, self.revision):
            raise BridgeError(409, 'account_or_runtime_changed')

    def _before_send(self, stamp, request_id=None, approval=None, *, device_id=None):
        try:
            self._same(stamp)
            if device_id is not None:
                self._require_device(device_id)
            if approval is not None and self.approvals.get(request_id) is not approval:
                raise BridgeError(409, 'approval_expired')
        except BridgeError as exc:
            raise DispatchRejected(exc.status, exc.code) from None

    def hosts(self, device):
        if self.owner and not device['follow_account'] and device['owner'] != self.owner:
            raise BridgeError(403, 'device_account_mismatch')
        return [{'hostId': self.host_id, 'accountScope': self.scope,
                 'status': 'connected' if self._active_owner() else 'unavailable',
                 'attachmentMode': self.runtime.attachment_mode,
                 'sharedDesktopVerified': False,
                 'connectionError': self.connection_error,
                 'capabilities': {'threadRead': True, 'turnStart': True, 'turnInterrupt': True,
                                  'turnSteer': True, 'approvalRespond': True, 'upstreamReplay': False,
                                  'historyPagination': True, 'modelList': True, 'independentThreads': True,
                                  'attachments': True, 'projects': True, 'permissionProfiles': True,
                                  'routeTransfer': True},
                 'generation': self.runtime.generation}]

    def _active_owner(self):
        if not self.frozen and self.runtime.connected and self.generation == self.runtime.generation:
            return self.owner
        return None

    def issue_ticket(self, follow_account=False):
        if type(follow_account) is not bool:
            raise BridgeError(400, 'invalid_follow_account')
        owner = (self.pairing_owner if follow_account else None) or self._active_owner()
        if not owner:
            raise BridgeError(503, 'account_identity_unavailable')
        return {'ticket': self.store.issue_ticket(owner, follow_account),
                'expiresIn': 120, 'followAccount': follow_account}

    def pair(self, ticket, name='Phone'):
        owner = self._active_owner()
        if not owner and not self.pairing_owner:
            raise BridgeError(503, 'account_identity_unavailable')
        if not isinstance(ticket, str) or not 10 <= len(ticket) <= 256 or not isinstance(name, str) or len(name) > 100:
            raise BridgeError(400, 'invalid_pairing')
        try:
            return self.store.pair(ticket, name.strip() or 'Phone', owner, self.pairing_owner)
        except ValueError:
            raise BridgeError(403, 'invalid_or_expired_ticket') from None

    def route_ticket(self, device, scope, host, token, origin):
        stamp = self._guard(device, scope, host)
        now = time.monotonic()
        self._route_tickets = {key: row for key, row in self._route_tickets.items()
                               if row[0] > now and row[1] != device['id']}
        if len(self._route_tickets) >= 64:
            raise BridgeError(429, 'route_ticket_limit')
        ticket = secrets.token_urlsafe(32)
        self._route_tickets[digest(ticket)] = (now + 90, device['id'], stamp, origin, token)
        return ticket

    def claim_route(self, ticket, origin):
        if not isinstance(ticket, str) or len(ticket) != 43:
            raise BridgeError(403, 'route_ticket_expired')
        key = digest(ticket)
        row = self._route_tickets.get(key)
        if not row or row[0] <= time.monotonic() or row[3] != origin:
            raise BridgeError(403, 'route_ticket_expired')
        del self._route_tickets[key]
        _, device_id, stamp, _, token = row
        self._same(stamp)
        device = self.authenticate(token)
        if device['id'] != device_id:
            raise BridgeError(403, 'route_ticket_expired')
        return {'deviceId': device_id, 'token': token, 'followAccount': device['follow_account']}

    def device_state(self):
        owner = self._active_owner()
        return {'devices': self.store.devices(self.owner),
                'ticketPending': self.store.ticket_pending(owner, self.pairing_owner),
                'accountReady': bool(owner), 'pairingReady': bool(owner or self.pairing_owner)}

    def rename_device(self, ident, name):
        if not isinstance(ident, str) or not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise BridgeError(400, 'invalid_device_name')
        if not self.store.rename_device(ident, name.strip()):
            raise BridgeError(404, 'device_not_found')

    def revoke_device(self, ident):
        if not isinstance(ident, str):
            raise BridgeError(400, 'invalid_device')
        if not self.store.revoke_device(ident):
            raise BridgeError(404, 'device_not_found')
        for sub in list(self.subscriptions):
            if sub.device_id == ident:
                self._finish_subscription(sub, 'device_revoked')

    async def _request(self, method, params, *, stamp=None):
        try:
            kwargs = {'before_send': lambda: self._before_send(stamp)} if stamp is not None else {}
            return await self.runtime.request(method, params, **kwargs)
        except RpcError as exc:
            raise BridgeError(502, 'upstream_rpc_error', str(redact(str(exc)))) from None
        except (RuntimeDisconnected, DeliveryUnknown, TimeoutError):
            raise BridgeError(503, 'upstream_unavailable') from None

    async def authorize_thread(self, device, scope, thread):
        if not isinstance(thread, str) or not 1 <= len(thread) <= 200:
            raise BridgeError(400, 'invalid_thread_id')
        stamp = self._guard(device, scope)
        if self.fresh_created.get(thread) == stamp:
            # A successful creation response is authoritative for this exact runtime
            # and account epoch even before the native history index catches up.
            self.owned.add(thread)
            return stamp
        for archived in (False, True):
            self._same(stamp)
            result = await self._request('thread/list', {
                'currentAccountOnly': True, 'includedThreadIds': [thread], 'limit': 100,
                'archived': archived, 'sourceKinds': self.THREAD_SOURCES,
            }, stamp=stamp)
            self._same(stamp)
            if any(isinstance(row, dict) and row.get('id') == thread for row in result.get('data') or []):
                self.owned.add(thread)
                return stamp
        raise BridgeError(403, 'thread_not_authorized')

    async def list_threads(self, device, scope, *, cursor=None, limit=30, host_id=None,
                           archived=False, search=None):
        stamp = self._guard(device, scope, host_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise BridgeError(400, 'invalid_limit')
        params = {'currentAccountOnly': True, 'limit': limit, 'archived': archived,
                  'sourceKinds': self.THREAD_SOURCES}
        if search:
            if not isinstance(search, str) or len(search) > 200:
                raise BridgeError(400, 'invalid_search')
            params['searchTerm'] = search
        if cursor:
            if not isinstance(cursor, str) or len(cursor) > 4096:
                raise BridgeError(400, 'invalid_cursor')
            params['cursor'] = cursor
        result = await self._request('thread/list', params, stamp=stamp)
        self._same(stamp)
        if not isinstance(result.get('data'), list):
            raise BridgeError(502, 'invalid_upstream_threads')
        self.owned.update(r['id'] for r in result['data'] if isinstance(r, dict) and isinstance(r.get('id'), str))
        return {'hostId': self.host_id, 'accountScope': scope, **result}

    async def list_projects(self, device, scope, *, cursor=None, limit=50, host_id=None):
        stamp = self._guard(device, scope, host_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise BridgeError(400, 'invalid_limit')
        binding = [self.host_id, scope, None, 'projects', None]
        params = {'limit': limit}
        if cursor is not None:
            params['cursor'] = self._history_cursor(binding, encoded=cursor)
        result = await self._request('project/list', params, stamp=stamp)
        self._same(stamp)
        rows = result.get('data')
        if not isinstance(rows, list):
            raise BridgeError(502, 'invalid_upstream_projects')
        projects = [
            {key: row[key] for key in ('id', 'name', 'roots') if key in row}
            for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)
        ]
        return {'data': projects, 'nextCursor': self._history_cursor(binding, native=result.get('nextCursor'))}

    async def _permission_page(self, stamp, cwd, cursor=None):
        params = {'limit': 100}
        if cwd:
            params['cwd'] = cwd
        if cursor is not None:
            params['cursor'] = cursor
        result = await self._request('permissionProfile/list', params, stamp=stamp)
        self._same(stamp)
        if not isinstance(result.get('data'), list):
            raise BridgeError(502, 'invalid_upstream_permissions')
        return result

    async def list_permissions(self, device, scope, *, thread=None, cursor=None, host_id=None):
        stamp = self._guard(device, scope, host_id)
        if thread:
            stamp = await self.authorize_thread(device, scope, thread)
        cwd = await self._thread_cwd(thread, stamp) if thread else None
        binding = [self.host_id, scope, thread, 'permissions', None]
        native = self._history_cursor(binding, encoded=cursor) if cursor is not None else None
        result = await self._permission_page(stamp, cwd, native)
        return {'data': result['data'], 'nextCursor': self._history_cursor(binding, native=result.get('nextCursor'))}

    async def _thread_cwd(self, thread, stamp):
        result = await self._request('thread/read', {'threadId': thread, 'includeTurns': False}, stamp=stamp)
        self._same(stamp)
        row = result.get('thread', {})
        if row.get('id') != thread:
            raise BridgeError(502, 'thread_identity_mismatch')
        return row.get('cwd')

    async def _require_permission(self, ident, thread, stamp, cwd=None):
        if thread:
            cwd = await self._thread_cwd(thread, stamp)
        cursor, seen = None, set()
        while True:
            page = await self._permission_page(stamp, cwd, cursor)
            if any(isinstance(row, dict) and row.get('id') == ident and row.get('allowed') is True
                   for row in page['data']):
                return
            cursor = page.get('nextCursor')
            if not cursor or cursor in seen:
                raise BridgeError(403, 'permission_profile_unavailable')
            seen.add(cursor)

    async def list_models(self, device, scope, *, cursor=None, limit=50, host_id=None):
        stamp = self._guard(device, scope, host_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise BridgeError(400, 'invalid_limit')
        binding = [self.host_id, scope, None, 'models', None]
        native_cursor = self._history_cursor(binding, encoded=cursor) if cursor is not None else None
        cache_key = (stamp, cursor, limit)
        cached = self._model_pages.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        params = {'limit': limit}
        if native_cursor is not None:
            params['cursor'] = native_cursor
        result = await self._request('model/list', params)
        self._same(stamp)
        if not isinstance(result.get('data'), list):
            raise BridgeError(502, 'invalid_upstream_models')
        response = {'hostId': self.host_id, 'accountScope': scope, 'data': result['data'],
                    'nextCursor': self._history_cursor(binding, native=result.get('nextCursor'))}
        if len(self._model_pages) >= 16:
            self._model_pages.clear()
        self._model_pages[cache_key] = (time.monotonic() + 5, response)
        return response

    async def read_thread(self, device, scope, thread, *, host_id=None):
        self._guard(device, scope, host_id)
        stamp = await self.authorize_thread(device, scope, thread)
        result = await self._request('thread/read', {'threadId': thread, 'includeTurns': False})
        self._same(stamp)
        if result.get('thread', {}).get('id') != thread:
            raise BridgeError(502, 'thread_identity_mismatch')
        approvals = [{'requestId': request_id, 'method': ref['method'], 'request': ref['params'],
                      'decisions': ref['decisions'], 'state': self.store.approval_state(scope, request_id)}
                     for request_id, ref in self.approvals.items()
                     if ref['thread'] == thread and (ref['scope'], ref['generation'], ref['revision']) == stamp]
        return {'hostId': self.host_id, 'accountScope': scope, 'historyPaged': True,
                **result, 'pendingApprovals': approvals,
                'firstTurnPending': self.fresh_created.get(thread) == stamp and thread in self.first_turn_pending}

    def _history_cursor(self, binding, native=None, encoded=None):
        if encoded is not None:
            try:
                if not isinstance(encoded, str) or len(encoded) > 16384:
                    raise ValueError()
                data, signature = encoded.rsplit('.', 1)
                expected = hmac.new(self._cursor_key.encode(), data.encode(), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(expected, signature):
                    raise ValueError()
                value = json.loads(base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)))
                if value.get('binding') != binding or not isinstance(value.get('cursor'), str):
                    raise ValueError()
                return value['cursor']
            except (ValueError, TypeError, AttributeError, UnicodeError):
                raise BridgeError(409, 'invalid_or_foreign_history_cursor') from None
        if native is None:
            return None
        if not isinstance(native, str) or len(native) > 8192:
            raise BridgeError(502, 'invalid_upstream_history_cursor')
        data = base64.urlsafe_b64encode(canonical({'binding': binding, 'cursor': native}).encode()).decode().rstrip('=')
        return data + '.' + hmac.new(self._cursor_key.encode(), data.encode(), hashlib.sha256).hexdigest()

    async def history_page(self, device, scope, thread, kind, *, cursor=None, limit=30,
                           sort_direction=None, turn_id=None, host_id=None):
        self._guard(device, scope, host_id)
        if kind not in ('turns', 'items') or type(limit) is not int or not 1 <= limit <= 100:
            raise BridgeError(400, 'invalid_history_page')
        sort_direction = sort_direction or ('desc' if kind == 'turns' else 'asc')
        if sort_direction not in ('asc', 'desc'):
            raise BridgeError(400, 'invalid_sort_direction')
        if turn_id is not None and (kind != 'items' or not isinstance(turn_id, str) or not 1 <= len(turn_id) <= 200):
            raise BridgeError(400, 'invalid_turn_filter')
        binding = [self.host_id, scope, thread, kind, turn_id]
        native_cursor = self._history_cursor(binding, encoded=cursor) if cursor is not None else None
        stamp = await self.authorize_thread(device, scope, thread)
        params = {'threadId': thread, 'limit': limit, 'sortDirection': sort_direction}
        if native_cursor is not None:
            params['cursor'] = native_cursor
        if kind == 'turns':
            params['itemsView'] = 'summary'
        elif turn_id is not None:
            params['turnId'] = turn_id
        result = await self._request(f'thread/{kind}/list', params)
        self._same(stamp)
        if not isinstance(result.get('data'), list):
            raise BridgeError(502, 'invalid_upstream_history_page')
        return {'hostId': self.host_id, 'accountScope': scope, 'threadId': thread,
                'data': result['data'], 'sortDirection': sort_direction,
                'nextCursor': self._history_cursor(binding, native=result.get('nextCursor')),
                'backwardsCursor': self._history_cursor(binding, native=result.get('backwardsCursor'))}

    def _publish(self, thread, kind, payload, scope=None):
        scope = scope or self.scope
        if not scope:
            return
        try:
            event = self.store.append(scope, thread, kind, payload)
        except Exception:
            self._freeze('storage_failure')
            raise
        for sub in list(self.subscriptions):
            if not sub.closed and sub.scope == scope and (thread is None or thread in sub.threads):
                try:
                    sub.queue.put_nowait(event)
                except asyncio.QueueFull:
                    self._finish_subscription(sub, 'resync_required')
        return event

    async def subscribe(self, device, scope, threads, after=None, *, host_id=None):
        self._guard(device, scope, host_id)
        if not isinstance(threads, (list, set)) or not 1 <= len(threads) <= 20:
            raise BridgeError(400, 'invalid_thread_subscription')
        initial_seq = self.store.db.execute('SELECT max(seq) AS n FROM events').fetchone()['n'] or 0
        for thread in threads:
            stamp = await self.authorize_thread(device, scope, thread)
            if self.fresh_created.get(thread) != stamp:
                await self._request('thread/resume', {'threadId': thread, 'excludeTurns': True}, stamp=stamp)
            self._same(stamp)
        self._guard(device, scope)
        latest = self.store.db.execute('SELECT max(seq) AS n FROM events').fetchone()['n'] or 0
        start = initial_seq
        if after is not None:
            try:
                cursor_scope, number = after.rsplit(':', 1)
                start = int(number)
                if cursor_scope != scope or start < 0:
                    raise ValueError()
            except (ValueError, AttributeError):
                raise BridgeError(409, 'invalid_or_foreign_cursor') from None
        try:
            backlog = self.store.replay(scope, set(threads), start)
        except ValueError as exc:
            raise BridgeError(409, str(exc)) from None
        sub = Subscription(scope, set(threads), device['id'])
        self.subscriptions.add(sub)
        return sub, backlog, f'{scope}:{latest}'

    def unsubscribe(self, sub):
        self.subscriptions.discard(sub)
        sub.closed = True

    async def _on_message(self, message, generation):
        if generation != self.runtime.generation or generation != self.generation:
            return
        method, params = message.get('method'), message.get('params') or {}
        if not isinstance(params, dict):
            return
        if method == 'bridge/runtimeDisconnected':
            self._freeze('runtime_disconnected')
            return
        if method in self.ACCOUNT_EVENTS:
            if params.get('reason') != 'workspaceRoutingReady':
                self._freeze('account_changed')
            with contextlib.suppress(Exception):
                await self.refresh_account()
            return
        if self.frozen:
            return
        thread_data = params.get('thread')
        thread = params.get('threadId') or (thread_data.get('id') if isinstance(thread_data, dict) else None)
        if thread not in self.owned:
            return
        if isinstance(method, str) and method.startswith(('turn/', 'item/')):
            self.first_turn_pending.discard(thread)
        if method in ('item/started', 'item/completed'):
            self._acknowledge_message(self.scope, thread, params.get('turnId'), params.get('item'), 'native_event')
        if method in ('serverRequest/resolved', 'turn/completed', 'thread/closed'):
            if method == 'thread/closed':
                self.fresh_created.pop(thread, None)
                self.first_turn_pending.discard(thread)
            turn_data = params.get('turn')
            turn_id = params.get('turnId') or (turn_data.get('id') if isinstance(turn_data, dict) else None)
            for request_id, ref in list(self.approvals.items()):
                same_native = (type(ref['nativeId']) is type(params.get('requestId'))
                               and ref['nativeId'] == params.get('requestId'))
                matches = (method == 'thread/closed' or
                           method == 'serverRequest/resolved' and same_native or
                           method == 'turn/completed' and turn_id and ref['params'].get('turnId') == turn_id)
                if ref['thread'] == thread and ref['generation'] == generation and ref['scope'] == self.scope and matches:
                    self.approvals.pop(request_id, None)
                    self.store.retire_approval(self.scope, request_id)
                    self._publish(thread, 'approval_resolved', {'requestId': request_id, 'reason': method})
            if method == 'serverRequest/resolved':
                return
        if 'id' in message:
            if method not in self.APPROVALS:
                self._publish(thread, 'native_request_required', {'method': method})
                return
            request_id = digest(canonical([self.scope, generation, self.revision, thread, method, message['id']]))
            if request_id in self.approvals:
                return
            allowed = params.get('availableDecisions', ['accept', 'decline', 'cancel'])
            decisions = [d for d in ('accept', 'decline', 'cancel') if isinstance(allowed, list) and d in allowed]
            if not decisions:
                self._publish(thread, 'native_request_required', {'method': method})
                return
            self.approvals[request_id] = {'nativeId': message['id'], 'generation': generation,
                                          'scope': self.scope, 'revision': self.revision,
                                          'thread': thread, 'params': params, 'method': method, 'decisions': decisions}
            self._publish(thread, 'approval_requested', {'requestId': request_id, 'method': method,
                                                        'request': params, 'decisions': decisions})
        elif isinstance(method, str) and method.startswith(('thread/', 'turn/', 'item/')):
            self._publish(thread, method, params)

    @staticmethod
    def _public_command(row):
        return {k: v for k, v in row.items() if not k.startswith('_')}

    def command_status(self, device, scope, ident, *, host_id=None):
        self._guard(device, scope, host_id)
        row = self.store.command(device['id'], scope, ident)
        if not row:
            raise BridgeError(404, 'command_not_found')
        return self._public_command(row)

    def _client_message_id(self, device_id, scope, ident):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, canonical(['desktop-bridge-message-v1', self.host_id,
                                                            device_id, scope, ident])))

    def _acknowledge_message(self, scope, thread, turn_id, item, source):
        if not isinstance(item, dict) or item.get('type') != 'userMessage' or not isinstance(item.get('clientId'), str):
            return False
        if not isinstance(item.get('id'), str) or not item['id'] or not isinstance(turn_id, str) or not turn_id:
            return False
        for candidate in self.store.unconfirmed_sends(scope, thread):
            expected = self._client_message_id(candidate['device'], scope, candidate['id'])
            if item['clientId'] != expected:
                continue
            result = {'clientUserMessageId': expected, 'turn': {'id': turn_id},
                      'evidence': {'type': 'userMessage', 'itemId': item['id'], 'turnId': turn_id,
                                   'source': source, 'meaning': 'message_observed_not_turn_completed'}}
            row = self.store.finish(candidate['device'], scope, candidate['id'], 'acknowledged', result)
            self._publish(thread, 'command_receipt', self._public_command(row), scope)
            return True
        return False

    async def reconcile_command(self, device, scope, ident, *, host_id=None):
        row = self.command_status(device, scope, ident, host_id=host_id)
        if row['state'] != 'unknown' or row['operation'] not in ('turn.start', 'turn.steer'):
            return row
        stamp = self._guard(device, scope, host_id)
        try:
            async with asyncio.timeout(6):
                await self.authorize_thread(device, scope, row['threadId'])
                cursor, seen = None, set()
                for _ in range(3):
                    params = {'threadId': row['threadId'], 'limit': 100, 'sortDirection': 'desc'}
                    if cursor is not None:
                        params['cursor'] = cursor
                    page = await self._request('thread/items/list', params)
                    self._same(stamp)
                    if not isinstance(page.get('data'), list):
                        break
                    for entry in page['data']:
                        if isinstance(entry, dict):
                            self._acknowledge_message(scope, row['threadId'], entry.get('turnId'),
                                                      entry.get('item'), 'native_history')
                    current = self.command_status(device, scope, ident)
                    if current['state'] != 'unknown':
                        return current
                    cursor = page.get('nextCursor')
                    if not isinstance(cursor, str) or not cursor or cursor in seen:
                        break
                    seen.add(cursor)
        except BridgeError as exc:
            self._same(stamp)
            if exc.status < 500:
                raise
        except TimeoutError:
            self._same(stamp)
        self._same(stamp)
        return self.command_status(device, scope, ident)

    async def upload(self, device, scope, host, name, size, chunks):
        from .uploads import UploadError
        stamp = self._guard(device, scope, host)

        def verify():
            self._same(stamp)
            self._require_device(device['id'])

        try:
            return await self.store.uploads.save(device['id'], scope, name, size, chunks, verify)
        except UploadError as exc:
            raise BridgeError(exc.status, exc.code) from None
        except TimeoutError:
            raise BridgeError(408, 'attachment_upload_timeout') from None

    def _command_params(self, operation, thread, payload):
        if not isinstance(payload, dict):
            raise BridgeError(400, 'invalid_payload')
        allowed = {'thread.create': {'cwd', 'model', 'textOnly', 'projectId', 'permissions'},
                   'turn.start': {'input', 'model', 'effort', 'attachmentIds', 'permissions'},
                   'turn.steer': {'input', 'expectedTurnId', 'attachmentIds'}, 'turn.interrupt': {'turnId'},
                   'approval.respond': {'requestId', 'decision'}}[operation]
        if set(payload) - allowed:
            raise BridgeError(400, 'unsupported_payload_field')
        if operation in ('turn.start', 'turn.steer'):
            items = payload.get('input')
            if not isinstance(items, list) or len(items) > 20 or (not items and not payload.get('attachmentIds')) or any(
                    not isinstance(i, dict) or set(i) != {'type', 'text'} or i.get('type') != 'text'
                    or not isinstance(i.get('text'), str) or not i['text'] or len(i['text']) > 100000 for i in items):
                raise BridgeError(400, 'text_input_required')
        for name in ('cwd', 'model', 'effort', 'turnId', 'expectedTurnId', 'requestId', 'projectId', 'permissions'):
            if name in payload and (not isinstance(payload[name], str) or not 1 <= len(payload[name]) <= 4096):
                raise BridgeError(400, 'invalid_' + name)
        if operation == 'turn.interrupt' and not payload.get('turnId'):
            raise BridgeError(400, 'turn_id_required')
        if operation == 'turn.steer' and not payload.get('expectedTurnId'):
            raise BridgeError(400, 'expected_turn_id_required')
        params = {**payload, **({'threadId': thread} if thread else {})}
        if operation == 'thread.create' and 'textOnly' in params:
            text_only = params.pop('textOnly')
            if type(text_only) is not bool:
                raise BridgeError(400, 'invalid_text_only')
            if text_only:
                params['environments'] = []
        return params

    async def command(self, device, body):
        if not isinstance(body, dict) or set(body) - {'commandId', 'hostId', 'accountScope', 'threadId', 'operation', 'payload'}:
            raise BridgeError(400, 'invalid_command')
        ident, scope, thread = body.get('commandId'), body.get('accountScope'), body.get('threadId')
        operation = body.get('operation')
        if not isinstance(ident, str) or not 1 <= len(ident) <= 128 or operation not in self.OPERATIONS:
            raise BridgeError(400, 'invalid_command')
        stamp = self._guard(device, scope, body.get('hostId'))
        if body.get('hostId') != self.host_id:
            raise BridgeError(400, 'host_id_required')
        if operation == 'thread.create' and thread is not None:
            raise BridgeError(400, 'new_thread_has_no_id')
        params = self._command_params(operation, thread, body.get('payload', {}))
        if operation in ('turn.start', 'turn.steer'):
            # Correlation only: the native protocol does not promise deduplication.
            params['clientUserMessageId'] = self._client_message_id(device['id'], scope, ident)
        fingerprint = digest(canonical(body))
        previous = self.store.command(device['id'], scope, ident)
        if previous:
            if previous['_hash'] != fingerprint:
                raise BridgeError(409, 'command_conflict')
            return self._public_command(previous)
        if operation != 'thread.create':
            await self.authorize_thread(device, scope, thread)
        if 'permissions' in params:
            await self._require_permission(params['permissions'], thread, stamp, params.get('cwd'))
        self._same(stamp)
        self._require_device(device['id'])
        attachments = params.pop('attachmentIds', [])
        if operation in ('turn.start', 'turn.steer'):
            from .uploads import UploadError
            try:
                params['input'] = [*params['input'], *self.store.uploads.resolve(attachments, device['id'], scope)]
            except UploadError as exc:
                raise BridgeError(exc.status, exc.code) from None
        approval = None
        if operation == 'approval.respond':
            approval = self.approvals.get(params.get('requestId'))
            if params.get('decision') not in ('accept', 'decline', 'cancel'):
                raise BridgeError(400, 'unsupported_approval_decision')
            if not approval or (approval['scope'], approval['generation'], approval['revision']) != stamp or approval['thread'] != thread:
                raise BridgeError(409, 'approval_expired')
            if params['decision'] not in approval['decisions']:
                raise BridgeError(400, 'approval_decision_not_offered')
        try:
            self.store.uploads.retain(attachments)
            row, fresh = self.store.reserve(device['id'], scope, ident, fingerprint, thread, operation)
        except ValueError as exc:
            raise BridgeError(409, str(exc)) from None
        if not fresh:
            return self._public_command(row)
        if operation in ('turn.start', 'turn.steer'):
            # This hint is only for an untouched, locally created thread. Once
            # any send is attempted, never infer empty history from RPC errors.
            self.first_turn_pending.discard(thread)
        state, result, claimed = 'unknown', None, False
        try:
            if approval:
                if not self.store.claim_approval(scope, params['requestId']):
                    raise BridgeError(409, 'approval_already_attempted')
                claimed = True
                self._same(stamp)
                await self.runtime.respond(approval['nativeId'], {'decision': params['decision']},
                                           before_send=lambda: self._before_send(stamp, params['requestId'], approval,
                                                                                 device_id=device['id']))
                state, result = 'response_written', {'requestId': params['requestId'], 'responseWritten': True,
                                               'upstreamAcknowledged': False}
                self.store.finish_approval(scope, params['requestId'], 'response_written')
            else:
                if operation == 'turn.start' and self.fresh_created.get(thread) != stamp:
                    await self.runtime.request('thread/resume', {'threadId': thread},
                                               before_send=lambda: self._before_send(stamp, device_id=device['id']))
                    self._same(stamp)
                method = {'thread.create': 'thread/start', 'turn.start': 'turn/start',
                          'turn.steer': 'turn/steer', 'turn.interrupt': 'turn/interrupt'}[operation]
                result = await self.runtime.request(method, params,
                                                    before_send=lambda: self._before_send(stamp, device_id=device['id']))
                self._same(stamp)
                if operation in ('turn.start', 'turn.steer') and isinstance(result, dict):
                    result = {**result, 'clientUserMessageId': params['clientUserMessageId']}
                state = 'acknowledged'
                if operation == 'thread.create':
                    new_thread = result.get('thread', {}).get('id')
                    if not isinstance(new_thread, str) or not 1 <= len(new_thread) <= 200:
                        raise BridgeError(502, 'invalid_created_thread_identity')
                    self.fresh_created[new_thread] = stamp
                    self.first_turn_pending.add(new_thread)
                    self.owned.add(new_thread)
            self._same(stamp)
        except DispatchRejected as exc:
            state, result = 'rejected', {'code': exc.code, 'dispatched': False}
        except RpcError as exc:
            state, result = 'rejected', {'code': exc.code, 'message': str(redact(str(exc)))}
        except RuntimeDisconnected:
            state, result = 'rejected', {'code': 'runtime_disconnected_before_write'}
        except (DeliveryUnknown, TimeoutError):
            state, result = 'unknown', {'code': 'delivery_unknown', 'retryAllowed': False}
        except BridgeError as exc:
            state, result = ('rejected' if exc.code == 'approval_already_attempted' else 'unknown'), {'code': exc.code}
        except asyncio.CancelledError:
            self.store.finish(device['id'], scope, ident, 'unknown', {'code': 'request_cancelled', 'retryAllowed': False})
            raise
        except Exception:
            state, result = 'unknown', {'code': 'unconfirmed_result', 'retryAllowed': False}
        if approval and claimed:
            self.store.finish_approval(scope, params['requestId'], state)
        row = self.store.finish(device['id'], scope, ident, state, result)
        self._same(stamp)
        self._publish(thread, 'command_receipt', self._public_command(row), scope)
        return self._public_command(row)

    async def close(self):
        self._closed = True
        self._freeze('bridge_closed')
        if self._supervisor:
            self._supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._supervisor
        await self.runtime.close()
