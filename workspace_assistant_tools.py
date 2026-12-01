"""Account-bound operations offered to the Chatfolio assistant."""
from time import time
from uuid import uuid4

from exporters.message_content import prepare
from workspace_ai import ChatProvider, ProviderReplyError, ProviderUnavailable, _cost, usage_totals
from workspace_data.database import CURRENT, decode
from workspace_data.ingest import Cancelled, Scan, identity


MAX_QUERY_DAYS = 366
MAX_READ_ROWS = 6000
SAMPLE_ROWS = 600
_INDEX_TERMS = 6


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
        self.on_stream = None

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

    def tracked_session_ids(self):
        return [row['wxid'] for row in self.service.workspace.tracking(self._account()) if not row.get('paused')]

    def tag_groups(self, ids, tag, previous=()):
        from gui.session_tags import clean_tag
        label = clean_tag(tag)
        account = self._account()
        with self.service._gate, self.service._tag_lock(account) as path:
            self.check()
            store = self.service._tags(account, path)
            if store.load_error:
                raise OSError('无法读取现有标签。')
            old = set(store.wxids_with(label))
            removed = (set(previous) & old) - set(ids)
            store.assign(ids, label)
            store.untag(removed, label)
            present = set(store.wxids_with(label))
            if present != old and not store.save():
                raise OSError('标签保存失败。')
            return {'ids': [key for key in ids if key in present], 'tag': label,
                    'owned': sorted(((present - old) | set(previous)) & present), 'removed': len(removed)}

    def save_profile_evidence(self, facts):
        saved, conflicts = set(), set()
        for row, key, value, quote in facts:
            self.check()
            status = self.service.calendar.memory.record_fact(
                self.account, key, value, {'id': row['id'], 'version': row.get('version'), 'quote': quote})['status']
            if status == 'active':
                saved.add(key)
            elif status == 'conflict':
                conflicts.add(key)
        return len(saved), len(conflicts)

    @staticmethod
    def _bounded(start, end):
        if not (0 <= start < end and end - start <= MAX_QUERY_DAYS * 86400):
            raise ValueError('每次可查不超过 366 天。请指定更短的范围。')

    @staticmethod
    def _indexed_source(row):
        item = decode(row)
        return {key: item.get(key) for key in ('id', 'version', 'wxid', 'title', 'sent_at', 'time',
                                               'sender', 'kind', 'text', 'role', 'status')}

    def _index_hits(self, terms, start, end, *, wxid=None, limit=80):
        account = self._account()
        unique = dict.fromkeys(term.strip() for term in terms
                               if isinstance(term, str) and 2 <= len(term.strip()) <= 48)
        for term in list(unique)[:_INDEX_TERMS]:
            self.check()
            for row in self.service.workspace.search(account, term, wxid=wxid, start=start, end=end,
                                                     limit=limit, groups_only=True):
                yield term, row
        self.check()

    def rank_groups(self, groups, start, end, terms):
        """Prefer groups with matching indexed evidence without contacting a model."""
        self._bounded(start, end)
        matches = {group['id']: set() for group in groups}
        for term, row in self._index_hits(terms, start, end):
            if row['wxid'] in matches:
                matches[row['wxid']].add(term)
        return sorted(groups, key=lambda group: (-len(matches[group['id']]), -int(group.get('timestamp') or 0)))

    def _indexed_window(self, group, start, end, limit):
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
                ORDER BY m.sent_at DESC,m.id DESC LIMIT ?''', (account, session, start, end, limit + 1))
            rows = [self._indexed_source(row) for row in rows]
        return rows[:limit], missing, len(rows) > limit

    def _live_window(self, client, group, start, end, existing, limit):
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
                    if len(existing) >= limit:
                        return False, True
                    existing[key] = {'id': key, 'version': None, 'wxid': session, 'title': group['title'],
                                     'sent_at': int(row['create_time']), 'time': row['time_str'],
                                     'sender': row['sender_display'], 'kind': row['kind'],
                                     'role': 'self' if row.get('is_mine') else 'other',
                                     'text': row['text'], 'cursor': _cursor(row)}
        except Cancelled as exc:
            raise ValueError('任务已取消或微信账号已切换。') from exc
        return scan.complete, False

    def messages(self, group, start, end, report, *, limit=MAX_READ_ROWS):
        self._bounded(start, end)
        report('正在查索引和归档')
        rows, missing, clipped = self._indexed_window(group, start, end, limit)
        cache = {row['id']: row for row in rows}
        client = self.service._client
        gaps = []
        if missing and client is not None and not clipped:
            for start_at, end_at in reversed(missing):
                self.check()
                report('正在从微信补读未归档的时段')
                try:
                    complete, limited = self._live_window(client, group, start_at, end_at, cache, limit)
                except (OSError, RuntimeError):
                    complete, limited = False, False
                clipped |= limited
                if not complete:
                    gaps.append((start_at, end_at))
        else:
            gaps = missing
        self.check()
        return sorted(cache.values(), key=lambda row: row['sent_at'], reverse=True), sorted(gaps), clipped

    def sample_messages(self, group, start, end, report, *, terms=()):
        rows, gaps, clipped = self.messages(group, start, end, report, limit=SAMPLE_ROWS)
        hits = {row['id']: row for _, row in
                self._index_hits(terms, start, end, wxid=group['id'], limit=16)}
        if not hits:
            return rows, gaps, clipped
        tail = [row for row in rows if row['id'] not in hits]
        combined = [*hits.values(), *tail[:SAMPLE_ROWS - len(hits)]]
        return sorted(combined, key=lambda row: row['sent_at'], reverse=True), gaps, clipped or len(hits) + len(tail) > SAMPLE_ROWS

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

    def calendar_evidence(self, references):
        account = self._account()
        found = []
        for ref in references:
            self.check()
            latest = self.service.workspace.message(account, ref['id'])
            if not latest or latest.get('status') in ('recalled', 'deleted') or latest.get('version') != ref.get('version'):
                continue
            message = self.service._message_evidence_text(account, latest)
            found.append({**message, 'quote': ref.get('quote', ''), 'session_id': message.get('wxid')})
        return found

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

    def ready(self):
        return self.service.assistant_ready()

    def answer(self, messages, report):
        reply = self._complete(messages, report)
        return reply['content'].strip() if reply else None

    def guide(self, messages, function, report):
        return self._complete(messages, report, function=function, guided=True)

    def _complete(self, messages, report, *, function=None, guided=False):
        service = self.service
        routes = service.analysis_routes()
        if not routes:
            return None
        operation = 'assistant:' + uuid4().hex
        sent = 0
        tools = [function] if function else []
        for route in routes:
            self.check()
            channel, model_key, supplier_key = service._route_cooldown(route)
            cooldowns = (service.preferences.get(key) or {} for key in (model_key, supplier_key))
            if any(isinstance(cooldown, dict) and cooldown.get('until', 0) > time() for cooldown in cooldowns):
                continue
            report('正在等待 AI 回复')
            if self.on_stream:
                self.on_stream('waiting', '')
            attempted = False
            usage = {}
            success = False
            try:
                provider = service._make_provider(route['base_url'], route['model'], provider=route['provider'])
                options = {'max_tokens': 750} if guided and isinstance(provider, ChatProvider) else {}
                self.check()
                attempted = True
                sent += 1
                if self.on_stream and isinstance(provider, ChatProvider):
                    reply, usage, _ = provider.complete_stream(messages, tools, on_event=self.on_stream,
                                                                cancelled=self.stop, **options)
                else:
                    reply, usage, _ = provider.complete(messages, tools, **options)
                success = isinstance(reply, dict) and (
                    bool(function and reply.get('tool_calls')) or
                    bool(isinstance(reply.get('content'), str) and reply['content'].strip()))
            except ProviderReplyError as exc:
                usage = exc.usage
            except ProviderUnavailable as exc:
                usage = exc.usage
                key = supplier_key if exc.code in (402, 429) and exc.scope == 'supplier' else model_key
                service._provider_cooldown(key, exc)
            except (ValueError, OSError, RuntimeError):
                self.check()
            finally:
                if attempted:
                    usage = _reported_usage(usage)
                    service.usage.record(self.account, operation, channel, route['model'], 'assistant', sent > 1,
                                         usage, _cost(provider, usage_totals([usage]), route['model']) if usage else None)
            self.check()
            if success:
                if self.on_stream:
                    self.on_stream('model_received', '')
                return reply
            if self.on_stream:
                self.on_stream('reset', '')
        self.check()
        return None


def _reported_usage(value):
    if not isinstance(value, dict):
        return {}
    counts = {key: count for key in ('total_tokens', 'prompt_tokens', 'completion_tokens',
                                      'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')
              if type(count := value.get(key)) is int and 0 <= count < 1 << 31}
    details = value.get('prompt_tokens_details')
    if isinstance(details, dict):
        hit = details.get('cached_tokens')
        if type(hit) is int and 0 <= hit < 1 << 31:
            counts['prompt_tokens_details'] = {'cached_tokens': hit}
    return counts
