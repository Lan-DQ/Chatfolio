from datetime import datetime

from chatfolio_assistant.engine import AssistantEngine
from workspace_assistant_tools import AssistantTools
from workspace_service import WorkspaceService


def test_calendar_check_reads_only_linked_messages_and_makes_no_edits(tmp_path, monkeypatch):
    service = WorkspaceService(tmp_path)
    service._account = 'account'
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service.calendar, 'search_pending', lambda *_a, **_kw: [])
    now = datetime(2026, 12, 1)

    def event(title, day, ref=None):
        return {'title': title, 'date': day, 'time': '09:30',
                'evidence': [{'id': ref, 'version': 1}] if ref else []}

    events = [event('分组面试', '2026-12-02', 'wrong-date'), event('课程报告', '2026-12-03', 'match'),
              event('自主阅读', '2026-12-05'), event('班会', '2026-12-04', 'changed')]
    monkeypatch.setattr(service.calendar, 'schedule', lambda account, start, end: events)
    read = []

    def local_message(account, key):
        assert account == 'account'
        read.append(key)
        return {'id': key, 'wxid': 'class@chatroom', 'title': '同学群', 'version': 2 if key == 'changed' else 1,
                'status': 'present', 'text': '定在12月3日09:30。', 'sent_at': now.timestamp()}

    monkeypatch.setattr(service.workspace, 'message', local_message)
    for name in ('answer', 'guide', 'messages'):
        monkeypatch.setattr(AssistantTools, name, lambda *_: (_ for _ in ()).throw(AssertionError('unexpected tool')))
    helper = AssistantEngine(service, clock=lambda: now)
    result = helper.ask('帮我核对一下日程对不对')
    assert result['calendar_verification'] and result['action'] is None
    assert '分组面试' in result['answer'] and '2026-12-02' in result['answer']
    assert '「自主阅读」没有关联原文' in result['answer'] and '「班会」的原消息已变更或不可读' in result['answer']
    assert '1 项的日期和所填时间能在原文中对应上' in result['answer']
    assert {row['id'] for row in result['sources']} == {'match', 'wrong-date'}
    assert sorted(read) == ['changed', 'match', 'wrong-date']
    assert not service.calendar.history('account')
