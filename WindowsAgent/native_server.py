"""Opt-in native backend. Serves the phone UI while an existing runtime reconnects.

This entry point never starts a new Codex engine and never falls back to UIA.
The existing agent.py service remains available independently on its old port.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import signal
import ssl
import sys
from urllib.parse import urlencode, urlsplit

from aiohttp import ClientSession, ClientTimeout, Fingerprint, web

from app_version import APP_VERSION
from native_bridge.core import Bridge
from native_bridge.http_server import make_app
from native_bridge.runtime import NativeClient
from native_bridge.store import Store

HERE = Path(__file__).resolve().parent


def private_write(path: Path, text: str, *, exclusive=False):
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    flags |= os.O_EXCL if exclusive else os.O_TRUNC
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
        output.write(text)
        output.flush()
        os.fsync(output.fileno())
    if os.name != 'nt':
        path.chmod(0o600)


class DataDirectoryLock:
    def __init__(self, directory: Path):
        self.path, self.file = directory / 'native.lock', None

    def __enter__(self):
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        self.file = os.fdopen(descriptor, 'r+b')
        try:
            if os.name == 'nt':
                import msvcrt
                if self.path.stat().st_size == 0:
                    self.file.write(b'0')
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            self.file.close()
            self.file = None
            raise
        return self

    def __exit__(self, *_):
        if self.file:
            self.file.close()
            self.file = None


def public_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
        raise ValueError('public_url_must_be_an_http_origin')
    parsed.port
    return f'{parsed.scheme}://{parsed.netloc}'


def make_native_app(bridge: Bridge, management_token: str, *, web_dir=None, public_origin=None):
    root = Path(web_dir or HERE / 'web').resolve()
    app = make_app(bridge, management_token, public_origin=public_origin)
    assets = {'/': ('native.html', 'text/html'), '/native.html': ('native.html', 'text/html'),
              '/native.js': ('native.js', 'text/javascript'), '/mobile.css': ('mobile.css', 'text/css')}

    async def asset(request):
        filename, mime = assets[request.path]
        path = (root / filename).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise web.HTTPNotFound()
        return web.Response(body=path.read_bytes(), content_type=mime, charset='utf-8', headers={
            'Cache-Control': 'no-cache', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
            'Content-Security-Policy': "default-src 'self'; img-src 'self' data: blob:; "
                "script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
                "base-uri 'none'; frame-ancestors 'none'"})

    async def icon(request):
        return web.Response(body=(HERE / 'assets' / 'rm-mark.svg').read_bytes(), content_type='image/svg+xml')

    for route in assets:
        app.router.add_get(route, asset)
    app.router.add_get('/icon.svg', icon)
    return app


def create_runtime(args):
    if args.endpoint:
        if os.name == 'nt' and args.endpoint.startswith('unix://'):
            raise ValueError('windows_unix_socket_requires_official_proxy')
        bearer = None
        if args.native_token_file:
            token_file = Path(args.native_token_file).expanduser()
            if token_file.is_symlink() or token_file.stat().st_size > 65536:
                raise ValueError('invalid_native_token_file')
            bearer = token_file.read_text(encoding='utf-8').strip()
        verify_listener = None
        if args.desktop_host_status:
            if os.name != 'nt' or not args.endpoint.startswith('ws://127.0.0.1:') or not bearer:
                raise ValueError('desktop_host_requires_authenticated_loopback')
            from native_desktop_host import listener_verified
            status = Path(args.desktop_host_status)
            verify_listener = lambda: listener_verified(status, args.endpoint)
        return NativeClient(endpoint=args.endpoint, bearer_token=bearer, verify_listener=verify_listener)
    if not args.proxy_binary or not args.proxy_socket or args.native_token_file:
        raise ValueError('provide_endpoint_or_proxy_binary_and_socket')
    binary = Path(args.proxy_binary).expanduser()
    socket = Path(args.proxy_socket).expanduser()
    if not binary.is_absolute() or not binary.is_file() or not socket.is_absolute():
        raise ValueError('proxy_requires_absolute_binary_and_socket_paths')
    names = ('PATH', 'HOME', 'USERPROFILE', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL')
    environment = {key: os.environ[key] for key in names if key in os.environ}
    return NativeClient(proxy_command=[str(binary), 'app-server', 'proxy', '--sock', str(socket)], env=environment)


async def serve(args):
    directory = Path(args.data_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != 'nt':
        directory.chmod(0o700)
    bind = ipaddress.ip_address(args.bind)
    if not bind.is_loopback and not bind.is_unspecified:
        raise ValueError('bind_must_be_loopback_or_wildcard_for_local_management')
    if bool(args.tls_cert) != bool(args.tls_key):
        raise ValueError('provide_both_tls_cert_and_key')
    if not bind.is_loopback and not args.tls_cert and not args.allow_private_http:
        raise ValueError('remote_binding_requires_tls_or_explicit_private_http')
    if not 0 <= args.port <= 65535:
        raise ValueError('invalid_port')
    origin = public_url(args.public_url)
    tls = fingerprint = None
    if args.tls_cert:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(args.tls_cert, args.tls_key)
        certificate = Path(args.tls_cert).read_text(encoding='ascii').split('-----END CERTIFICATE-----', 1)[0]
        certificate += '-----END CERTIFICATE-----\n'
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate)).hexdigest()
    with DataDirectoryLock(directory):
        token_file = directory / 'management-token'
        if not token_file.exists():
            private_write(token_file, secrets.token_urlsafe(40), exclusive=True)
        if token_file.is_symlink() or token_file.stat().st_size > 65536:
            raise ValueError('invalid_management_token_file')
        management = token_file.read_text(encoding='utf-8').strip()
        native = create_runtime(args)
        store = Store(directory / 'native.sqlite3')
        store.clear_tickets()
        bridge = Bridge(native, store, host_id=args.host_id, host_pairing=bool(args.desktop_host_status))
        runner = site = None
        state_file, wrote_state = directory / 'server.json', False
        try:
            # Listen even when the application is closed, signed out, or temporarily unreachable.
            await bridge.start(allow_offline=True)
            runner = web.AppRunner(make_native_app(bridge, management, public_origin=origin), access_log=None,
                                   shutdown_timeout=10)
            await runner.setup()
            site = web.TCPSite(runner, args.bind, args.port, ssl_context=tls)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            local_host = '[::1]' if bind.version == 6 else '127.0.0.1'
            local_url = f'{"https" if tls else "http"}://{local_host}:{port}'
            state = {'url': local_url, 'publicUrl': origin, 'hostId': args.host_id,
                     'version': APP_VERSION, 'pid': os.getpid(), 'backend': 'native',
                     'attachmentMode': native.attachment_mode, 'sharedDesktopVerified': False,
                     'tlsFingerprint': fingerprint}
            private_write(state_file, json.dumps(state, ensure_ascii=False))
            wrote_state = True
            print(json.dumps({'status': 'listening', **state}, ensure_ascii=False), flush=True)
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(sig, stop.set)
            await stop.wait()
        finally:
            if site:
                await site.stop()
            await bridge.close()
            if runner:
                await runner.cleanup()
            store.close()
            if wrote_state:
                state_file.unlink(missing_ok=True)


def management_state(directory):
    directory = Path(directory).expanduser().resolve()
    state = json.loads((directory / 'server.json').read_text(encoding='utf-8'))
    url = state.get('url', '')
    parsed = urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or parsed.hostname not in ('localhost', '127.0.0.1', '::1')
            or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
        raise ValueError('management_target_must_be_loopback')
    return directory, state, url.rstrip('/')


async def manage(args):
    directory, state, url = management_state(args.data_dir)
    tls = True
    if url.startswith('https:'):
        fingerprint = state.get('tlsFingerprint', '')
        if not isinstance(fingerprint, str) or len(fingerprint) != 64:
            raise ValueError('local_tls_fingerprint_required')
        tls = Fingerprint(bytes.fromhex(fingerprint))
    async with ClientSession(timeout=ClientTimeout(total=8)) as session:
        if args.action == 'status':
            async with session.get(url + '/v1/health', ssl=tls) as response:
                result = await response.json()
        else:
            token_file = directory / 'management-token'
            if token_file.is_symlink() or token_file.stat().st_size > 65536:
                raise ValueError('invalid_management_token_file')
            async with session.post(url + '/v1/pair',
                                    headers={'X-Management-Token': token_file.read_text(encoding='utf-8').strip()},
                                    ssl=tls,
                                    json={'action': 'ticket', 'followAccount': args.follow_account}) as response:
                result = await response.json()
                if response.status == 200:
                    origin = public_url(args.public_url or state.get('publicUrl')) or url
                    result['url'] = origin + '/?' + urlencode({'pair': result['ticket']})
        if response.status != 200:
            print(json.dumps({'ok': False, 'code': result.get('code', 'management_failed')}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].startswith('-') and argv[0] not in ('-h', '--help'):
        argv.insert(0, 'serve')
    parser = argparse.ArgumentParser(description='ChatGPT Remote native backend: attach existing runtime, port 8766')
    commands = parser.add_subparsers(dest='action', required=True)
    start = commands.add_parser('serve')
    source = start.add_mutually_exclusive_group(required=True)
    source.add_argument('--endpoint')
    source.add_argument('--proxy-binary')
    start.add_argument('--proxy-socket')
    start.add_argument('--native-token-file')
    start.add_argument('--desktop-host-status')
    start.add_argument('--data-dir', required=True)
    start.add_argument('--host-id', default='local')
    start.add_argument('--bind', default='127.0.0.1')
    start.add_argument('--port', type=int, default=8766)
    start.add_argument('--public-url')
    start.add_argument('--tls-cert')
    start.add_argument('--tls-key')
    start.add_argument('--allow-private-http', action='store_true')
    pair = commands.add_parser('pair')
    pair.add_argument('--data-dir', required=True)
    pair.add_argument('--public-url')
    pair.add_argument('--follow-account', action='store_true')
    status = commands.add_parser('status')
    status.add_argument('--data-dir', required=True)
    args = parser.parse_args(argv)
    if args.action == 'serve':
        if args.endpoint and args.proxy_socket:
            parser.error('--proxy-socket cannot accompany --endpoint')
        if args.desktop_host_status and not args.endpoint:
            parser.error('--desktop-host-status requires --endpoint')
    try:
        return asyncio.run(serve(args) if args.action == 'serve' else manage(args)) or 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        # No server payloads, native credentials, or raw endpoint errors in routine logs.
        print(json.dumps({'ok': False, 'code': 'native_service_failed', 'type': type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
