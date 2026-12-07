"""Device-scoped browser attachments stored beside the native bridge database."""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import secrets
import time

MAX_FILE = 20 * 1024 * 1024
MAX_FILES = 8
MAX_STORAGE = 512 * 1024 * 1024


class UploadError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def image_type(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if data.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return '.gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    return ''


class Uploads:
    def __init__(self, directory, db):
        self.directory, self.db = Path(directory), db
        self.slots = asyncio.Semaphore(MAX_FILES)
        self.db.execute('''CREATE TABLE IF NOT EXISTS uploads (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, device TEXT NOT NULL, name TEXT NOT NULL,
            filename TEXT NOT NULL, image INTEGER NOT NULL, size INTEGER NOT NULL,
            created REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0)''')

    def path(self, ident, filename):
        return self.directory / (ident + '-' + filename)

    def prune(self):
        with self.db:
            rows = self.db.execute('SELECT id,filename FROM uploads WHERE used=0 AND created<?',
                                   (time.time() - 86400,)).fetchall()
            for row in rows:
                self.path(row['id'], row['filename']).unlink(missing_ok=True)
                self.db.execute('DELETE FROM uploads WHERE id=?', (row['id'],))

    async def save(self, device, scope, name, size, chunks, verify):
        async with self.slots, asyncio.timeout(120):
            verify()
            return await self._write(device, scope, name, size, chunks, verify)

    async def _write(self, device, scope, name, size, chunks, verify):
        if not isinstance(name, str) or not name.strip() or len(name) > 200 or any(ord(c) < 32 for c in name):
            raise UploadError('invalid_attachment_name')
        if size is not None and not 0 < size <= MAX_FILE:
            raise UploadError('attachment_too_large', 413)
        self.directory.mkdir(exist_ok=True, mode=0o700)
        self.prune()
        ident = secrets.token_hex(16)
        temp = self.path(ident, 'upload.tmp')
        committed = False
        final = None
        prefix = b''
        length = 0
        try:
            with temp.open('xb') as output:
                async for chunk in chunks:
                    length += len(chunk)
                    if length > MAX_FILE:
                        raise UploadError('attachment_too_large', 413)
                    prefix = (prefix + chunk[:16])[:16]
                    output.write(chunk)
            if not length or (size is not None and length != size):
                raise UploadError('invalid_attachment')
            verify()
            allocated = self.db.execute('SELECT COALESCE(SUM(size),0) FROM uploads').fetchone()[0]
            if allocated + length > MAX_STORAGE:
                raise UploadError('attachment_storage_full', 413)
            extension = image_type(prefix)
            suffix = Path(name).suffix.lower()
            safe = 'attachment' + (extension or (suffix if re.fullmatch(r'\.[a-z0-9]{1,12}', suffix) else ''))
            final = self.path(ident, safe)
            temp.rename(final)
            with self.db:
                self.db.execute('INSERT INTO uploads VALUES (?,?,?,?,?,?,?,?,0)',
                                (ident, scope, device, name, safe, int(bool(extension)), length, time.time()))
            committed = True
            return {'id': ident, 'name': name, 'size': length, 'image': bool(extension)}
        finally:
            if not committed:
                temp.unlink(missing_ok=True)
                if final:
                    final.unlink(missing_ok=True)

    def resolve(self, identifiers, device, scope):
        if (not isinstance(identifiers, list) or len(identifiers) > MAX_FILES
                or any(not isinstance(i, str) or not re.fullmatch(r'[0-9a-f]{32}', i) for i in identifiers)
                or len(set(identifiers)) != len(identifiers)):
            raise UploadError('invalid_attachment')
        result = []
        for ident in identifiers:
            row = self.db.execute('SELECT name,filename,image FROM uploads WHERE id=? AND device=? AND scope=?',
                                  (ident, device, scope)).fetchone()
            if not row:
                raise UploadError('attachment_unavailable', 404)
            path = self.path(ident, row['filename'])
            if not path.is_file() or path.is_symlink():
                raise UploadError('attachment_unavailable', 404)
            if row['image']:
                result.append({'type': 'localImage', 'path': str(path)})
            else:
                result.append({'type': 'text', 'text': f'附件：{row["name"]}\n本机文件：{path}'})
        return result

    def retain(self, identifiers):
        if identifiers:
            with self.db:
                self.db.executemany('UPDATE uploads SET used=1 WHERE id=?', ((i,) for i in identifiers))
