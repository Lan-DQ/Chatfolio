"""Tracking, evidence, and file materialization over one local message index."""
from collections import defaultdict
from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import time

from batch_export import safe_name
from export_paths import display_path, filesystem_path

from .database import CURRENT, VERSIONS, Database, decode, json_row
from .ingest import Ingestor, digest, timestamp


REFRESH_INTERVAL = 12 * 60 * 60
RECENT_ANALYSIS_SECONDS = 7 * 86400


@contextmanager
def atomic_text(path):
    path = Path(filesystem_path(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(encoding='utf-8', mode='w', newline='\n', dir=path.parent,
                                prefix='.writing-', delete=False) as stream:
            temporary = Path(stream.name)
            yield stream
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def now_seconds(now=None):
    return int(time() if now is None else now)


def selected_sessions(sessions):
    result = {}
    for item in sessions:
        if isinstance(item, str):
            result[item] = item
        elif wxid := item.get('wxid'):
            result[wxid] = item.get('title') or wxid
    if not result:
        raise ValueError('请至少选择一个会话')
    return result


def validate_start(start, now):
    if start is None:
        raise ValueError('请选择时间范围')
    start = timestamp(start)
    if not 0 <= start <= now:
        raise ValueError('开始日期不能晚于现在')
    return start


class Workspace:
    def __init__(self, data_root):
        self.root = Path(data_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = Database(self.root / 'workspace.sqlite3')
        self.ingest = Ingestor(self.database)
        self.chat_lock = defaultdict(Lock)

    def begin_tracking(self, account_id, sessions, start, *, now=None):
        now = now_seconds(now)
        start = validate_start(start, now)
        selected = selected_sessions(sessions)
        with self.database.connect(write=True) as conn:
            for wxid, title in selected.items():
                name = safe_name(title)[:42].rstrip('. ')
                folder = f'{name}_{digest([account_id, wxid])[:16]}'
                conn.execute("""
                    INSERT INTO sessions VALUES (?, ?, ?)
                    ON CONFLICT(account, wxid) DO UPDATE SET title=excluded.title
                    """, (account_id, wxid, title))
                conn.execute("""
                    INSERT INTO tracking(account, wxid, folder, start, analysis_start, next_due)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account, wxid) DO UPDATE SET
                        backfill_before=CASE WHEN excluded.start < tracking.start
                            THEN COALESCE(tracking.backfill_before, tracking.start)
                            ELSE tracking.backfill_before END,
                        next_due=CASE WHEN excluded.start < tracking.start THEN excluded.next_due
                            ELSE tracking.next_due END,
                        start=min(tracking.start, excluded.start),
                        analysis_start=min(tracking.analysis_start, excluded.start)
                    """, (account_id, wxid, folder, start, start, now))
        return self.tracking(account_id)

    def tracking(self, account_id):
        with self.database.connect() as conn:
            rows = conn.execute("""
                SELECT t.*, s.title,
                    (SELECT count(*) FROM ai_batches b WHERE b.account=t.account AND b.wxid=t.wxid
                         AND b.status='pending') AS pending_batches,
                    (SELECT error FROM ai_batches b WHERE b.account=t.account AND b.wxid=t.wxid
                         AND b.status='pending' AND b.error IS NOT NULL ORDER BY b.id LIMIT 1) AS analysis_error
                FROM tracking t JOIN sessions s ON s.account=t.account AND s.wxid=t.wxid
                WHERE t.account=? ORDER BY t.paused, lower(s.title), t.wxid
                """, (account_id,))
            return [self.track_item(row) for row in rows]

    def track_item(self, row):
        result = dict(row)
        result['paused'] = bool(result['paused'])
        result['root'] = str(self.root / '追踪' / result['folder'])
        return result

    def set_paused(self, account_id, wxid, paused, from_now=False, *, now=None):
        now = now_seconds(now)
        with self.chat_lock[account_id, wxid], self.database.connect(write=True) as conn:
            old = conn.execute('SELECT * FROM tracking WHERE account=? AND wxid=?',
                               (account_id, wxid)).fetchone()
            if old is None:
                raise ValueError('所选会话还未加入追踪')
            if bool(old['paused']) == bool(paused):
                return
            if not paused and from_now:
                cursor = conn.execute(
                    'SELECT COALESCE(max(seq),0) FROM versions WHERE account=? AND wxid=?',
                    (account_id, wxid)).fetchone()[0]
                conn.execute("""
                    UPDATE tracking SET paused=0, next_due=?, analysis_start=?, cursor=?,
                        backfill_before=NULL, last_error=''
                    WHERE account=? AND wxid=?
                    """, (now, now, cursor, account_id, wxid))
            else:
                conn.execute('UPDATE tracking SET paused=?, next_due=?, last_error=? WHERE account=? AND wxid=?',
                             (int(paused), now, '', account_id, wxid))

    def refresh(self, account_id, client, wxid, *, force=True, now=None, should_cancel=None, recent_only=False):
        now = now_seconds(now)
        lock = self.chat_lock[account_id, wxid]
        if not lock.acquire(blocking=False):
            # A manual refresh that arrives during a scheduled refresh can use
            # that same read and its batch instead of restarting the scanner.
            with lock:
                return {'wxid': wxid, 'coalesced': True, 'added': 0, 'events': 0, 'batch_id': None}
        try:
            track = next((item for item in self.tracking(account_id) if item['wxid'] == wxid), None)
            if track is None:
                raise ValueError('所选会话还未加入追踪')
            if track['paused'] or (not force and track['next_due'] > now):
                return {'wxid': wxid, 'skipped': True, 'added': 0, 'events': 0, 'batch_id': None}
            cutoff = now - RECENT_ANALYSIS_SECONDS
            if recent_only and (track['cursor'] is not None or track['start'] >= cutoff):
                return {'wxid': wxid, 'skipped': True, 'added': 0, 'events': 0, 'batch_id': None}
            # Reuse a freshly imported ordinary archive for a newly tracked
            # conversation, otherwise check the live tail and occasional cold window.
            start = cutoff if recent_only else track['start']
            self.ingest.sync(account_id, client, wxid, track['title'], start, now + 1, now,
                             force=track['cursor'] is not None, verify_old=not recent_only, reuse_recent=True,
                             should_cancel=should_cancel)
            return self.materialize(account_id, wxid, now, recent_from=cutoff if recent_only else None)
        except Exception as exc:
            if not recent_only:
                with self.database.connect(write=True) as conn:
                    conn.execute('UPDATE tracking SET last_error=?, next_due=? WHERE account=? AND wxid=?',
                                 (str(exc) or type(exc).__name__, now + 60, account_id, wxid))
            raise
        finally:
            lock.release()

    def refresh_live_tail(self, account, client, track, now, *, should_cancel):
        wxid = track['wxid']
        with self.chat_lock[account, wxid]:
            start = max(track['start'], min(track['last_sync'] or now, now) - 120)
            self.ingest.sync(account, client, wxid, track['title'], start, now + 1, now,
                             force=True, should_cancel=should_cancel)
            return self.materialize(account, wxid, now, live=True)

    def materialize(self, account, wxid, now, *, recent_from=None, live=False):
        with self.database.connect(write=True) as conn:
            track = conn.execute('SELECT * FROM tracking WHERE account=? AND wxid=?',
                                 (account, wxid)).fetchone()
            cursor = track['cursor']
            backfill = track['backfill_before']
            last_seq = conn.execute(
                'SELECT COALESCE(max(seq),0) FROM versions WHERE account=? AND wxid=?',
                (account, wxid)).fetchone()[0]
            lower = track['start'] if recent_from is None else max(track['start'], recent_from)
            args = [account, wxid, lower]
            changed = ""
            if cursor is not None:
                changed = ' AND (m.seq>?'
                args.append(cursor)
                if backfill is not None:
                    changed += ' OR m.sent_at<?'
                    args.append(backfill)
                changed += ')'
            days = conn.execute(
                'SELECT DISTINCT m.day FROM messages m WHERE m.account=? AND m.wxid=? AND m.sent_at>=?'
                + changed + ' ORDER BY m.day', args)
            root = self.root / '追踪' / track['folder']
            root.mkdir(parents=True, exist_ok=True)
            for day, in days:
                rows = conn.execute(
                    CURRENT + ' WHERE m.account=? AND m.wxid=? AND m.day=? AND m.sent_at>=?'
                              ' ORDER BY m.sent_at,m.id', (account, wxid, day, track['start']))
                with atomic_text(root / f'{day}.jsonl') as file:
                    for row in rows:
                        file.write(json_row(decode(row)) + '\n')
            where = ' FROM messages m JOIN versions v ON v.seq=m.seq '                     'WHERE m.account=? AND m.wxid=? AND m.sent_at>=?' + changed
            args[2] = track['analysis_start'] if recent_from is None else max(track['analysis_start'], recent_from)
            # Each source version belongs to one analysis batch, including when
            # the user widens the historical window after the initial scan.
            where += ' AND NOT EXISTS(SELECT 1 FROM ai_refs r WHERE r.seq=m.seq)'
            count, through, added = conn.execute(
                "SELECT count(*), max(m.sent_at), COALESCE(sum(v.action='added'),0)" + where, args).fetchone()
            batch_id = None
            if count:
                if recent_from is not None or (cursor is None and lower >= now - RECENT_ANALYSIS_SECONDS):
                    origin = 'recent'
                elif cursor is None or backfill is not None:
                    origin = 'historical'
                else:
                    origin = 'incremental'
                batch_id = conn.execute("""
                    INSERT INTO ai_batches(account, wxid, created_at, through, count, preview, packed_layout, origin)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                    """, (account, wxid, now, through, count, int(recent_from is not None), origin)).lastrowid
                conn.execute('INSERT INTO ai_refs(batch, seq, sent_at) SELECT ?, m.seq, m.sent_at' + where,
                             [batch_id, *args])
            if live:
                conn.execute('UPDATE tracking SET cursor=?, last_sync=? WHERE account=? AND wxid=?',
                             (last_seq, now, account, wxid))
            elif recent_from is None:
                conn.execute("""
                    UPDATE tracking SET cursor=?, backfill_before=NULL, next_due=?, last_sync=?, last_error=''
                    WHERE account=? AND wxid=?
                    """, (last_seq, now + REFRESH_INTERVAL, now, account, wxid))
        return {'wxid': wxid, 'batch_id': batch_id, 'added': added,
                'events': count - added if cursor is not None else 0,
                'count': count, 'through': through, 'root': str(root), 'next_due': now + REFRESH_INTERVAL}

    _RECHECK_SCOPE = """
        SELECT b.wxid, r.seq, max(r.sent_at) AS sent_at
        FROM ai_batches b JOIN ai_refs r ON r.batch=b.id
        JOIN tracking t ON t.account=b.account AND t.wxid=b.wxid
        JOIN messages m ON m.account=b.account AND m.wxid=b.wxid AND m.seq=r.seq
        WHERE b.account=? AND b.status='done' AND COALESCE(b.origin,'')<>'recheck' AND r.sent_at>=?
        GROUP BY b.wxid, r.seq
    """

    def recheck_estimate(self, account, since):
        with self.database.connect() as conn:
            pending = conn.execute("""
                SELECT count(*), COALESCE(sum(b.count),0) FROM ai_batches b
                WHERE b.account=? AND b.status='pending' AND b.origin='recheck'
                """, (account,)).fetchone()
            scope, args = (self._RECHECK_SCOPE, (account, since))
            if pending[0]:
                scope, args = ("""
                    SELECT b.wxid, r.seq FROM ai_batches b JOIN ai_refs r ON r.batch=b.id
                    WHERE b.account=? AND b.status='pending' AND b.origin='recheck'
                    """, (account,))
            batches, count, tokens = conn.execute(f"""
                SELECT count(DISTINCT r.wxid), count(*),
                       COALESCE(sum(32 + (min(6000, length(v.text)) * 4 + 4) / 5),0)
                FROM ({scope}) r JOIN versions v ON v.seq=r.seq
                """, args).fetchone()
        return {'batches': batches, 'messages': count, 'baseline': tokens, 'resuming': bool(pending[0])}

    def queue_recheck(self, account, since, now):
        """Queue a fresh pass over current versions that were already analyzed."""
        with self.database.connect(write=True) as conn:
            existing = conn.execute(
                "SELECT count(*) FROM ai_batches WHERE account=? AND status='pending' AND origin='recheck'",
                (account,)).fetchone()[0]
            if existing:
                return existing
            refs = self._RECHECK_SCOPE
            groups = conn.execute(f"""
                SELECT wxid, count(*), max(sent_at) FROM ({refs}) GROUP BY wxid
                """, (account, since)).fetchall()
            for wxid, count, through in groups:
                batch = conn.execute("""
                    INSERT INTO ai_batches(account,wxid,created_at,through,count,packed_layout,origin)
                    VALUES(?,?,?,?,?,1,'recheck')
                    """, (account, wxid, now, through, count)).lastrowid
                conn.execute(f"""
                    INSERT INTO ai_refs(batch,seq,sent_at)
                    SELECT ?,seq,sent_at FROM ({refs}) WHERE wxid=?
                    """, (batch, account, since, wxid))
            return len(groups)

    def list_batches(self, account_id, limit=100, *, status='pending'):
        row_limit = -1 if limit is None else max(1, min(1000, int(limit)))
        with self.database.connect() as conn:
            rows = conn.execute("""
                SELECT b.*, s.title FROM ai_batches b
                JOIN sessions s ON s.account=b.account AND s.wxid=b.wxid
                JOIN tracking t ON t.account=b.account AND t.wxid=b.wxid
                WHERE b.account=? AND (? IS NULL OR b.status=?)
                    AND (b.status!='pending' OR t.paused=0 OR b.origin='recheck')
                ORDER BY CASE WHEN b.status='pending' THEN b.id ELSE -b.id END
                LIMIT ?
                """, (account_id, status, status, row_limit))
            return [dict(row) | {'result': json.loads(row['result']) if row['result'] else None}
                    for row in rows]

    def batch_messages(self, account_id, batch_id, offset=0, limit=100):
        return [decode(row) for row in self.batch_page(account_id, batch_id, limit, offset=offset)]

    def batch_pages(self, account_id, batch_id, page_size=150):
        """Page immutable references by key without keeping a read lock during analysis."""
        after = None
        while rows := self.batch_page(account_id, batch_id, page_size, after=after):
            after = rows[-1]['sent_at'], rows[-1]['seq']
            yield [decode(row) for row in rows]

    def batch_page(self, account, batch_id, limit, *, offset=0, after=None):
        sql = (VERSIONS + ' JOIN ai_refs r ON r.seq=v.seq JOIN ai_batches b ON b.id=r.batch'
                          ' WHERE b.account=? AND r.batch=?')
        args = [account, batch_id]
        if after is not None:
            sql += ' AND (r.sent_at,r.seq)>(?,?)'
            args.extend(after)
        sql += ' ORDER BY r.sent_at,r.seq LIMIT ? OFFSET ?'
        args.extend((capped(limit, 1000), max(0, int(offset))))
        with self.database.connect() as conn:
            return list(conn.execute(sql, args))

    def finish_batch(self, account_id, batch_id, result, *, now=None):
        now = now_seconds(now)
        with self.database.connect(write=True) as conn:
            batch = conn.execute(
                'SELECT * FROM ai_batches WHERE account=? AND id=? AND status=?',
                (account_id, batch_id, 'pending')).fetchone()
            if not batch:
                return False
            conn.execute('UPDATE ai_batches SET status=?, result=?, error=NULL, completed_at=? WHERE id=?',
                         ('done', json_row(result), now, batch_id))
            if batch['origin'] == 'recheck':
                return True
            # Do not claim later progress while an older batch still awaits analysis.
            through = conn.execute("""
                SELECT max(through) FROM ai_batches b
                WHERE b.account=? AND b.wxid=? AND b.status='done'
                  AND b.id < COALESCE((SELECT min(id) FROM ai_batches
                                      WHERE account=b.account AND wxid=b.wxid AND status='pending' AND COALESCE(origin,'')<>'recheck'),
                                     b.id+1)
                """, (account_id, batch['wxid'])).fetchone()[0]
            if through is not None:
                conn.execute("""
                    UPDATE tracking SET analyzed_through=max(COALESCE(analyzed_through,0),?), analyzed_at=?
                    WHERE account=? AND wxid=?
                    """, (through, now, account_id, batch['wxid']))
            return True

    def fail_batch(self, account_id, batch_id, error):
        with self.database.connect(write=True) as conn:
            conn.execute("""
                UPDATE ai_batches SET attempts=attempts+1,error=?
                WHERE account=? AND id=? AND status='pending'
                """, (str(error), account_id, batch_id))

    def message(self, account_id, message_id, version=None):
        query = (CURRENT + ' WHERE m.account=? AND m.id=?' if version is None else
                 VERSIONS + ' WHERE v.account=? AND v.id=? AND v.version=?')
        args = (account_id, message_id) if version is None else (account_id, message_id, int(version))
        with self.database.connect() as conn:
            result = decode(conn.execute(query, args).fetchone())
            if result and result.get('attachment'):
                self.live_attachment(conn, account_id, result)
            return result

    @staticmethod
    def live_attachment(conn, account, result):
        attachment = result['attachment']
        source = attachment.get('source_path')
        if source and Path(filesystem_path(source)).is_file():
            return
        relative = attachment.get('source_relative')
        roots = conn.execute('SELECT root FROM account_sources WHERE account=?', (account,)).fetchone()
        if relative and roots:
            root = Path(filesystem_path(roots['root'])).resolve()
            recovered = (root / relative).resolve()
            if recovered.is_relative_to(root) and recovered.is_file():
                attachment.update(source_path=display_path(recovered), status='available')
                return
        backups = conn.execute("""
            SELECT a.path FROM archive_attachments a
            JOIN versions v ON v.account=a.account AND v.id=a.message_id AND v.version=a.version
            WHERE a.account=? AND a.message_id=?
              AND (a.version=? OR (a.version<? AND ? IS NOT NULL
                  AND json_extract(v.body,'$.attachment.source_path')=?
                  AND json_extract(v.body,'$.attachment.name') IS ?
                  AND json_extract(v.body,'$.attachment.size_bytes') IS ?))
            ORDER BY a.version DESC
            """, (account, result['id'], result['version'], result['version'], source, source,
                  attachment.get('name'), attachment.get('size_bytes')))
        if backup := next((row['path'] for row in backups if Path(filesystem_path(row['path'])).is_file()), None):
            attachment.update(source_path=backup, original_source_path=source,
                              backup_path=backup, status='available')

    def context(self, account_id, message_id, limit=8):
        limit = capped(limit, 24)
        with self.database.connect() as conn:
            row = conn.execute(CURRENT + ' WHERE m.account=? AND m.id=?',
                               (account_id, message_id)).fetchone()
            if row is None:
                return []
            query = CURRENT + ' WHERE m.account=? AND m.wxid=? AND (m.sent_at,m.id) '
            params = [account_id, row['wxid'], row['sent_at'], row['id'], limit]
            before = list(conn.execute(query + '< (?,?) ORDER BY m.sent_at DESC,m.id DESC LIMIT ?', params))
            after = conn.execute(query + '> (?,?) ORDER BY m.sent_at,m.id LIMIT ?', params)
            return [decode(item) for item in (*reversed(before), row, *after)]

    def search(self, account_id, query='', wxid=None, start=None, end=None, limit=20, *, only_self=False,
               groups_only=False):
        return self.search_rows(account_id, query, wxid, start, end, limit, files=False,
                                only_self=only_self, groups_only=groups_only)

    def find_attachments(self, account_id, query='', wxid=None, start=None, end=None, limit=12):
        return self.search_rows(account_id, query, wxid, start, end, limit, files=True)

    def search_rows(self, account, query, wxid, start, end, limit, *, files, only_self=False, groups_only=False):
        terms = str(query or '').split()[:8]
        sql = [CURRENT, """
            WHERE m.account=? AND (
                EXISTS (SELECT 1 FROM tracking t WHERE t.account=m.account
                    AND t.wxid=m.wxid AND m.sent_at>=t.start)
                OR EXISTS (SELECT 1 FROM archive_ranges a WHERE a.account=m.account
                    AND a.wxid=m.wxid AND m.sent_at>=a.start AND m.sent_at<a.end)
            )
            """]
        args = [account]
        if wxid:
            sql.append('AND m.wxid=?')
            args.append(wxid)
        if groups_only:
            sql.append("AND m.wxid LIKE '%@chatroom' AND m.status='present'")
        if start is not None:
            sql.append('AND m.sent_at>=?')
            args.append(timestamp(start))
        if end is not None:
            sql.append('AND m.sent_at<?')
            args.append(timestamp(end))
        if files:
            sql.append("AND json_type(v.body, '$.attachment')='object'")
        if only_self:
            sql.append("AND json_extract(v.body, '$.role')='self'")
        for term in terms:
            if self.database.full_text and len(term) >= 3 and not files:
                sql.append('AND v.seq IN (SELECT rowid FROM search_index WHERE search_index MATCH ?)')
                args.append('"' + term.replace('"', '""') + '"')
            else:
                sql.append("AND instr(lower(" +
                           ("COALESCE(json_extract(v.body, '$.attachment.name'),'')"
                            if files else 'v.text') + '),lower(?))>0')
                args.append(term)
        sql.append('ORDER BY m.sent_at DESC,m.id DESC LIMIT ?')
        args.append(capped(limit, 100))
        with self.database.connect() as conn:
            return [decode(row) for row in conn.execute(' '.join(sql), args)]

    def export(self, account_id, client, sessions, start, format='md', root=None, tag='',
               snapshot=False, copy_attachments=False, progress=None, *, now=None, should_cancel=None):
        from .archive import export_archive

        now = now_seconds(now)
        return export_archive(self, account_id, client, selected_sessions(sessions),
                              validate_start(start, now), format, root, tag, snapshot,
                              copy_attachments, progress, now, should_cancel)


def capped(value, ceiling):
    return max(1, min(int(value), ceiling))
