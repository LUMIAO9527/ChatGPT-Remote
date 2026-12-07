"""Deterministic, credential-free App Server fixture over real stdin/stdout.

This process intentionally supports faults that a mock transport cannot prove:
lost acknowledgements, write backpressure, bidirectional ID collisions, and
out-of-order replies. It never invokes Codex, reads auth, or makes a network call.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path


SYNTHETIC_SECRET = 'fixture-secret-sentinel-never-a-real-credential'


def emit(message: dict, *, fragmented: bool = False) -> None:
    data = (json.dumps(message, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    if fragmented:
        # Split a multibyte code point when possible; JSONL must be decoded only
        # after a full line arrives, rather than treating each pipe read as JSON.
        marker = data.find('配'.encode())
        split = marker + 1 if marker >= 0 else max(1, len(data) // 2)
        sys.stdout.buffer.write(data[:split])
        sys.stdout.buffer.flush()
        sys.stdout.buffer.write(data[split:])
    else:
        sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


async def serve(audit_path: Path) -> None:
    received: list[dict] = []
    counts: Counter = Counter()
    delayed: set[asyncio.Task] = set()
    collisions: dict[str, str | int] = {}
    initialized = False
    initialize_params = None

    def audit(message: dict) -> None:
        entry = {'id': message.get('id'), 'method': message.get('method')}
        if isinstance(message.get('params'), dict):
            entry['tag'] = message['params'].get('tag')
        received.append(entry)
        if message.get('method'):
            counts[message['method']] += 1
        with audit_path.open('a', encoding='utf-8') as file:
            file.write(json.dumps(entry) + '\n')

    async def reply_later(request_id, params: dict) -> None:
        await asyncio.sleep(params.get('delay', 0))
        emit({'id': request_id, 'result': {'tag': params.get('tag'), 'requestId': request_id}})

    try:
        while raw := await asyncio.to_thread(sys.stdin.buffer.readline):
            message = json.loads(raw)
            audit(message)
            method = message.get('method')
            request_id = message.get('id')
            params = message.get('params', {})
            if method is None and request_id is not None:
                original = collisions.pop(str(request_id), None)
                if original is not None:
                    emit({'id': original, 'result': {'approval': message.get('result'),
                                                     'requestId': original}})
                continue
            if method == 'initialize':
                initialize_params = params
                emit({'id': request_id, 'result': {'userAgent': 'fake-app-server/1',
                                                  'platformFamily': 'unix',
                                                  'platformOs': 'linux'}})
            elif method == 'initialized':
                initialized = True
                emit({'method': 'fixture/ready', 'params': {'pid': os.getpid()}})
            elif method == 'fixture/state':
                emit({'id': request_id, 'result': {'pid': os.getpid(), 'initialized': initialized,
                                                  'initializeParams': initialize_params,
                                                  'received': received, 'counts': dict(counts)}})
            elif method == 'fixture/echo':
                emit({'id': request_id, 'result': {'tag': params.get('tag'),
                                                  'requestId': request_id}},
                     fragmented=params.get('fragmented', False))
            elif method == 'fixture/delayed':
                task = asyncio.create_task(reply_later(request_id, params))
                delayed.add(task)
                task.add_done_callback(delayed.discard)
            elif method == 'fixture/collision':
                collisions[str(request_id)] = request_id
                emit({'id': request_id, 'method': 'item/commandExecution/requestApproval',
                      'params': {'threadId': 'fixture-thread', 'turnId': 'fixture-turn',
                                 'itemId': 'fixture-item', 'command': 'fixture-only'}})
            elif method == 'fixture/noAck':
                emit({'method': 'fixture/received', 'params': {'id': request_id,
                                                              'tag': params.get('tag')}})
            elif method in ('fixture/ackLost', 'fixture/drop'):
                # The accepted request is durable in the synthetic audit log,
                # but no ACK is sent before this transport disappears.
                break
            elif method == 'fixture/replay':
                emit({'id': params['staleId'], 'result': {'tag': 'stale-response'}})
                emit({'id': request_id, 'result': {'tag': 'current-response',
                                                  'requestId': request_id}})
            elif method == 'fixture/notify':
                emit({'method': 'fixture/note', 'params': {'tag': params.get('tag')}})
                if request_id is not None:
                    emit({'id': request_id, 'result': {}})
            elif method == 'fixture/pauseReads':
                emit({'method': 'fixture/paused', 'params': {}})
                # Deliberately stop draining stdin, including the event loop,
                # to force real OS pipe backpressure in the parent process.
                time.sleep(params.get('seconds', 0.6))
            elif method == 'fixture/stderrThenInvalid':
                sys.stderr.write('Bearer ' + SYNTHETIC_SECRET + '\n')
                sys.stderr.flush()
                await asyncio.sleep(0.03)
                sys.stdout.write('invalid-json-with-' + SYNTHETIC_SECRET + '\n')
                sys.stdout.flush()
            elif method == 'fixture/rpcError':
                emit({'id': request_id, 'error': {
                    'code': -32000, 'message': 'Rejected Bearer ' + SYNTHETIC_SECRET,
                    'data': {'accessToken': SYNTHETIC_SECRET, 'detail': 'safe-detail'}}})
            else:
                emit({'id': request_id, 'error': {'code': -32601, 'message': 'Unknown fixture method'}})
    finally:
        for task in delayed:
            task.cancel()
        if delayed:
            await asyncio.gather(*delayed, return_exceptions=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--audit', type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(serve(args.audit))
