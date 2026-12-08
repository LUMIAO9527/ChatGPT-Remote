"""Bridge-owned persistence; never opens or writes the desktop application's DB."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path

from .uploads import Uploads


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


class Store:
    def __init__(self, path: str | Path, event_limit: int = 5000):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            if os.name != 'nt':
                os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.event_limit = max(1, event_limit)
        self.db.executescript('''
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                owner TEXT NOT NULL, follow_account INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS tickets (
                ticket TEXT PRIMARY KEY,owner TEXT NOT NULL,follow_account INTEGER NOT NULL,
                expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS commands (
                device TEXT NOT NULL,scope TEXT NOT NULL,id TEXT NOT NULL,hash TEXT NOT NULL,
                thread TEXT,operation TEXT NOT NULL,state TEXT NOT NULL,result TEXT,
                PRIMARY KEY(device,scope,id));
            CREATE TABLE IF NOT EXISTS approvals (
                scope TEXT NOT NULL,id TEXT NOT NULL,state TEXT NOT NULL,
                PRIMARY KEY(scope,id));
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT NOT NULL,thread TEXT,
                kind TEXT NOT NULL,payload TEXT NOT NULL);
        ''')
        self.uploads = Uploads(path.resolve().parent / 'uploads', self.db)
        with self.db:
            self.db.execute("UPDATE commands SET state='unknown' WHERE state IN ('accepted','dispatching')")
            self.db.execute("UPDATE approvals SET state='unknown' WHERE state='dispatching'")

    def meta(self, key: str, value: str | None = None):
        if value is not None:
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, value))
            return value
        row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return row['value'] if row else None

    def set_identity(self, owner: str, scope: str):
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO meta VALUES (?,?)',
                                [('owner', owner), ('scope', scope)])

    def issue_ticket(self, owner: str, follow_account: bool, lifetime: int = 120):
        ticket = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute('DELETE FROM tickets')
            self.db.execute('INSERT INTO tickets VALUES (?,?,?,?)',
                            (digest(ticket), owner, int(follow_account), time.time() + lifetime))
        return ticket

    def clear_tickets(self):
        with self.db:
            self.db.execute('DELETE FROM tickets')

    def ticket_pending(self, owner: str | None, host_owner: str | None = None):
        return self.db.execute('SELECT 1 FROM tickets WHERE owner IN (?,?) AND expires>?',
                               (owner, host_owner, time.time())).fetchone() is not None

    def pair(self, ticket: str, name: str, owner: str | None, host_owner: str | None = None):
        with self.db:
            row = self.db.execute('SELECT * FROM tickets WHERE ticket=?', (digest(ticket),)).fetchone()
            if not row or row['expires'] <= time.time():
                raise ValueError('invalid_ticket')
            if row['owner'] != owner and not (row['follow_account'] and row['owner'] == host_owner):
                raise ValueError('invalid_ticket')
            self.db.execute('DELETE FROM tickets WHERE ticket=?', (digest(ticket),))
            token, device = secrets.token_urlsafe(40), secrets.token_hex(16)
            self.db.execute('INSERT INTO devices VALUES (?,?,?,?,?)',
                            (device, digest(token), name, row['owner'], row['follow_account']))
        return {'deviceId': device, 'token': token, 'followAccount': bool(row['follow_account'])}

    def device(self, token: str):
        row = self.db.execute('SELECT * FROM devices WHERE token=?', (digest(token),)).fetchone()
        return dict(row) if row else None

    def devices(self, owner: str | None):
        rows = self.db.execute('SELECT id,name,owner,follow_account FROM devices ORDER BY rowid')
        return [{'id': row['id'], 'name': row['name'], 'followAccount': bool(row['follow_account']),
                 'available': bool(row['follow_account'] or (owner and row['owner'] == owner))} for row in rows]

    def has_device(self, ident: str):
        return self.db.execute('SELECT 1 FROM devices WHERE id=?', (ident,)).fetchone() is not None

    def rename_device(self, ident: str, name: str):
        with self.db:
            return self.db.execute('UPDATE devices SET name=? WHERE id=?', (name, ident)).rowcount == 1

    def revoke_device(self, ident: str):
        with self.db:
            return self.db.execute('DELETE FROM devices WHERE id=?', (ident,)).rowcount == 1

    def command(self, device: str, scope: str, ident: str):
        row = self.db.execute('SELECT * FROM commands WHERE device=? AND scope=? AND id=?',
                              (device, scope, ident)).fetchone()
        if not row:
            return None
        return {'commandId': ident, 'accountScope': scope, 'threadId': row['thread'],
                'operation': row['operation'], 'state': row['state'],
                'result': json.loads(row['result']) if row['result'] else None,
                '_hash': row['hash']}

    def reserve(self, device: str, scope: str, ident: str, fingerprint: str,
                thread: str | None, operation: str):
        with self.db:
            previous = self.command(device, scope, ident)
            if previous:
                if previous['_hash'] != fingerprint:
                    raise ValueError('command_conflict')
                return previous, False
            if thread and operation in ('turn.start', 'turn.steer'):
                busy = self.db.execute("SELECT 1 FROM commands WHERE scope=? AND thread=? "
                                       "AND operation IN ('turn.start','turn.steer') "
                                       "AND state IN ('dispatching','unknown') LIMIT 1", (scope, thread)).fetchone()
                if busy:
                    raise ValueError('thread_dispatch_pending')
            self.db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?,?,NULL)',
                            (device, scope, ident, fingerprint, thread, operation, 'dispatching'))
        return self.command(device, scope, ident), True

    def finish(self, device: str, scope: str, ident: str, state: str, result=None):
        with self.db:
            previous = self.command(device, scope, ident)
            if state in ('unknown', 'rejected') and previous and previous['state'] == 'acknowledged' and \
                    isinstance(previous['result'], dict) and previous['result'].get('evidence', {}).get('type') == 'userMessage':
                return previous
            self.db.execute('UPDATE commands SET state=?,result=? WHERE device=? AND scope=? AND id=?',
                            (state, canonical(result), device, scope, ident))
        return self.command(device, scope, ident)

    def unconfirmed_sends(self, scope: str, thread: str):
        return [dict(row) for row in self.db.execute(
            "SELECT device,id FROM commands WHERE scope=? AND thread=? AND operation IN ('turn.start','turn.steer') "
            "AND state IN ('dispatching','unknown')", (scope, thread))]

    def approval_state(self, scope: str, ident: str):
        row = self.db.execute('SELECT state FROM approvals WHERE scope=? AND id=?', (scope, ident)).fetchone()
        return row['state'] if row else 'waiting'

    def claim_approval(self, scope: str, ident: str) -> bool:
        with self.db:
            cursor = self.db.execute("INSERT OR IGNORE INTO approvals VALUES (?,?,'dispatching')", (scope, ident))
        return bool(cursor.rowcount)

    def finish_approval(self, scope: str, ident: str, state: str):
        with self.db:
            self.db.execute('UPDATE approvals SET state=? WHERE scope=? AND id=?', (state, scope, ident))

    def retire_approval(self, scope: str, ident: str):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO approvals VALUES (?,?,'resolved')", (scope, ident))

    def append(self, scope: str, thread: str | None, kind: str, payload):
        with self.db:
            seq = self.db.execute('INSERT INTO events(scope,thread,kind,payload) VALUES (?,?,?,?)',
                                  (scope, thread, kind, canonical(payload))).lastrowid
            old = self.db.execute('SELECT max(seq) AS n FROM events WHERE seq<=?',
                                  (seq-self.event_limit,)).fetchone()['n']
            if old:
                self.db.execute('DELETE FROM events WHERE seq<=?', (old,))
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('event_floor',?)", (str(old),))
        return {'seq': seq, 'cursor': f'{scope}:{seq}', 'accountScope': scope,
                'threadId': thread, 'type': kind, 'data': payload}

    def replay(self, scope: str, threads: set[str], after: int):
        if after < int(self.meta('event_floor') or 0):
            raise ValueError('resync_required')
        last = self.db.execute('SELECT max(seq) AS n FROM events').fetchone()['n'] or 0
        if after > last:
            raise ValueError('invalid_cursor')
        rows = self.db.execute('SELECT * FROM events WHERE scope=? AND seq>? ORDER BY seq', (scope, after))
        return [{'seq': r['seq'], 'cursor': f"{scope}:{r['seq']}", 'accountScope': scope,
                 'threadId': r['thread'], 'type': r['kind'], 'data': json.loads(r['payload'])}
                for r in rows if r['thread'] is None or r['thread'] in threads]

    def close(self):
        self.db.close()
