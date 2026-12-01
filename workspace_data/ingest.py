"""Read complete source windows and preserve each observed message version."""
from contextlib import ExitStack, closing, nullcontext
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import SpooledTemporaryFile

from batch_export import Cancelled
from file_attachments import FileAttachments
from export_paths import display_path, filesystem_path
from incremental_export import _server_id, _recall_target
import message_content

from .database import json_row


PAGE_SIZE = 500
OVERLAP = 36 * 60 * 60
FULL_SCAN_INTERVAL = 7 * 24 * 60 * 60
REUSE_WINDOW = 45
STAGED_SCAN_MEMORY = 2 * 1024 * 1024


def digest(value):
    return sha256(json_row(value).encode('utf-8')).hexdigest()


def timestamp(value):
    return int(value or 0)


def identity(wxid, row):
    sent = timestamp(row.get('create_time'))
    server = _server_id(row.get('server_id') or row.get('serverId'))
    local = str(row.get('local_id') or '')
    shard = row.get('shard_name') or row.get('table_name') or ''
    if server:
        location = ('server', server, sent)
    elif local and local != '0':
        location = ('local', shard, local, sent)
    else:
        location = ('content', shard, sent, row.get('sender_username'),
                    row.get('local_type'), row.get('message_content') or row.get('compress_content'))
    return digest([wxid, location]), server


def fingerprint(row):
    return digest([row.get('local_type'), row.get('sender_username'),
                   row.get('message_content') or row.get('compress_content'),
                   row.get('packed_info_data')])


def check_cancel(should_cancel):
    if should_cancel and should_cancel():
        raise Cancelled


def source_dir(client):
    return getattr(client, 'source_dir', '') or getattr(client, 'data_dir', '') or ''


class Scan:
    def __init__(self, client, wxid, start, end, should_cancel):
        self.client = client
        self.wxid = wxid
        self.start = start
        self.end = end
        self.complete = False
        self.should_cancel = should_cancel

    def __iter__(self):
        ranged = getattr(self.client, 'get_message_range', None)
        if callable(ranged) and getattr(self.client, 'message_range_complete', True):
            try:
                pages = ranged(self.wxid, self.start, self.end)
                with (closing(pages) if hasattr(pages, 'close') else nullcontext(pages)):
                    for page in pages:
                        check_cancel(self.should_cancel)
                        yield self.validate(page)
            except NotImplementedError:
                pass
            else:
                self.complete = True
                return
        yield from self.offset_pages()

    @staticmethod
    def validate(page):
        if not isinstance(page, (list, tuple)) or any(not isinstance(row, dict) for row in page):
            raise ValueError('数据库返回了无效的消息分页')
        return page

    def offset_pages(self):
        offset = 0
        previous = None
        last_time = None
        ordered = True
        expected = self.count()
        while True:
            check_cancel(self.should_cancel)
            page = self.validate(self.client.get_messages(self.wxid, PAGE_SIZE, offset))
            if not page:
                break
            keys = tuple(identity(self.wxid, row)[0] for row in page)
            if keys == previous:
                raise ValueError('数据库重复返回同一页消息，请重新连接')
            previous = keys
            times = [timestamp(row.get('create_time')) for row in page]
            ordered &= all(before >= after for before, after in zip(times, times[1:]))
            ordered &= last_time is None or last_time >= times[0]
            last_time = times[-1]
            offset += len(page)
            yield page
            if len(page) < PAGE_SIZE:
                break
            if ordered and last_time < self.start:
                self.complete = expected is not None and expected == self.count()
                return
        # Offset pages are authoritative only when the entire source was traversed
        # and the row count was stable. New inserts or deletions during a scan make
        # that scan ineligible for confirmation of vanished messages.
        self.complete = expected is not None and expected == offset == self.count()

    def count(self):
        method = getattr(self.client, 'get_count', None)
        if method:
            try:
                return int(method(self.wxid))
            except (OSError, ValueError, TypeError, RuntimeError):
                pass
        return None


class Ingestor:
    def __init__(self, database):
        self.database = database

    def sync(self, account, client, wxid, title, start, end, now, *,
             force=False, verify_old=False, reuse_recent=False, should_cancel=None):
        coverage_query = 'SELECT * FROM coverage WHERE account=? AND wxid=?'
        while True:
            check_cancel(should_cancel)
            with self.database.connect() as conn:
                coverage = conn.execute(coverage_query, (account, wxid)).fetchone()
            reuse = (reuse_recent and not force and coverage and coverage['lower_bound'] <= start
                     and coverage['upper_bound'] + REUSE_WINDOW >= end)
            windows = [] if reuse else self.windows(coverage, start, end, now, force, verify_old)
            # Read complete source windows outside the workspace writer. A slow
            # historical read must not block another chat's analysis checkpoint.
            with ExitStack() as staging:
                staged = []
                for low, high in windows:
                    if low < high:
                        pages = staging.enter_context(SpooledTemporaryFile(
                            max_size=STAGED_SCAN_MEMORY, mode='w+t', encoding='utf-8'))
                        complete = self.stage_scan(pages, client, wxid, low, high, should_cancel)
                        staged.append((low, high, pages, complete))
                check_cancel(should_cancel)
                with self.database.connect(write=True) as conn:
                    if conn.execute(coverage_query, (account, wxid)).fetchone() != coverage:
                        continue
                    return self.apply_sync(conn, account, client, wxid, title, start, end, now,
                                           coverage, windows, staged, should_cancel)

    def apply_sync(self, conn, account, client, wxid, title, start, end, now,
                   coverage, windows, staged, should_cancel):
        conn.execute("""
            INSERT INTO sessions VALUES (?, ?, ?)
            ON CONFLICT(account, wxid) DO UPDATE SET title=excluded.title
            """, (account, wxid, title))
        root = source_dir(client)
        if root:
            conn.execute('INSERT OR REPLACE INTO account_sources VALUES (?,?)',
                         (account, display_path(Path(filesystem_path(root)).resolve())))
        if not windows:
            return coverage['upper_bound']
        scan_start = self.latest_sequence(conn)
        for low, high, pages, complete in staged:
            self.scan(conn, account, client, wxid, low, high, now, coverage, should_cancel, pages, complete)
        self.index_versions(conn, scan_start)
        complete_from = min(start, coverage['lower_bound']) if coverage else start
        complete_to = max(end, coverage['upper_bound']) if coverage else end
        last_full = coverage['last_full'] if coverage else None
        if windows[0][0] <= complete_from and windows[0][1] >= complete_to:
            last_full = now
        conn.execute("""
            INSERT INTO coverage VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account, wxid) DO UPDATE SET lower_bound=excluded.lower_bound,
                 upper_bound=excluded.upper_bound, last_full=excluded.last_full
            """, (account, wxid, complete_from, complete_to, last_full))
        return complete_to

    @staticmethod
    def stage_scan(pages, client, wxid, start, end, should_cancel):
        source = Scan(client, wxid, start, end, should_cancel)
        nicknames = {}
        with closing(iter(source)) as source_pages:
            for page in source_pages:
                page = [row for row in page if start <= timestamp(row.get('create_time')) < end]
                if not page:
                    continue
                names = {row.get('sender_username') for row in page if row.get('sender_username')}
                needed = names.difference(nicknames)
                if needed:
                    try:
                        resolved = client.get_display_names(sorted(needed)) or {}
                    except (OSError, RuntimeError, ValueError, AttributeError):
                        resolved = {}
                    nicknames.update({name: resolved.get(name) or name for name in needed})
                page_names = {name: nicknames[name] for name in names}
                if len(nicknames) > 4096:
                    nicknames = page_names
                pages.write(json.dumps([page, page_names], separators=(',', ':')) + '\n')
        pages.seek(0)
        return source.complete

    @staticmethod
    def windows(coverage, start, end, now, force, verify_old):
        if not coverage:
            return [(start, end)]
        lower = coverage['lower_bound']
        upper = coverage['upper_bound']
        last_full = coverage['last_full']
        if verify_old and (last_full is None or now - last_full >= FULL_SCAN_INTERVAL):
            return [(min(start, lower), max(end, upper))]
        windows = []
        if start < lower:
            windows.append((start, lower))
        if end > upper or force:
            # Catch arrivals with older send times, while leaving cold history to
            # the periodic read above.
            windows.append((max(min(start, lower), upper - OVERLAP), max(end, upper)))
        return windows

    def scan(self, conn, account, client, wxid, start, end, now, coverage, should_cancel, pages, complete):
        conn.execute('CREATE TEMP TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY) WITHOUT ROWID')
        conn.execute('CREATE TEMP TABLE IF NOT EXISTS new_recalls(id TEXT PRIMARY KEY, target TEXT, '
                     'baseline INTEGER NOT NULL) WITHOUT ROWID')
        conn.execute('DELETE FROM temp.seen')
        conn.execute('DELETE FROM temp.new_recalls')
        locator = FileAttachments(source_dir(client), False)
        duplicate = False
        for payload in pages:
            check_cancel(should_cancel)
            page, nicknames = json.loads(payload)
            scanned = []
            for raw in page:
                key, server = identity(wxid, raw)
                value = fingerprint(raw)
                if not server and raw.get('shard_name') and raw.get('table_name'):
                    key = self.match_legacy(conn, account, wxid, raw, key, value)
                if not conn.execute('INSERT OR IGNORE INTO seen VALUES (?)', (key,)).rowcount:
                    duplicate = True
                    continue
                scanned.append((raw, key, server, value))
            if not scanned:
                continue
            placeholders = ','.join('?' for _ in scanned)
            existing = {row['id']: row for row in conn.execute(
                f'SELECT * FROM messages WHERE account=? AND id IN ({placeholders})',
                (account, *(key for _, key, _, _ in scanned)))}
            changed = []
            for raw, key, server, value in scanned:
                old = existing.get(key)
                if old and value == old['fingerprint'] and old['status'] != 'missing':
                    if old['misses']:
                        conn.execute('UPDATE messages SET misses=0 WHERE account=? AND id=?', (account, key))
                    # A previously unavailable attachment may since have been downloaded.
                    if message_content.base_type(raw.get('local_type')) != 49:
                        continue
                    stored = conn.execute('SELECT body FROM versions WHERE seq=?', (old['seq'],)).fetchone()
                    if not json.loads(stored['body']).get('attachment'):
                        continue
                    old = dict(old, body=stored['body'])
                changed.append((raw, key, server, value, old))
            self.save_page(conn, account, wxid, now, coverage, locator, nicknames, changed)
        check_cancel(should_cancel)
        self.save_recalls(conn, account, wxid, now)
        conn.execute("""
            UPDATE versions SET action='recall_notice' WHERE seq IN (
                SELECT m.seq FROM temp.new_recalls notice
                JOIN messages m ON m.account=? AND m.wxid=? AND m.id=notice.id
                WHERE notice.baseline=0 AND
                  1!=(SELECT count(*) FROM messages target
                      WHERE target.account=m.account AND target.wxid=m.wxid
                        AND target.server_id=notice.target)
            )
            """, (account, wxid))
        if complete and not duplicate and coverage:
            self.save_missing(conn, account, wxid, start, end, now, coverage)

    def match_legacy(self, conn, account, wxid, raw, current, value):
        candidate, _ = identity(wxid, dict(raw, shard_name=''))
        if candidate == current:
            return current
        alias = conn.execute(
            'SELECT * FROM legacy_aliases WHERE account=? AND legacy_id=?', (account, candidate)).fetchone()
        if not alias:
            return current
        if alias['modern_id'] is None and alias['fingerprint'] == value:
            conn.execute('UPDATE legacy_aliases SET modern_id=? WHERE account=? AND legacy_id=?',
                         (current, account, candidate))
            return alias['id']
        if alias['modern_id'] == current:
            return alias['id']
        return current

    def save_page(self, conn, account, wxid, now, coverage, locator, nicknames, changed):
        for raw, key, server, fingerprint_value, old in changed:
            row = message_content.prepare([raw], nicknames, account)[0]
            sent = timestamp(raw.get('create_time'))
            baseline = not coverage or sent < coverage['lower_bound']
            if row['kind'] == 'file':
                locator.update(row, None, None, '')
            body = {
                'sender': row['sender_display'], 'sender_id': row['sender_raw'], 'role': (
                    'system' if row['kind'] == 'system' else 'self' if row['is_mine'] else 'other'),
                'kind': row['kind'], 'time': row['time_str'], 'extra': row['extra'],
            }
            if row.get('attachment'):
                attachment = row['attachment']
                if old and 'body' in old:
                    previous = json.loads(old['body']).get('attachment') or {}
                    for field in ('source_path', 'source_relative'):
                        if previous.get(field):
                            attachment.setdefault(field, previous[field])
                if attachment.get('source_path') and locator.account:
                    source_path = Path(filesystem_path(attachment['source_path']))
                    if source_path.is_relative_to(locator.account):
                        attachment['source_relative'] = source_path.relative_to(locator.account).as_posix()
                body['attachment'] = attachment
            if row['kind'] in {'image', 'sticker', 'video', 'voice'}:
                body['media'] = {field: raw[field] for field in ('message_content', 'packed_info_data',
                                                                 'local_id', 'local_type', 'table_name')
                                 if field in raw}
            body_json = json_row(body)
            if old and old['status'] != 'missing' and fingerprint_value == old['fingerprint']:
                if body_json == old['body'] or row['kind'] != 'file':
                    continue
                action = 'attachment_updated'
            elif old and old['status'] == 'missing':
                action = 'restored'
            else:
                action = 'edited' if old else 'added'
            target = _recall_target(row)
            if target:
                conn.execute('INSERT OR IGNORE INTO recall_links VALUES (?, ?, ?, ?)',
                             (account, wxid, target, key))
                conn.execute('INSERT OR REPLACE INTO new_recalls VALUES (?, ?, ?)',
                             (key, target, int(baseline)))
            elif target is not None and not baseline:
                action = 'recall_notice'
            status = 'recalled' if old and old['status'] == 'recalled' else 'present'
            self.save_version(conn, account, wxid, key, sent, now, server, fingerprint_value, old,
                              status, action, row['text'], body_json)

    def save_recalls(self, conn, account, wxid, now):
        # Newly read notices can refer backwards outside the current window.
        # Newly recovered target messages can also have a notice we already know.
        targets = conn.execute("""
            WITH candidates AS (
                SELECT m.id FROM temp.seen seen
                JOIN messages m ON m.account=? AND m.id=seen.id
                JOIN recall_links r ON r.account=m.account AND r.wxid=m.wxid AND r.target=m.server_id
                WHERE m.wxid=?
                UNION
                SELECT m.id FROM (SELECT DISTINCT target FROM temp.new_recalls) n
                JOIN messages m ON m.account=? AND m.wxid=? AND m.server_id=n.target
            )
            SELECT m.*, v.text, v.body,
                   COALESCE((SELECT min(baseline) FROM temp.new_recalls n WHERE n.target=m.server_id),
                            1) AS historical
            FROM candidates c JOIN messages m ON m.account=? AND m.id=c.id
            JOIN versions v ON m.seq=v.seq
            WHERE m.status!='recalled' AND
              1=(SELECT count(*) FROM messages matching
                 WHERE matching.account=m.account AND matching.wxid=m.wxid AND matching.server_id=m.server_id)
            """, (account, wxid, account, wxid, account))
        for old in targets:
            action = 'baseline' if old['historical'] else 'recalled'
            self.save_version(conn, account, wxid, old['id'], old['sent_at'], now, old['server_id'],
                              old['fingerprint'], old, 'recalled', action, old['text'], old['body'])

    def save_missing(self, conn, account, wxid, start, end, now, coverage):
        # A not-found observation is provisional until another complete source read.
        lower = max(start, coverage['lower_bound'])
        upper = min(end, coverage['upper_bound'])
        targets = conn.execute("""
            SELECT m.*, v.text, v.body FROM messages m JOIN versions v ON m.seq=v.seq
            WHERE m.account=? AND m.wxid=? AND m.sent_at>=? AND m.sent_at<?
              AND m.status='present' AND NOT EXISTS (SELECT 1 FROM temp.seen WHERE id=m.id)
            """, (account, wxid, lower, upper))
        for old in targets:
            if not old['misses']:
                conn.execute('UPDATE messages SET misses=1 WHERE account=? AND id=?', (account, old['id']))
            else:
                self.save_version(conn, account, wxid, old['id'], old['sent_at'], now, old['server_id'],
                                  old['fingerprint'], old, 'missing', 'missing', old['text'], old['body'])

    @staticmethod
    def latest_sequence(conn):
        return conn.execute('SELECT COALESCE(max(seq),0) FROM versions').fetchone()[0]

    def index_versions(self, conn, after):
        if self.database.full_text:
            conn.execute("INSERT INTO search_index(rowid,text) "
                         "SELECT seq,text FROM versions WHERE seq>? AND text!=''", (after,))

    def save_version(self, conn, account, wxid, key, sent, now, server, fingerprint_value,
                     old, status, action, text, body):
        version = old['version'] + 1 if old else 1
        seq = conn.execute("""
            INSERT INTO versions(account, wxid, id, version, sent_at, observed_at, status, action, text, body)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (account, wxid, key, version, sent, now, status, action, text, body)).lastrowid
        day = datetime.fromtimestamp(sent).strftime('%Y-%m-%d') if sent > 0 else '未注明日期'
        conn.execute("""
            INSERT INTO messages(account, wxid, id, sent_at, day, server_id, fingerprint, version, seq, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account, id) DO UPDATE SET
                fingerprint=excluded.fingerprint, version=excluded.version, seq=excluded.seq,
                status=excluded.status, misses=0
            """, (account, wxid, key, sent, day, server, fingerprint_value, version, seq, status))
