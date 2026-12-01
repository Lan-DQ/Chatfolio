"""Account-bound operations offered to the Chatfolio assistant."""
from time import time
from uuid import uuid4

from exporters.message_content import prepare
from workspace_ai import ProviderReplyError, ProviderUnavailable, _cost, usage_totals
from workspace_data.database import CURRENT, decode
from workspace_data.ingest import Cancelled, Scan, identity


MAX_QUERY_DAYS = 366
MAX_READ_ROWS = 6000


def _subtract(start, end, ranges):
    """Return uncovered portions of the half-open requested interval."""
    remaining, cursor = [], start
    for low, high in sorted(ranges):
        if high <= cursor or low >= end:
            continue
        if low > cursor:
            remaining.append((cursor, low))
        cursor = max(cursor, high)
        if cursor >= end:
            break
    if cursor < end:
        remaining.append((cursor, end))
    return remaining


def _cursor(raw):
    return (int(raw.get('create_time') or 0), int(raw.get('sort_seq') or 0),
            int(raw.get('local_id') or 0), str(raw.get('shard_name') or ''))


class AssistantTools:
    def __init__(self, service, cancelled=None):
        self.service = service
        self.account = service._account
        self._cancelled = cancelled

    def stop(self):
        return (self.service._closed.is_set() or self.service._account != self.account
                or bool(self._cancelled and self._cancelled()))

    def check(self):
        if self.stop():
            raise ValueError('任务已取消或微信账号已切换。')

    def _account(self):
        self.check()
        if not self.account:
            raise ValueError('请先连接微信账号。')
        return self.account

    def groups(self):
        account = self._account()
        recent = {row['id']: row for row in self.service.sessions() if row.get('category') == 'group'}
        with self.service.workspace.database.connect() as db:
            local = db.execute('SELECT wxid,title FROM sessions WHERE account=?', (account,))
            tracked = {row['wxid'] for row in self.service.workspace.tracking(account)}
            for wxid, title in local:
                if wxid.endswith('@chatroom') and wxid not in recent:
                    recent[wxid] = {'id': wxid, 'title': title, 'tracked': wxid in tracked}
        self.check()
        return list(recent.values())

    @staticmethod
    def _bounded(start, end):
        if not (0 <= start < end and end - start <= MAX_QUERY_DAYS * 86400):
            raise ValueError('每次可查不超过 366 天。请指定更短的范围。')

    @staticmethod
    def _indexed_source(row):
        item = decode(row)
        return {key: item.get(key) for key in ('id', 'version', 'wxid', 'title', 'sent_at', 'time',
                                               'sender', 'kind', 'text')}

    def _indexed_window(self, group, start, end):
        account, session = self._account(), group['id']
        with self.service.workspace.database.connect() as db:
            ranges = [(row['start'], row['end']) for row in db.execute(
                'SELECT start,end FROM archive_ranges WHERE account=? AND wxid=? AND end>? AND start<?',
                (account, session, start, end))]
            tracking = db.execute('''SELECT MAX(t.start,c.lower_bound) AS low,c.upper_bound AS high
                FROM tracking t JOIN coverage c ON t.account=c.account AND t.wxid=c.wxid
                WHERE t.account=? AND t.wxid=?''', (account, session)).fetchone()
            if tracking and tracking['low'] < tracking['high']:
                ranges.append((tracking['low'], tracking['high']))
            missing = _subtract(start, end, ranges)
            rows = db.execute(CURRENT + ''' WHERE m.account=? AND m.wxid=? AND m.sent_at>=? AND m.sent_at<?
                AND m.status='present' AND (
                   EXISTS(SELECT 1 FROM tracking t WHERE t.account=m.account AND t.wxid=m.wxid AND m.sent_at>=t.start)
                   OR EXISTS(SELECT 1 FROM archive_ranges a WHERE a.account=m.account AND a.wxid=m.wxid
                       AND m.sent_at>=a.start AND m.sent_at<a.end))
                ORDER BY m.sent_at DESC,m.id DESC LIMIT ?''', (account, session, start, end, MAX_READ_ROWS + 1))
            rows = [self._indexed_source(row) for row in rows]
        return rows[:MAX_READ_ROWS], missing, len(rows) > MAX_READ_ROWS

    def _live_window(self, client, group, start, end, existing):
        account, session = self._account(), group['id']
        stop = lambda: self.stop() or client is not self.service._client
        scan = Scan(client, session, start, end, stop)
        names = {}
        try:
            for page in scan:
                page = [raw for raw in page if start <= int(raw.get('create_time') or 0) < end]
                unseen = {row.get('sender_username') for row in page if row.get('sender_username')} - names.keys()
                if unseen and hasattr(client, 'get_display_names'):
                    try:
                        fetched = client.get_display_names(list(unseen))
                    except (RuntimeError, OSError, ValueError):
                        fetched = {}
                    names.update({key: fetched.get(key, key) for key in unseen})
                for row in prepare(page, names, my_wxid=account):
                    key, _ = identity(session, row)
                    if key in existing:
                        continue
                    if len(existing) >= MAX_READ_ROWS:
                        return False, True
                    existing[key] = {'id': key, 'version': None, 'wxid': session, 'title': group['title'],
                                     'sent_at': int(row['create_time']), 'time': row['time_str'],
                                     'sender': row['sender_display'], 'kind': row['kind'],
                                     'text': row['text'], 'cursor': _cursor(row)}
        except Cancelled as exc:
            raise ValueError('任务已取消或微信账号已切换。') from exc
        return scan.complete, False

    def messages(self, group, start, end, report):
        self._bounded(start, end)
        report('正在查索引和归档')
        rows, missing, clipped = self._indexed_window(group, start, end)
        cache = {row['id']: row for row in rows}
        client = self.service._client
        gaps = []
        if missing and client is not None and not clipped:
            for start_at, end_at in reversed(missing):
                self.check()
                report('正在从微信补读未归档的时段')
                try:
                    complete, limited = self._live_window(client, group, start_at, end_at, cache)
                except (OSError, RuntimeError):
                    complete, limited = False, False
                clipped |= limited
                if not complete:
                    gaps.append((start_at, end_at))
        else:
            gaps = missing
        self.check()
        return sorted(cache.values(), key=lambda row: row['sent_at'], reverse=True), sorted(gaps), clipped

    def export(self, group, start, end, folder=None, report=lambda _: None):
        account, service = self._account(), self.service
        self._bounded(start, end)
        client = service._require_client()
        with service._gate:
            self.check()
            if client is not service._client:
                raise ValueError('微信连接已变更，请重试。')
            report('正在导出选定时段')
            selected = [{'wxid': group['id'], 'title': group['title']}]
            result = service.workspace.export(account, client, selected, start, root=folder or None,
                                              tag=f'助手-{uuid4().hex[:8]}', snapshot=True,
                                              now=end - 1, should_cancel=self.stop)
        self.check()
        if result.get('cancelled') or result.get('failed') or not (result.get('ok') or result.get('unchanged')):
            raise ValueError('未能完成这段消息的导出，请检查微信连接和保存目录。')
        return result['root']

    def schedules(self, start, end):
        account = self._account()
        calendar = self.service.calendar
        schedule = calendar.schedule(account, start, end)
        pending = calendar.search_pending(account, start=start, end=end, limit=35)
        self.check()
        return schedule[:60], pending

    def duplicates(self, apply=False):
        account = self._account()
        with self.service._gate:
            self.check()
            return self.service.calendar.cleanup_pending(account, apply=apply)

    def undo_pending(self, undo_id):
        account = self._account()
        with self.service._gate:
            self.check()
            entry = next((row for row in self.service.calendar.history(account) if row['id'] == str(undo_id)), None)
            if not entry or entry['action'] != '合并重复待定':
                raise ValueError('找不到这次待定合并。')
            return self.service.calendar.undo(account, undo_id)

    def answer(self, messages, report):
        service = self.service
        routes = service.analysis_routes()
        if not routes:
            return None
        operation = 'assistant:' + uuid4().hex
        for route in routes:
            self.check()
            channel, model_key, supplier_key = service._route_cooldown(route)
            cooldowns = (service.preferences.get(key) or {} for key in (model_key, supplier_key))
            if any(isinstance(cooldown, dict) and cooldown.get('until', 0) > time() for cooldown in cooldowns):
                continue
            report('正在等待 AI 回复')
            try:
                provider = service._make_provider(route['base_url'], route['model'], provider=route['provider'])
                reply, usage, _ = provider.complete(messages, [])
                if usage:
                    service.usage.record(self.account, operation, channel, route['model'], 'assistant', False,
                                         usage, _cost(provider, usage_totals([usage]), route['model']))
                self.check()
            except ProviderReplyError as exc:
                if exc.usage:
                    service.usage.record(self.account, operation, channel, route['model'], 'assistant', False,
                                         exc.usage, None)
            except ProviderUnavailable as exc:
                key = supplier_key if exc.code in (402, 429) and exc.scope == 'supplier' else model_key
                service._provider_cooldown(key, exc)
            except (ValueError, OSError, RuntimeError):
                self.check()
            else:
                if isinstance(reply.get('content'), str) and reply['content'].strip():
                    return reply['content'].strip()
        self.check()
        return None
