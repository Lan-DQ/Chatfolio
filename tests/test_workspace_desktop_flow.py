from datetime import date, timedelta
import json
from pathlib import Path
from threading import Barrier, Lock
from time import time

import pytest

from workspace_service import WorkspaceService
from workspace_ai import Analyzer, ChatProvider, ProviderUnavailable, compact_message, split_messages
from workspace_documents import read_document


class TestPreferences:
    __test__ = False

    def __init__(self):
        self.store = {}

    def get(self, key, default=None):
        return self.store.get(key, default)

    def update(self, **fields):
        self.store.update(fields)

    def secret(self, name):
        return self.store.get(name, '')

    @staticmethod
    def encode_secret(value):
        return value


class FakeWeChat:
    source_dir = ''
    message_range_complete = True

    def start(self, key, root, account_dir):
        self.source_dir = account_dir
        self.sent = int(time()) - 60
        self.raw = [self.message(1, '课程群全体同学提交设计文档，截止日期见通知。')]

    def message(self, number, body):
        return {'local_id': number, 'server_id': str(number), 'local_type': 1,
                'create_time': self.sent + number, 'sender_username': 'teacher',
                'sort_seq': number, 'shard_name': 'message_0.db', 'message_content': body}

    def stop(self):
        pass

    def get_sessions(self):
        return [{'username': 'a@chatroom', 'sort_timestamp': 1, 'summary': '最近消息'},
                {'username': 'gh_abc', 'sort_timestamp': 2, 'summary': '推送'},
                {'username': '@placeholder_foldgroup', 'sort_timestamp': 3, 'summary': '折叠'}]

    def get_display_names(self, ids):
        return {item: '课程群' if item.endswith('@chatroom') else '老师' for item in ids}

    def get_message_range(self, wxid, start, end):
        page = [row for row in reversed(self.raw) if start <= row['create_time'] < end]
        if page:
            yield page

    def count_message_range(self, wxid, start, end):
        return sum(len(page) for page in self.get_message_range(wxid, start, end))

    def get_recent_messages(self, wxid, limit, before):
        return [msg for msg in reversed(self.raw) if before is None or msg['create_time'] < before][:limit]


class FakeProvider:
    official = False
    outcome = 'create'
    action_title = '提交设计文档'
    fail = False

    def __init__(self, base_url, model, key):
        assert key == 'key'
        self.model = model

    def complete(self, messages, tools, model='', force=False):
        if self.fail:
            raise RuntimeError('simulated network problem')
        if tools[0]['function']['name'] == 'review_schedule_batch':
            candidates = json.loads(messages[1]['content'])['candidates']
            arguments = {'decisions': [{'id': item['id'], 'decision': 'approve'} for item in candidates]}
            return {'tool_calls': [{'function': {'name': 'review_schedule_batch', 'arguments': json.dumps(arguments)}}]}, {
                'prompt_tokens': 70, 'completion_tokens': 3}, 'tool_calls'
        if any(msg['role'] == 'tool' for msg in messages):
            return {'content': 'done'}, {'completion_tokens': 5}, 'stop'
        first = json.loads(messages[1]['content'])['messages']
        source = dict(zip(first['columns'], first['groups'][0][3][0]))
        fields = {'title': self.action_title, 'kind': 'deadline',
                  'date': (date.today() + timedelta(days=2)).isoformat()}
        details = {'action': self.outcome, 'fields': fields,
                   'evidence': [{field: source[field] for field in ('id', 'version')}],
                   'reason': '报名资格未确认', 'question': '你是否报名？'}
        return {'tool_calls': [{'id': '1', 'type': 'function',
                                'function': {'name': 'write_schedule', 'arguments': json.dumps(details)}}]}, {
            'prompt_tokens': 380, 'prompt_cache_hit_tokens': 250}, 'tool_calls'

    def check_catalog(self):
        self.test()

    def test(self):
        return {'ok': True, 'model': self.model}


@pytest.fixture
def service(tmp_path):
    app = WorkspaceService(tmp_path / 'data', client_factory=FakeWeChat,
                           provider_factory=FakeProvider, preferences=TestPreferences())
    for name in ('wxid_example_4f0c', 'wxid_second_400a'):
        account = tmp_path / 'xwechat_files' / name
        account.mkdir(parents=True)
        (account / 'session.db').touch()
    accounts = app.discover(str(account.parent))['accounts']
    app.connect(accounts[0]['path'], 'a' * 64)
    app.set_tag(['a@chatroom'], '学习')
    yield app, accounts
    app.close()


def test_full_tracking_ai_evidence_and_undo(service, monkeypatch):
    app, accounts = service
    entries = app.sessions()
    assert [r['category'] for r in entries] == ['service', 'group']
    assert entries[1]['tags'] == ['学习']
    assert app.preview('a@chatroom')[0]['sender'] == '老师'
    estimate = app.estimate_tracking(['a@chatroom'], {'mode': 'days', 'days': 1})
    assert estimate['messages'] == 1 and 0 < estimate['input_low'] < estimate['input_high']
    assert app.test_api('https://example.test', 'model', 'key')['ok']
    app.save_api('https://example.test', 'model', 'key')
    monkeypatch.setattr(FakeProvider, 'fail', True)
    first = app.start_tracking(['a@chatroom'], {'mode': 'days', 'days': 1})
    assert first['pending_batches'] == 1 and first['errors']
    assert app.schedule() == []
    monkeypatch.setattr(FakeProvider, 'fail', False)
    result = app.refresh(['a@chatroom'])
    assert result['pending_batches'] == 0 and result['analyzed'] == 1
    assert result['usage']['cache_hit_tokens'] == 250
    event, = app.schedule()
    evidence, = app.evidence(event['id'])
    assert evidence['version'] == 1 and evidence['context'][0]['id'] == evidence['id']
    assert app.refresh(['a@chatroom'])['analyzed'] == 0
    app.event_action(event['id'], 'delete')
    assert not app.schedule()
    app.undo(app.history()[0]['id'])
    assert app.schedule()[0]['id'] == event['id']
    app.connect(accounts[1]['path'], 'b' * 64)
    assert not app.schedule() and not app.tracks()
    app.connect(accounts[0]['path'])
    assert len(app.schedule()) == 1 and len(app.tracks()) == 1


def test_pending_answer_and_manual_lock(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    monkeypatch.setattr(FakeProvider, 'outcome', 'ask')
    app.start_tracking(['a@chatroom'], {'mode': 'all'})
    decision, = app.pending()
    assert app.evidence_for_refs(decision['evidence'])[0]['text']
    monkeypatch.setattr(FakeProvider, 'outcome', 'create')
    result = app.resolve_pending(decision['id'], 'answer', {'answer': '已报名'})
    assert result['scheduled']
    assert not app.pending()
    event, = app.schedule()
    app.save_event({'location': '自填地点'}, event['id'])
    account = app.connection_info()['account_id']
    pending = app.calendar.apply_ai(account, 'modify', {'location': '会场'},
                                    event['evidence'], event_id=event['id'], version=2)
    assert pending['status'] == 'pending'
    with pytest.raises(ValueError, match='默认方案'):
        app.resolve_pending(pending['id'], 'accept')
    app.resolve_pending(pending['id'], 'edit', {'location': '会场'})
    assert app.schedule()[0]['location'] == '会场'
    app.undo(app.history()[0]['id'])
    assert app.schedule()[0]['location'] == '自填地点'


@pytest.mark.parametrize('fail', [False, True])
def test_pending_review_reports_real_inflight_model_and_clears_on_completion(service, monkeypatch, fail):
    app, _ = service
    app.save_api('https://example.test', 'fixture-model', 'key')
    monkeypatch.setattr(FakeProvider, 'outcome', 'ask')
    app.start_tracking(['a@chatroom'], {'mode': 'all'})
    pending, = app.pending()
    saved = app.resolve_pending(pending['id'], 'answer', {'answer': '测试答复'}, defer_review=True)
    assert saved['review'] and not app.analysis_activity()['followups']
    calls = []

    def reply(provider, messages, tools, **options):
        state = app.analysis_activity()
        current, = state['followups']
        assert current['title'] == pending['title'] and current['model'] == provider.model
        assert current['stage'] == 'analysis' and current['request_count'] == 1
        assert current['inflight'] is not None and not state['lanes']
        calls.append(provider.model)
        if fail:
            raise ProviderUnavailable('上游无响应')
        return {'content': '仍缺少匹配的安排'}, {'prompt_tokens': 5}, 'stop'

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    if fail:
        with pytest.raises(ProviderUnavailable, match='上游无响应'):
            app.review_pending(pending['id'])
    else:
        assert not app.review_pending(pending['id'])['scheduled']
    assert calls == ['fixture-model'] and not app.analysis_activity()['followups']
    assert app.pending()[0]['answer'] == '测试答复' and not app.schedule()


def test_provider_cooldown_resumes_from_review_draft(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    clock = [time()]
    monkeypatch.setattr('workspace_service.time', lambda: clock[0])
    complete = FakeProvider.complete
    calls = []
    waiting = True

    def reply(provider, messages, tools, **options):
        stage = 'review' if tools[0]['function']['name'] == 'review_schedule_batch' else 'analysis'
        calls.append(stage)
        assert app.analysis_activity()['inflight'] is not None
        if stage == 'review' and waiting:
            raise ProviderUnavailable('test limit', code=429, retry_after=300)
        return complete(provider, messages, tools, **options)

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    result = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert result['analysis_wait']['until'] == int(clock[0]) + 300
    assert app.analysis_activity()['phase'] == 'waiting'
    assert result['pending_batches'] == 1 and not result['errors'] and not app.schedule()
    assert result['batch_progress']['waiting'] == 1 and result['batch_progress']['done'] == 0
    assert calls == ['analysis', 'analysis', 'review']
    assert app.refresh()['pending_batches'] == 1 and len(calls) == 3
    waiting = False
    clock[0] += 301
    resumed = app.refresh(force=False)
    assert resumed['pending_batches'] == 0 and len(app.schedule()) == 1
    assert resumed['batch_progress']['done'] == resumed['batch_progress']['total'] == 1
    assert calls == ['analysis', 'analysis', 'review', 'review']
    assert app.analysis_activity()['output_tokens'] == 3


@pytest.mark.parametrize('code, maximum', [(408, 2), (504, 2), (503, 2), (429, 1), (402, 1)])
def test_retry_budget_handoff_and_cross_round_cooldown(service, monkeypatch, code, maximum):
    app, _ = service
    app.save_api('https://example.test', 'primary', 'key')
    monkeypatch.setattr(app.ofm_standalone, 'provider', lambda model: FakeProvider('', model, 'key'))
    app.add_backup_api('', 'qodercn/gfmodel', provider='ofm_standalone')
    clock = [int(time())]
    monkeypatch.setattr('workspace_service.time', lambda: clock[0])
    calls = []
    available = False

    def reply(provider, messages, tools, **options):
        calls.append(provider.model)
        if provider.model == 'primary' and not available:
            raise ProviderUnavailable('simulated provider issue', code=code)
        return {'content': '无日程'}, {'prompt_tokens': 20}, 'stop'

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    app.workspace.begin_tracking(app._account, [{'wxid': 'a@chatroom', 'title': '课程群'}], 0)
    progress = []
    first = app.refresh(force=False, progress=progress.append)
    assert calls == ['primary'] * maximum + ['qodercn/gfmodel']
    assert not first['errors'] and first['pending_batches'] == 0
    assert first['route_switches'][-1]['to'] == 'qodercn/gfmodel'
    if maximum > 1:
        assert any(lane.get('retry', {}).get('total') == maximum
                   for snapshot in progress for lane in snapshot.get('lanes', []))
    calls.clear()
    available = True
    app._client.raw.append(app._client.message(2, '新增提醒'))
    second = app.refresh(force=True)
    assert calls == ['qodercn/gfmodel']
    assert second['pending_batches'] == 0
    assert first['route_switches'][-1]['until'] == clock[0] + 300
    clock[0] += 300
    app._client.raw.append(app._client.message(3, '冷却到期的新通知'))
    assert app.refresh(force=True)['pending_batches'] == 0
    assert calls == ['qodercn/gfmodel', 'primary']


@pytest.mark.parametrize('scope, target, retry_after', [
    ('model', 'secondary', 0), ('supplier', 'qodercn/test', 180), ('', 'secondary', 0),
])
def test_rate_limit_scope_persists_across_manual_refresh_until_expiry(service, monkeypatch, scope, target, retry_after):
    app, _ = service
    app.save_api('https://example.test', 'primary', 'key')
    app.add_backup_api('https://example.test', 'secondary', provider='custom')
    monkeypatch.setattr(app.ofm_standalone, 'provider', lambda model: FakeProvider('', model, 'key'))
    app.add_backup_api('', 'qodercn/test', provider='ofm_standalone')
    clock = [int(time())]
    monkeypatch.setattr('workspace_service.time', lambda: clock[0])
    expires = clock[0] + (retry_after or 300)
    calls = []

    def reply(provider, messages, tools, **options):
        calls.append(provider.model)
        if provider.model == 'primary' and clock[0] < expires:
            raise ProviderUnavailable('test rate limit', code=429, scope=scope, retry_after=retry_after)
        return {'content': '无日程'}, {'prompt_tokens': 20}, 'stop'

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    result = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert not result['errors'] and result['pending_batches'] == 0
    assert calls == ['primary', target]
    assert result['route_switches'][0]['until'] == expires

    clock[0] = expires - 1
    app._client.raw.append(app._client.message(2, '新增提醒'))
    assert app.refresh(force=True)['pending_batches'] == 0
    assert calls == ['primary', target, target]

    clock[0] = expires
    app._client.raw.append(app._client.message(3, '新的通知'))
    assert app.refresh(force=True)['pending_batches'] == 0
    assert calls == ['primary', target, target, 'primary']


def test_idle_automatic_retries_respect_cooldown_after_restart(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'primary', 'key')
    clock = [int(time())]
    monkeypatch.setattr('workspace_service.time', lambda: clock[0])
    calls = []

    def reply(provider, messages, tools, **options):
        calls.append(provider.model)
        raise ProviderUnavailable('simulated credits exhausted', code=402)

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    first = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    expected = first['analysis_wait']['until']
    app._unfinished_analysis.clear()
    clock[0] += 60
    held = app.refresh(force=False)
    assert held['analysis_wait']['until'] == expected and calls == ['primary']
    manual = app.refresh(force=True)
    assert manual['analysis_wait']['until'] == expected and calls == ['primary']
    clock[0] = expected + 1
    app.refresh(force=False)
    assert calls == ['primary', 'primary']


def test_attachment_sections_and_endpoint_rules(tmp_path):
    attachment = tmp_path / '资料.txt'
    attachment.write_text('A' * 1750 + '截止日期见这里', encoding='utf-8')
    results = read_document({'source_path': str(attachment), 'status': 'available'}, query='截止')
    assert results['sections'][0]['section'] == 2
    assert ('http://127.0.0.1:5281/v1') == ChatProvider('http://127.0.0.1:5281/v1', 'm', 'k').base_url
    with pytest.raises(ValueError):
        ChatProvider('http://example.test', 'm', 'k')


def test_backup_route_order_and_resume_across_providers(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'primary', 'key')
    monkeypatch.setattr(app.ofm_standalone, 'provider', lambda model: FakeProvider('', model, 'key'))
    app.add_backup_api('', 'qodercn/gfmodel', provider='ofm_standalone')
    app.add_backup_api('https://example.test', 'second', provider='custom')
    app.save_backup_routes(list(reversed(app.backup_routes())))
    assert app.api_settings()['model'] == 'primary'
    assert [item['model'] for item in app.analysis_routes()] == ['primary', 'second', 'qodercn/gfmodel']
    complete = FakeProvider.complete
    calls = []

    def reply(provider, messages, tools, **options):
        review = tools[0]['function']['name'] == 'review_schedule_batch'
        calls.append((provider.model, review))
        if review and provider.model == 'primary':
            raise ProviderUnavailable('empty credits', code=402)
        if provider.model == 'second':
            raise ProviderUnavailable('model removed', code=404)
        return complete(provider, messages, tools, **options)

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    snapshots = []
    result = app.start_tracking(['a@chatroom'], {'mode': 'all'}, progress=snapshots.append)
    assert not result['errors'] and result['pending_batches'] == 0
    assert [row['to'] for row in result['route_switches']] == ['second', 'qodercn/gfmodel']
    assert calls == [('primary', False), ('primary', False), ('primary', True), ('second', True), ('qodercn/gfmodel', True)]
    assert len(app.schedule()) == 1 and app.analysis_activity()['model'] == 'qodercn/gfmodel'
    switched = [lane for item in snapshots for lane in item['lanes'] if lane['route'] == 3]
    assert switched and switched[0]['model'] == 'qodercn/gfmodel'
    assert switched[0]['provider'] == 'ofm_standalone'
    assert not switched[0].get('inflight') and not switched[0].get('stage')
    assert any(lane.get('inflight') is not None and lane['stage'] == 'review' for lane in switched)
    assert app.api_settings()['model'] == 'primary'
    request = app.analysis_activity()['last_request']
    assert (request['model'], request['provider'], request['success']) == ('qodercn/gfmodel', 'ofm_standalone', True)
    from gui.desktop_progress import analysis_model_text, last_request_caption
    assert analysis_model_text(switched[0]) == 'QoderCN · GLM-5.3-Flash'
    assert last_request_caption(request).startswith('QoderCN · GLM-5.3-Flash · 已返回')


def test_final_write_avoids_confirmation_round_and_keeps_review(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    complete = FakeProvider.complete
    stages = []

    def reply(provider, messages, tools, **options):
        result, usage, finish = complete(provider, messages, tools, **options)
        if tools[0]['function']['name'] == 'review_schedule_batch':
            stages.append('review')
        else:
            stages.append('analysis')
            function = result['tool_calls'][0]['function']
            arguments = json.loads(function['arguments'])
            arguments['batch_complete'] = True
            function['arguments'] = json.dumps(arguments)
        return result, usage, finish

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    snapshots = []
    app.start_tracking(['a@chatroom'], {'mode': 'all'}, progress=snapshots.append)
    assert stages == ['analysis', 'review']
    assert len(app.schedule()) == 1
    timeline = app.analysis_activity()['timeline']
    phases = [event['phase'] for event in timeline]
    expected = ('awaiting', 'received', 'candidate', 'reviewing', 'awaiting',
                'received', 'saving', 'committed', 'completed')
    start = phases.index('awaiting')
    assert tuple(phases[start:start + len(expected)]) == expected
    assert [event['stage'] for event in timeline if event['phase'] == 'received'] == ['analysis', 'review']
    assert any(lane['phase'] == 'received' and lane.get('inflight') is None
               for state in snapshots for lane in state.get('lanes', ()))


def test_compact_budget_packs_history_without_dropping_messages():
    rows = [{'id': f'{i:064x}', 'version': 1, 'wxid': 'class@chatroom', 'title': '课程通知群',
             'sent_at': int(time()), 'sender': '学生', 'sender_id': 'classmate', 'role': 'other',
             'kind': 'text', 'status': 'active', 'action': 'added', 'text': f'今天的消息已经看过了。{i}'}
            for i in range(90)]
    assert len(list(split_messages(rows))) > 1
    chunk, = list(split_messages(rows, packed_layout=True))
    assert [row['id'] for row in chunk] == [row['id'] for row in rows]


@pytest.mark.parametrize('lane_setting, lanes', [(1, 1), (None, 3), (9, 5)])
def test_analysis_parallel_lanes_are_bounded(service, monkeypatch, lane_setting, lanes):
    app, _ = service
    if lane_setting is not None:
        app.save_analysis_options(False, False, lane_setting)
    assert app.analysis_options()['parallel'] == lanes
    app.save_api('https://example.test', 'primary', 'key')
    chats = [{'wxid': f'{i}@chatroom', 'title': f'群{i}'} for i in range(1, 6)]
    app.workspace.begin_tracking(app._account, chats, 0)
    client = app._client
    raw = {chat['wxid']: client.message(i, f'追踪回归通知 {i}') for i, chat in enumerate(chats, 1)}
    client.get_message_range = lambda chat, start, end: iter([
        [raw[chat]] if start <= raw[chat]['create_time'] < end else []])
    lock = Lock()
    barrier = Barrier(lanes)
    calls = []
    def reply(provider, messages, tools, **options):
        groups = json.loads(messages[1]['content'])['messages']['groups']
        with lock:
            calls.append(groups[0][0])
            first_wave = len(calls) <= lanes
        if first_wave:
            barrier.wait(timeout=5)
        return {'content': '无日程'}, {'prompt_tokens': 1}, 'stop'
    monkeypatch.setattr(FakeProvider, 'complete', reply)
    first = app.refresh(force=False)
    assert not first['errors'] and first['analyzed'] == 5
    assert len(set(calls)) == len(calls) == 5
    repeated = app.refresh(force=True)
    assert repeated['analyzed'] == 0 and len(calls) == 5


def test_recent_first_parallel_and_shared_supplier_failover(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'primary', 'key')
    app.add_backup_api('https://example.test', 'same-supplier', provider='custom')
    monkeypatch.setattr(app.ofm_standalone, 'provider', lambda model: FakeProvider('', model, 'key'))
    app.add_backup_api('', 'qodercn/test', provider='ofm_standalone')
    chats = [{'wxid': f'{i}@chatroom', 'title': f'群{i}'} for i in (1, 2)]
    app.workspace.begin_tracking(app._account, chats, 0)
    client = app._client
    raw = {}
    for number, chat in enumerate(chats, 1):
        fresh = client.message(number, '课程群全体同学提交设计文档，截止日期见通知。')
        old = dict(client.message(number + 2, '两周前的旧消息'), create_time=fresh['create_time'] - 14 * 86400)
        raw[chat['wxid']] = [old, fresh]
    client.get_message_range = lambda chat, start, end: iter([
        [row for row in raw[chat] if start <= row['create_time'] < end]])
    barrier, lock = Barrier(2), Lock()
    calls = []
    complete = FakeProvider.complete

    def reply(provider, messages, tools, **options):
        first = json.loads(messages[1]['content'])
        if 'messages' not in first:
            return complete(provider, messages, tools, **options)
        groups = first['messages']['groups']
        old = '两周前' in str(groups)
        with lock:
            calls.append((provider.model, old, groups[0][1]))
        if provider.model == 'primary':
            barrier.wait(timeout=5)
            raise ProviderUnavailable('test limit', code=429, scope='supplier')
        if old:
            return {'content': '无日程'}, {'prompt_tokens': 40}, 'stop'
        return complete(provider, messages, tools, **options)

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    states = []
    result = app.refresh(force=False, progress=states.append)
    assert not result['errors'] and not result['pending_batches'] and result['analyzed'] == 4
    assert {item[2] for item in calls[:2]} == {'群1', '群2'}
    assert all(item[:2] == ('primary', False) for item in calls[:2])
    assert not any(item[0] == 'same-supplier' for item in calls)
    for title in ('群1', '群2'):
        phases = [item[1] for item in calls if item[0] == 'qodercn/test' and item[2] == title]
        assert phases == [False, True]
    assert len(app.schedule()) == 1
    counts = [state['batch_progress'] for state in states]
    assert [state['done'] for state in counts] == sorted(state['done'] for state in counts)
    assert all(state['total'] == sum(state[name] for name in (
        'done', 'processing', 'queued', 'waiting', 'paused', 'failed', 'held', 'dependent')) for state in counts)
    assert any(state['processing'] == 2 for state in counts)
    assert any(state['total'] == 4 and state['history_added'] == 2 for state in counts)
    assert result['batch_progress']['done'] == result['batch_progress']['total'] == 4
    assert result['batch_progress']['recent'] == result['batch_progress']['historical'] == {'done': 2, 'total': 2}
    assert all({lane['lane'] for lane in state['lanes']} == {0, 1}
               for state in states if len(state['lanes']) == 2)


def test_paused_recent_pass_retains_completed_count_on_resume(service):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    client = app._client
    recent = client.raw[0]
    client.raw.insert(0, dict(client.message(2, '较早的课程通知'),
                              create_time=recent['create_time'] - 14 * 86400))

    def pause_after_recent(state):
        counts = state['batch_progress']
        if counts['done'] == 1:
            app.set_analysis_paused(True)

    paused = app.start_tracking(['a@chatroom'], {'mode': 'all'}, progress=pause_after_recent)
    assert paused['analysis_paused']
    counts = paused['batch_progress']
    assert (counts['done'], counts['paused'], counts['total']) == (1, 1, 2)

    app.set_analysis_paused(False)
    states = []
    resumed = app.resume_analysis(progress=states.append)
    assert resumed['batch_progress']['done'] == resumed['batch_progress']['total'] == 2
    assert all(state['batch_progress']['done'] >= 1 for state in states)


def test_mid_analysis_failover_preserves_draft_and_tool_transcript(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'primary', 'key')
    monkeypatch.setattr(app.ofm_standalone, 'provider', lambda model: FakeProvider('', model, 'key'))
    app.add_backup_api('', 'qodercn/test', provider='ofm_standalone')
    complete = FakeProvider.complete
    sent = []

    def reply(provider, messages, tools, **options):
        stage = 'review' if tools[0]['function']['name'] == 'review_schedule_batch' else 'analysis'
        sent.append((provider.model, stage))
        if stage == 'analysis' and any(msg['role'] == 'tool' for msg in messages):
            assert any('drafted' in (msg.get('content') or '') for msg in messages if msg['role'] == 'tool')
            if provider.model == 'primary':
                raise ProviderUnavailable('rate limit', code=429)
            return {'content': '已全部处理'}, {'prompt_tokens': 20, 'completion_tokens': 5}, 'stop'
        return complete(provider, messages, tools, **options)

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    result = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert not result['errors'] and result['pending_batches'] == 0
    assert sent == [('primary', 'analysis'), ('primary', 'analysis'), ('qodercn/test', 'analysis'), ('qodercn/test', 'review')]
    events = app.schedule()
    assert len(events) == 1 and len(events[0]['evidence']) == 1
    assert app.refresh(force=False)['pending_batches'] == 0 and len(sent) == 4 and app.schedule() == events


def test_stalled_batch_saves_candidates_and_requires_explicit_resume(service, monkeypatch):
    app, accounts = service
    app.save_api('https://example.test', 'primary', 'key')
    app._client.raw.extend(app._client.message(i, f'讨论设计文档 {i}') for i in range(2, 7))
    complete = FakeProvider.complete
    calls = []
    end_stall = False

    def reply(provider, messages, tools, **options):
        stage = 'review' if tools[0]['function']['name'] == 'review_schedule_batch' else 'analysis'
        calls.append(stage)
        if stage == 'review':
            return complete(provider, messages, tools, **options)
        if len(calls) == 1:
            submitted = json.loads(messages[1]['content'])['messages']
            assert sum(len(group[3]) for group in submitted['groups']) == 6
            return complete(provider, messages, tools, **options)
        if end_stall or len(calls) == 7:
            assert 'search_history' not in {tool['function']['name'] for tool in tools}
        if end_stall:
            saved = [json.loads(msg['content'])['saved_candidates'] for msg in messages[2:]
                     if msg['role'] == 'user' and 'saved_candidates' in msg['content']]
            assert saved and any('提交设计文档' in json.dumps(rows, ensure_ascii=False) for rows in saved)
            return {'tool_calls': [{'id': 'finish', 'function': {
                'name': 'finish_analysis', 'arguments': '{}'}}]}, {'prompt_tokens': 20}, 'tool_calls'
        return {'tool_calls': [{'id': f'read-{len(calls)}', 'function': {
            'name': 'search_history', 'arguments': json.dumps({'query': f'设计{len(calls)}'})}}]}, {'prompt_tokens': 20}, 'tool_calls'

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    first = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert not first['errors'] and first['batch_progress']['held'] == 1 and len(calls) == 7
    assert not app.schedule()
    assert app.refresh(force=True)['batch_progress']['held'] == 1 and len(calls) == 7

    end_stall = True
    restarted = WorkspaceService(app.data_root, client_factory=FakeWeChat,
                                 provider_factory=FakeProvider, preferences=app.preferences)
    try:
        restarted.connect(accounts[0]['path'])
        restarted._client.raw = [dict(row) for row in app._client.raw]
        assert not restarted.schedule()
        assert restarted.refresh(force=False)['batch_progress']['held'] == 1
        assert restarted.resume_analysis()['batch_progress']['held'] == 1
        assert len(calls) == 7
        result = restarted.resume_analysis(include_held=True)
        assert calls == ['analysis'] * 8 + ['review']
        assert not result['errors'] and not result['pending_batches'] and len(restarted.schedule()) == 1
        assert restarted.refresh(force=True)['pending_batches'] == 0 and len(calls) == 9
    finally:
        restarted.close()


def test_partial_review_resumes_remaining_candidates_only(service, monkeypatch):
    app, accounts = service
    app.save_api('https://example.test', 'model', 'key')
    app._client.raw[0]['message_content'] = '全体同学须完成设计报告并参加答辩，具体时间见通知。'
    reviewed = []
    analysis_calls = []
    titles = ['提交设计报告', '参加设计答辩']

    def reply(provider, messages, tools, **options):
        payload = json.loads(messages[1]['content'])
        if tools[0]['function']['name'] == 'review_schedule_batch':
            candidates = payload['candidates']
            reviewed.append([item['fields']['title'] for item in candidates])
            if len(reviewed) == 1:
                app.set_analysis_paused(True)
            return {'tool_calls': [{'function': {'name': 'review_schedule_batch', 'arguments': json.dumps({
                'decisions': [{'id': candidates[0]['id'], 'decision': 'approve'}],
            })}}]}, {'prompt_tokens': 40}, 'tool_calls'
        analysis_calls.append(payload)
        submitted = payload['messages']
        row = dict(zip(submitted['columns'], submitted['groups'][0][3][0]))
        calls = []
        for index, title in enumerate(titles):
            arguments = {
                'action': 'create',
                'fields': {'title': title, 'kind': 'deadline',
                           'date': (date.today() + timedelta(days=index + 2)).isoformat()},
                'evidence': [{'id': row['id'], 'version': row['version']}],
                'batch_complete': index == 1,
            }
            calls.append({'id': f'write-{index}', 'function': {
                'name': 'write_schedule', 'arguments': json.dumps(arguments)}})
        return {'tool_calls': calls}, {}, 'tool_calls'

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    paused = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert paused['analysis_paused'] and not app.schedule()
    assert reviewed == [titles]

    restarted = WorkspaceService(app.data_root, client_factory=FakeWeChat,
                                 provider_factory=FakeProvider, preferences=app.preferences)
    try:
        restarted.connect(accounts[0]['path'])
        restarted._client.raw = [dict(row) for row in app._client.raw]
        restarted.set_analysis_paused(False)
        finished = restarted.resume_analysis()
        assert not finished['errors'] and finished['pending_batches'] == 0
        assert finished['review']['checked'] == 2
        assert reviewed == [titles, [titles[1]]] and len(analysis_calls) == 1
        assert [item['title'] for item in restarted.schedule()] == titles
        assert restarted.refresh(force=True)['analyzed'] == 0 and len(reviewed) == 2
    finally:
        restarted.close()


@pytest.mark.parametrize('limit, pause_after', [(5, 4), (16, 12)])
def test_paused_analysis_keeps_turn_limits_after_restart(service, monkeypatch, limit, pause_after):
    app, accounts = service
    app.save_api('https://example.test', 'model', 'key')
    calls = []

    def reply(provider, messages, tools, **options):
        calls.append(len(calls) + 1)
        turn = calls[-1]
        return {'tool_calls': [{'id': f'query-{turn}', 'function': {
            'name': 'search_history', 'arguments': json.dumps({'query': f'通知{turn}'})}}]}, {}, 'tool_calls'

    def search(account, query, **kwargs):
        if len(calls) == pause_after:
            app.set_analysis_paused(True)
        return evidence(query)

    def evidence(query):
        if limit == 16:
            return [{'id': query, 'version': 1, 'sent_at': app._client.sent,
                     'text': f'{query}：不同的老师通知及补充时间。'}]
        return []

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    monkeypatch.setattr(app.workspace, 'search', search)
    paused = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert paused['analysis_paused'] and paused['batch_progress']['paused'] == 1
    assert len(calls) == pause_after

    restarted = WorkspaceService(app.data_root, client_factory=FakeWeChat,
                                 provider_factory=FakeProvider, preferences=app.preferences)
    try:
        restarted.connect(accounts[0]['path'])
        restarted._client.raw = [dict(row) for row in app._client.raw]
        monkeypatch.setattr(restarted.workspace, 'search', lambda account, query, **kw: evidence(query))
        assert restarted.analysis_paused()
        restarted.set_analysis_paused(False)
        held = restarted.resume_analysis()
        assert len(calls) == (6 if limit == 5 else limit)
        assert held['batch_progress']['held'] == 1 and not held['errors']
        assert not restarted.schedule()
    finally:
        restarted.close()


def test_other_chat_history_fills_free_lane_without_overtaking_own_recent_batch(service, monkeypatch):
    from threading import Event

    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    app.save_analysis_options(False, False, 2)
    chats = [{'wxid': f'{i}@chatroom', 'title': f'群{i}'} for i in (1, 2, 3)]
    app.workspace.begin_tracking(app._account, chats, 0)
    client = app._client
    raw = {}
    for i, chat in enumerate(chats, 1):
        fresh = client.message(i, '近期通知')
        old = dict(client.message(i + 3, '历史通知'), create_time=fresh['create_time'] - 14 * 86400)
        raw[chat['wxid']] = [old, fresh] if i < 3 else [old]
    slow_inflight, fast_history, slow_done = Event(), Event(), Event()
    slow_import_started = Event()

    def scan(chat, start, end):
        selected = [row for row in raw[chat] if start <= row['create_time'] < end]
        if chat == '3@chatroom' and selected:
            slow_import_started.set()
            assert fast_history.wait(5)
        if selected:
            yield selected

    monkeypatch.setattr(client, 'get_message_range', scan)

    def reply(provider, messages, tools, **options):
        groups = json.loads(messages[1]['content'])['messages']['groups']
        title = groups[0][1]
        historical = '历史通知' in str(groups)
        if title == '群1' and not historical:
            slow_inflight.set()
            assert fast_history.wait(5)
            slow_done.set()
        elif title == '群2' and historical:
            assert slow_inflight.wait(5) and slow_import_started.wait(5) and not slow_done.is_set()
            fast_history.set()
        elif title == '群1':
            assert slow_done.is_set()
        return {'content': '无日程'}, {'prompt_tokens': 4}, 'stop'

    monkeypatch.setattr(FakeProvider, 'complete', reply)
    result = app.refresh(force=False)
    assert not result['errors'] and result['batch_progress']['done'] == 5 and not result['pending_batches']
    assert fast_history.is_set() and slow_done.is_set()
    assert result['batch_progress']['recent'] == {'done': 2, 'total': 2}
    assert result['batch_progress']['historical'] == {'done': 3, 'total': 3}


def test_held_recent_batch_blocks_only_its_own_history(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    app.save_analysis_options(False, False, 2)
    chats = [{'wxid': f'{i}@chatroom', 'title': f'群{i}'} for i in (1, 2)]
    app.workspace.begin_tracking(app._account, chats, 0)
    client = app._client
    raw = {}
    for i, chat in enumerate(chats, 1):
        recent = client.message(i, '近期通知')
        old = client.message(i + 2, '历史通知')
        old['create_time'] = recent['create_time'] - 14 * 86400
        raw[chat['wxid']] = [old, recent]

    def scan(chat, start, end):
        yield [row for row in raw[chat] if start <= row['create_time'] < end]

    calls = []
    resume = False

    def reply(provider, messages, tools, **options):
        groups = json.loads(messages[1]['content'])['messages']['groups']
        work = (groups[0][1], '历史通知' in str(groups))
        calls.append(work)
        if work == ('群1', False) and resume:
            return {'tool_calls': [{'id': 'done', 'function': {
                'name': 'finish_analysis', 'arguments': '{}'}}]}, {}, 'tool_calls'
        if work == ('群1', False) and not resume:
            return {'tool_calls': [{'id': f'research-{len(calls)}', 'function': {
                'name': 'search_history', 'arguments': '{"query":"不存在的通知"}'}}]}, {}, 'tool_calls'
        return {'content': '无日程'}, {}, 'stop'

    monkeypatch.setattr(client, 'get_message_range', scan)
    monkeypatch.setattr(FakeProvider, 'complete', reply)
    first = app.refresh(force=False)
    counts = first['batch_progress']
    assert not first['errors'] and first['pending_batches'] == 2
    assert (counts['done'], counts['held'], counts['dependent']) == (2, 1, 1)
    assert counts['recent'] == counts['historical'] == {'done': 1, 'total': 2}
    assert calls.count(('群1', False)) == 6 and ('群1', True) not in calls
    assert ('群2', False) in calls and ('群2', True) in calls
    assert app.refresh(force=True)['batch_progress']['dependent'] == 1 and len(calls) == 8

    resume = True
    complete = app.resume_analysis(include_held=True)
    assert not complete['errors'] and complete['pending_batches'] == 0
    assert complete['batch_progress']['done'] == complete['batch_progress']['total'] == 4
    assert calls[8:] == [('群1', False), ('群1', True)]

def test_live_poll_queues_changed_tracking_tail_once_without_resetting_due(service, monkeypatch):
    app, _ = service
    client = app._client
    chat = 'a@chatroom'
    monkeypatch.setattr(client, 'get_sessions', lambda: [{
        'username': chat, 'last_timestamp': client.raw[-1]['create_time'],
        'summary': client.raw[-1]['message_content'],
    }])
    app.start_tracking([chat], {'mode': 'all'})
    original = app.workspace.tracking(app._account)[0]
    app.poll_live_sessions()
    old_batches = app.workspace.list_batches(app._account, limit=None)
    client.raw.append({**client.message(2, '补充通知'), 'create_time': int(time())})
    rows = app.poll_live_sessions()
    assert any(row['summary'] == '补充通知' for row in rows)
    new_batches = app.workspace.list_batches(app._account, limit=None)
    assert len(new_batches) == len(old_batches) + 1
    assert any(row['origin'] == 'incremental' and row['count'] == 1 for row in new_batches)
    assert app.poll_live_sessions() is None
    assert len(app.workspace.list_batches(app._account, limit=None)) == len(new_batches)
    assert app.workspace.tracking(app._account)[0]['next_due'] == original['next_due']

def test_session_sticker_uses_message_type_when_summary_is_empty(service):
    app, _ = service
    client = app._client
    rows = app._make_sessions(client, [
        {'username': 'sticker', 'last_msg_type': 47, 'summary': None},
        {'username': 'text', 'last_msg_type': 1, 'summary': '正常文字'},
    ])
    assert {row['id']: row['summary'] for row in rows} == {'sticker': '[表情包]', 'text': '正常文字'}

def test_recheck_reuses_analyzed_versions_without_adding_duplicates(service):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    app.set_analysis_paused(False)
    first = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert first['batch_progress']['done'] == 1
    original = app.workspace.tracking(app._account)[0]
    revised = app.recheck()
    assert not revised['errors']
    assert revised['batch_progress']['recheck'] == {'done': 1, 'total': 1}
    assert len(app.schedule()) == 1
    assert app.workspace.tracking(app._account)[0]['next_due'] == original['next_due']
    assert len(app.workspace.list_batches(app._account, status='done')) == 2


def test_reordered_pending_with_same_evidence_is_reused(service):
    app, _ = service
    account = app._account
    evidence = [{'id': 'notice-a', 'version': 1}]
    titles = ['几何与代数期末、公民素养、最小题集（接龙）',
              '几何与代数期末/公民素养/最小题集资料接龙',
              '期末复习资料接龙（几何与代数期末/公民素养/最小题集）']
    rows = [app.calendar.apply_ai(account, 'pending', {'title': title}, evidence) for title in titles]
    assert len({row['id'] for row in rows}) == 1
    assert len(app.calendar.pending(account)) == 1
    app.calendar.resolve(account, rows[0]['id'], 'ignore')
    assert app.calendar.apply_ai(account, 'pending', {'title': titles[1]}, evidence)['status'] == 'suppressed'


def test_user_preference_add_and_delete(service):
    app, _ = service
    account = app._account
    text = '我一般不订自愿购买的复习资料。'
    added = app.profile_workspace_action(account, 'memory', '', 'add', {'summary': text})
    assert app.calendar.memory.preferences(account) == [text]
    app.profile_workspace_action(account, 'memory', added['id'], 'delete')
    assert app.calendar.memory.preferences(account) == []

def test_recheck_can_autofill_only_a_first_person_profile_declaration(service):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    client = app._client
    client.raw.extend([
        client.message(2, '我目前就读于示例大学') | {'is_send': 1, 'sender_username': app._account},
        client.message(3, '我现在是研三'),
    ])
    app.start_tracking(['a@chatroom'], {'mode': 'all'})
    profile = app.profile()
    assert profile['organization'] == '示例大学' and profile['student_status'] == '是'
    assert 'education' not in profile

def test_recheck_estimate_matches_selected_source_and_uses_no_provider(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'model', 'key')
    app.start_tracking(['a@chatroom'], {'mode': 'all'})
    def unexpected(*args, **kwargs):
        raise AssertionError('Estimating must not call a provider.')
    monkeypatch.setattr(app, '_make_provider', unexpected)
    estimate = app.estimate_recheck(7)
    assert (estimate['batches'], estimate['messages']) == (1, 1)
    assert 0 < estimate['total_low'] <= estimate['total_high']
    assert not app.workspace.list_batches(app._account)
