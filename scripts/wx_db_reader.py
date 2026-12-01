"""Read local WeChat 4.x databases using SQLCipher's read-only SQLite API."""
from contextlib import ExitStack, closing
from hashlib import md5, pbkdf2_hmac
from heapq import merge
from itertools import islice
from pathlib import Path
import re
from threading import local

import sqlcipher3
import zstandard


_SHARD = re.compile(r'(?:message|biz_message)_\d+\.db')
_SQLITE_HEADER = b'SQLite format 3\x00'
_ZSTD_HEADER = bytes.fromhex('28b52ffd')


class WeChatDatabase:
    def __init__(self, session_db, key):
        self.session_db = Path(session_db)
        self.storage = (self.session_db.parent.parent if self.session_db.parent.name == 'session'
                        else self.session_db.parent)
        self._key = bytes.fromhex(key)
        self._page_keys = {}
        self._thread = local()
        with closing(self._open(self.session_db)) as db:
            db.execute('SELECT username FROM SessionTable LIMIT 1').fetchone()

    def _open(self, path):
        with path.open('rb') as f:
            salt = f.read(16)
        db = sqlcipher3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
        try:
            db.row_factory = sqlcipher3.Row
            if salt != _SQLITE_HEADER:
                # 微信传入 32 字节口令。直接传入派生的页密钥以保留原始字节语义。
                if salt not in self._page_keys:
                    self._page_keys[salt] = pbkdf2_hmac('sha512', self._key, salt, 256000, 32)
                key_hex = self._page_keys[salt].hex()
                db.execute(f"""PRAGMA key = "x'{key_hex}'" """)
                db.execute('PRAGMA cipher_compatibility = 4')
            db.execute('PRAGMA query_only = ON')
            db.execute('PRAGMA cache_size = -1024')
            return db
        except Exception:
            db.close()
            raise

    def get_sessions(self):
        with closing(self._open(self.session_db)) as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM SessionTable ORDER BY sort_timestamp DESC')]

    def get_display_names(self, wxids):
        return {wxid: row['title'] for wxid, row in self.get_contacts(wxids).items()}

    def get_contacts(self, wxids):
        contact = self.storage / 'contact' / 'contact.db'
        result = {}
        if not wxids or not contact.is_file():
            return result
        with closing(self._open(contact)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            has_biz = 'biz_info' in tables
            for start in range(0, len(wxids), 500):
                values = wxids[start:start + 500]
                service = 'EXISTS(SELECT 1 FROM biz_info AS b WHERE b.username=c.username)' if has_biz else '0'
                query = (f'SELECT c.username, c.remark, c.nick_name, c.alias, {service} FROM contact AS c '
                         'WHERE c.username IN (' + ','.join('?' for _ in values) + ')')
                for username, remark, nickname, alias, service_flag in db.execute(query, values):
                    result[username] = {'title': remark or nickname or alias or username,
                                        'service': bool(service_flag)}
        return result

    def get_avatar(self, wxid):
        path = self.storage / 'head_image' / 'head_image.db'
        if not path.is_file():
            return b''
        with closing(self._open(path)) as db:
            row = db.execute('SELECT image_buffer FROM head_image WHERE username=? AND length(image_buffer)<=?',
                             (wxid, 1024 * 1024)).fetchone()
            return bytes(row[0]) if row else b''

    def _tables(self, wxid, stack):
        table = 'Msg_' + md5(wxid.encode('utf-8'), usedforsecurity=False).hexdigest()
        for path in sorted((self.storage / 'message').glob('*.db')):
            if not _SHARD.fullmatch(path.name):
                continue
            db = stack.enter_context(closing(self._open(path)))
            if db.execute('SELECT 1 FROM sqlite_master WHERE type = ? AND name = ?',
                          ('table', table)).fetchone():
                yield db, table, path.name

    def get_count(self, wxid):
        with ExitStack() as stack:
            return sum(db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                       for db, table, _ in self._tables(wxid, stack))

    def count_message_range(self, wxid, start, end):
        with ExitStack() as stack:
            return sum(db.execute(
                f'SELECT COUNT(*) FROM "{table}" WHERE create_time >= ? AND create_time < ?',
                (start, end)).fetchone()[0] for db, table, _ in self._tables(wxid, stack))

    def get_messages(self, wxid, limit, offset):
        with closing(self._messages(wxid, 0, 1 << 40)) as rows:
            return [self._message(row) for row in islice(
                rows, offset, offset + limit if limit else None)]

    def get_message_range(self, wxid, start, end, page_size=500):
        with closing(self._messages(wxid, start, end)) as rows:
            while page := list(islice(rows, page_size)):
                yield [self._message(row) for row in page]

    def get_recent_messages(self, wxid, limit, before=None):
        position = tuple(before) if isinstance(before, (tuple, list)) else None
        end = position[0] + 1 if position else int(before) if before is not None else 1 << 40
        with closing(self._messages(wxid, 0, end)) as rows:
            available = (row for row in rows if not position or self._order(row) < position)
            return [self._message(row) for row in islice(available, limit)]

    @staticmethod
    def _order(row):
        return (row['create_time'] or 0, row['sort_seq'] or 0, row['local_id'], row['shard_name'])

    def _messages(self, wxid, start, end):
        with ExitStack() as stack:
            streams = []
            for db, table, shard in self._tables(wxid, stack):
                streams.append(db.execute(f'''
                    SELECT m.local_id, m.server_id, m.local_type, m.create_time,
                           m.sort_seq, CAST(m.message_content AS BLOB) AS message_content,
                           CAST(m.compress_content AS BLOB) AS compress_content,
                           m.packed_info_data, n.user_name AS sender_username,
                           '{table}' AS table_name, ? AS shard_name
                    FROM "{table}" AS m LEFT JOIN Name2Id AS n ON n.rowid = m.real_sender_id
                    WHERE m.create_time >= ? AND m.create_time < ?
                    ORDER BY m.create_time DESC, m.sort_seq DESC, m.local_id DESC
                ''', (shard, start, end)))
            yield from merge(*streams, reverse=True, key=self._order)

    def _message(self, row):
        result = dict(row)
        compressed = result.pop('compress_content')
        body = compressed or result.get('message_content') or ''
        if isinstance(body, bytes):
            if body.startswith(_ZSTD_HEADER):
                try:
                    if not hasattr(self._thread, 'decompressor'):
                        self._thread.decompressor = zstandard.ZstdDecompressor()
                    body = self._thread.decompressor.decompress(body, max_output_size=16 << 20)
                except zstandard.ZstdError:
                    body = result.get('message_content') or ''
            if isinstance(body, bytes):
                body = body.decode('utf-8', errors='replace')
        result['message_content'] = body
        packed = result.get('packed_info_data')
        if isinstance(packed, bytes):
            result['packed_info_data'] = packed.hex()
        if result['server_id'] is not None:
            result['server_id'] = str(result['server_id'])
        result['sender_username'] = result['sender_username'] or ''
        return result
