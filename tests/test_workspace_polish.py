from datetime import date, datetime, timedelta
import json

from workspace_ai import Analyzer
from workspace_calendar import Calendar


class Source:
    def __init__(self, text, age=0):
        self.row = {'id': 'row', 'version': 1, 'text': text, 'title': '来源',
                    'sent_at': int((datetime.now() - timedelta(days=age)).timestamp())}

    def message(self, *_):
        return self.row


def test_proposal_asks_eligibility_and_reuses_confirmed_answer(tmp_path):
    calendar = Calendar(tmp_path / 'calendar.sqlite')
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    friday = (date.today() + timedelta(days=2)).isoformat()
    source = Source('仅限中共党员参加。日期见通知。')
    analyzer = Analyzer(source, calendar, 'account', None)
    request = {'fields': {'date': tomorrow, 'title': '组织会议'}, 'question': '要不要加入？',
               'evidence': [{'id': 'row', 'version': 1}],
               'candidates': [{'label': '改期方案', 'fields': {'date': friday}}]}
    row = analyzer._tool_call('propose_schedule', request, {('row', 1)}, {}, 'first')
    assert row['question'] == '你目前是中共党员吗？'
    assert row['profile_key'] == 'party_membership'
    assert row['fields']['date'] == tomorrow
    assert row['candidates'] == [{'label': '改期方案', 'date': friday}]
    calendar.save_profile('account', {'party_membership': '不是'})
    assert analyzer._tool_call('propose_schedule', request, {('row', 1)}, {}, 'second')['status'] == 'not_eligible'


def test_old_notice_requires_forward_evidence_for_proposal(tmp_path):
    calendar = Calendar(tmp_path / 'calendar.sqlite')
    future = (date.today() + timedelta(days=1)).isoformat()
    source = Source('明天截止，剩余场次待通知。', age=49)
    result = Analyzer(source, calendar, 'account', None)._tool_call(
        'propose_schedule', {'fields': {'title': '通知', 'date': future},
                             'evidence': [{'id': 'row', 'version': 1}]}, {('row', 1)}, {}, 'batch')
    assert result['status'] == 'outside_calendar'
    assert not calendar.pending('account')


def test_standard_tool_window_automatically_continues(tmp_path):
    class Provider:
        model = 'local'
        official = False
        calls = 0

        def complete(self, messages, tools, model=''):
            self.calls += 1
            if self.calls > 13:
                return {'content': '已完成'}, {}, 'stop'
            return {'content': '', 'tool_calls': [{
                'id': str(self.calls), 'type': 'function',
                'function': {'name': 'search_schedule', 'arguments': json.dumps({'query': str(self.calls)})}
            }]}, {}, 'tool_calls'

    provider = Provider()
    events = []
    calendar = Calendar(tmp_path / 'calendar.sqlite')
    calendar.search = lambda account, query, *_: [
        {'id': query, 'version': 1, 'title': f'核对事项 {query}', 'date': '2030-08-01'}
    ]
    analyzer = Analyzer(Source('日程'), calendar, 'account', provider)
    result = analyzer.run([[{'id': 'row', 'version': 1}]], 'batch', continuing=lambda: events.append('continue'))
    assert provider.calls == 14 and events == ['continue'] and result['analyzed'] == 1


def test_event_editor_keeps_time_separator_without_ime(monkeypatch):
    from datetime import date

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog

    from gui.desktop_calendar import EventDialog

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    dialog = EventDialog(None, None, date(2026, 11, 30))
    assert not dialog.hour.testAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)
    assert dialog.hour.displayText() == '__:__'
    assert dialog.values()['time'] == dialog.values()['end_time'] == ''

    dialog.name.setText('整理实验数据')
    QTest.keyClicks(dialog.hour, '0930')
    app.clipboard().setText('２４：００')
    dialog.end_hour.paste()
    assert dialog.values()['time'] == '09:30'
    assert dialog.values()['end_time'] == '24:00'

    dialog.end_hour.selectAll()
    QTest.keyClick(dialog.end_hour, Qt.Key.Key_Backspace)
    assert dialog.end_hour.displayText() == '__:__'
    assert dialog.values()['end_time'] == ''
    dialog._save()
    assert dialog.result() == QDialog.DialogCode.Accepted

    reopened = EventDialog(None, dialog.values(), date(2026, 11, 30))
    assert reopened.hour.displayText() == '09:30'
