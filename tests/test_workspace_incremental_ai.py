"""Run real ingestion/storage with a provider that records only what it receives."""
import json
from collections import Counter
from threading import Lock
from time import time

import pytest

import workspace_service
from workspace_ai import Analyzer
from workspace_data.workspace import REFRESH_INTERVAL
from test_workspace_desktop_flow import FakeProvider, service


def provider_rows(payload):
    packed = payload['messages']
    return [(room, dict(zip(packed['columns'], row))) for room, _, _, rows in packed['groups'] for row in rows]


@pytest.mark.parametrize('scenario', ['same_query', 'same_evidence', 'empty', 'finalize', 'new_evidence'])
def test_research_only_counts_new_evidence_and_compaction_retains_valid_refs(service, monkeypatch, scenario):
    app, _ = service
    app.save_api('https://example.test', 'fixture', 'key')
    calls = []
    retrieved = []

    def read_history(account, query='', **kwargs):
        retrieved.append(query)
        if scenario in {'same_query', 'empty', 'finalize'}:
            return []
        evidence_id = query if scenario == 'new_evidence' else 'same-source'
        return [{'id': evidence_id, 'version': 1, 'sent_at': app._client.sent,
                 'text': f'补充通知与原文 {evidence_id}'}]

    def research(_, messages, tools, **options):
        step = len(calls)
        calls.append(step)
        if scenario == 'finalize' and step == 5:
            assert 'search_history' not in {tool['function']['name'] for tool in tools}
            return {'tool_calls': [{'id': 'done', 'function': {
                'name': 'finish_analysis', 'arguments': '{}'}}]}, {}, 'tool_calls'
        if scenario == 'new_evidence' and step == 13:
            assert retrieved.count('first') == 2
            assert json.loads(messages[-1]['content'])[0]['id'] == 'first'
            return {'content': '已完成核实'}, {}, 'stop'
        query = 'first' if scenario == 'same_query' or step in (0, 12) else f'word-{step}'
        return {'tool_calls': [{'id': f'tool-{step}', 'function': {
            'name': 'search_history', 'arguments': json.dumps({'query': query})}}]}, {}, 'tool_calls'

    monkeypatch.setattr(app.workspace, 'search', read_history)
    monkeypatch.setattr(FakeProvider, 'complete', research)
    result = app.start_tracking(['a@chatroom'], {'mode': 'all'})
    assert not result['errors']
    if scenario == 'finalize':
        assert len(calls) == 6 and not result['pending_batches']
    elif scenario == 'new_evidence':
        assert len(calls) == 14 and not result['pending_batches']
    else:
        assert len(calls) == (7 if scenario == 'same_evidence' else 6)
        assert result['pending_batches'] == result['batch_progress']['held'] == 1
        if scenario == 'same_query':
            assert retrieved == ['first']


def test_automatic_manual_and_periodic_audit_submit_only_changes(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'fixture', 'key')
    client = app._client
    clock = [int(time())]
    monkeypatch.setattr(workspace_service, 'time', lambda: clock[0])
    rooms = ['a@chatroom', 'b@chatroom']

    def message(key, ts, label):
        return dict(client.message(key, label), create_time=ts)

    data = {room: [message(i, clock[0] - 10 * 86400, f'历史-{i}'),
                   message(10 + i, clock[0] - 90, f'近期-{i}')]
            for i, room in enumerate(rooms, 1)}
    scans, submitted = [], []
    lock = Lock()

    def scan(room, low, high):
        scans.append((room, low, high))
        rows = [row for row in data[room] if low <= row['create_time'] < high]
        if rows:
            yield rows

    def record(_, messages, tools, **options):
        assert len(messages) == 2
        with lock:
            submitted.extend((room, row['text'], row['version']) for room, row in
                             provider_rows(json.loads(messages[1]['content'])))
        return {'content': '已读完'}, {'prompt_tokens': 20}, 'stop'

    monkeypatch.setattr(client, 'get_message_range', scan)
    monkeypatch.setattr(FakeProvider, 'complete', record)
    first = app.start_tracking(rooms, {'mode': 'all'})
    assert not first['errors'] and first['analyzed'] == 4
    assert Counter(body for _, body, _ in submitted) == Counter(['历史-1', '近期-1', '历史-2', '近期-2'])

    scans.clear()
    submitted.clear()
    assert app.refresh(force=False)['analyzed'] == 0
    assert not scans and not submitted

    clock[0] += REFRESH_INTERVAL + 1
    for index, room in enumerate(rooms, 1):
        data[room].append(message(20 + index, clock[0] - 10, f'自动-{index}'))
    automatic = app.refresh(force=False)
    assert not automatic['errors'] and automatic['analyzed'] == 2
    assert {body for _, body, _ in submitted} == {'自动-1', '自动-2'}
    assert scans and all(low > data[room][0]['create_time'] for room, low, _ in scans)

    scans.clear()
    submitted.clear()
    clock[0] += 20
    for index, room in enumerate(rooms, 1):
        data[room].append(message(30 + index, clock[0] - 10, f'手动-{index}'))
    single = app.refresh([rooms[0]], force=True)
    assert not single['errors'] and single['analyzed'] == 1
    assert {room for room, _, _ in scans} == {rooms[0]}
    assert submitted == [(rooms[0], '手动-1', 1)]
    manual = app.refresh(force=True)
    assert not manual['errors'] and manual['analyzed'] == 1
    assert submitted == [(rooms[0], '手动-1', 1), (rooms[1], '手动-2', 1)]
    assert app.refresh(force=True)['analyzed'] == 0 and len(submitted) == 2

    scans.clear()
    submitted.clear()
    clock[0] += 8 * 86400
    data[rooms[0]][0]['message_content'] = '更正后的旧通知'
    audited = app.refresh(force=False)
    assert not audited['errors'] and audited['analyzed'] == 1
    assert any(low <= data[rooms[0]][0]['create_time'] for _, low, _ in scans)
    assert submitted == [(rooms[0], '更正后的旧通知', 2)]


def test_memory_first_scoped_history_and_duplicate_reads(service, monkeypatch):
    app, _ = service
    app.save_api('https://example.test', 'fixture', 'key')
    client = app._client
    room, other = 'a@chatroom', 'b@chatroom'
    rows = {room: [client.message(1, 'historyneedle original local evidence')],
            other: [client.message(2, 'historyneedle unrelated room')]}
    monkeypatch.setattr(client, 'get_message_range', lambda wxid, low, high: iter(
        [[item for item in rows[wxid] if low <= item['create_time'] < high]]))
    monkeypatch.setattr(FakeProvider, 'complete', lambda *_args, **_kwargs: (
        {'content': '已读完'}, {'prompt_tokens': 20}, 'stop'))
    assert not app.start_tracking([room, other], {'mode': 'all'})['errors']

    account = app._account
    original, = app.workspace.search(account, 'historyneedle', room)
    app.calendar.memory.save(account, {'kind': 'course_rule', 'title': '课程规则',
        'summary': 'coursekeyword only this memory is relevant', 'scope': '测试课程'},
        [{'id': original['id'], 'version': original['version'], 'quote': 'original'}])
    app.calendar.memory.save(account, {'kind': 'course_rule', 'title': '另一课程',
        'summary': 'unrelatedmemory must not be sent', 'scope': '另一课程'},
        [{'id': original['id'], 'version': original['version'], 'quote': 'original'}])

    clock = [int(time()) + 500]
    monkeypatch.setattr(workspace_service, 'time', lambda: clock[0])
    rows[room].append(dict(client.message(3, 'schedule update coursekeyword'), create_time=clock[0] - 2))
    memory_calls, history_calls, transcript = [], [], []
    memory_search, search = app.calendar.memory.search, app.workspace.search

    def memory(*args, **kwargs):
        memory_calls.append((args, kwargs))
        return memory_search(*args, **kwargs)

    def history(*args, **kwargs):
        history_calls.append((args, kwargs))
        return search(*args, **kwargs)

    monkeypatch.setattr(app.calendar.memory, 'search', memory)
    monkeypatch.setattr(app.workspace, 'search', history)

    def call(identifier, tool, arguments):
        return {'tool_calls': [{'id': identifier, 'function': {'name': tool, 'arguments': json.dumps(arguments)}}]}, {
            'prompt_tokens': 20}, 'tool_calls'

    def research(_, messages, tools, **options):
        transcript.append(messages[-1].get('content', ''))
        step = len(transcript)
        if step == 1:
            assert not history_calls and not memory_calls
            text = json.loads(messages[1]['content'])
            assert [row['text'] for _, row in provider_rows(text)] == ['schedule update coursekeyword']
            assert 'historyneedle' not in transcript[-1] and 'unrelatedmemory' not in transcript[-1]
            return call('memory1', 'search_memory', {'query': 'coursekeyword'})
        if step == 2:
            assert len(memory_calls) == 1 and not history_calls
            assert 'only this memory' in transcript[-1] and 'unrelatedmemory' not in transcript[-1]
            return call('history1', 'search_history', {'query': 'historyneedle'})
        if step == 3:
            assert len(history_calls) == 1 and history_calls[0][1]['wxid'] == room
            assert 'original local evidence' in transcript[-1] and 'unrelated room' not in transcript[-1]
            return call('history2', 'search_history', {'query': 'historyneedle'})
        assert len(history_calls) == 1
        assert json.loads(transcript[-1])['previous_tool_call_id'] == 'history1'
        return {'content': '已完成定向核实'}, {'completion_tokens': 4}, 'stop'

    monkeypatch.setattr(FakeProvider, 'complete', research)
    result = app.refresh([room], force=True)
    assert not result['errors'] and result['analyzed'] == 1
    assert len(transcript) == 4 and len(memory_calls) == len(history_calls) == 1
    analyzer = Analyzer(app.workspace, app.calendar, account, None)
    with pytest.raises(ValueError, match='关键词'):
        analyzer._tool_call('search_history', {}, set(), {}, 'batch')
    with pytest.raises(ValueError, match='关键词'):
        analyzer._tool_call('search_memory', {}, set(), {}, 'batch')
