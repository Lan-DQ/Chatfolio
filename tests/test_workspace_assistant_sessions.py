from threading import Event
from time import monotonic

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from chatfolio_assistant.conversations import read_conversations
from gui.desktop import MainWindow
from workspace_service import WorkspaceService


def _wait(app, predicate):
    deadline = monotonic() + 4
    while not predicate() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)
    assert predicate()


def test_streaming_conversations_keep_drafts_context_and_background_actions_separate(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = WorkspaceService(tmp_path)
    output = Event()
    finish = Event()
    calls = {}

    class Engine:
        def __init__(self, _):
            pass

        def ask(self, text, *, history, session_id, on_stream, **_):
            calls[text] = (history, session_id)
            if text == '第一个问题':
                on_stream('thinking', 'private reasoning never shown')
                assert output.wait(4)
                on_stream('output', '甲乙丙')
                assert finish.wait(4)
                return {'answer': '甲乙丙丁', 'session_id': 'group-a@chatroom',
                        'action': {'kind': 'open_page', 'page': 'calendar'}}
            return {'answer': '第二个会话的回复'}

    monkeypatch.setattr('gui.desktop_assistant.AssistantEngine', Engine)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    window = MainWindow(service, startup=False)
    window.connection = {'connected': False, 'account_id': 'first-account'}
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel
        panel.prompt.setText('第一个问题')
        panel.send_button.click()
        _wait(app, lambda: '思考中' in panel.status.text())
        assert 'private reasoning' not in panel.transcript.toPlainText()
        output.set()
        _wait(app, lambda: '甲' in panel.transcript.toPlainText())
        assert '甲乙丙丁' not in panel.transcript.toPlainText() and not finish.is_set()
        assert '正在输出' in panel.status.text()

        panel.prompt.setText('第一草稿')
        panel.days.setCurrentIndex(2)
        panel.new_conversation.click()
        assert panel.conversation_picker.count() == 2 and panel.prompt.text() == ''
        assert '第一个问题' not in panel.transcript.toPlainText()
        panel.prompt.setText('第二个问题')
        panel.send_button.click()
        _wait(app, lambda: '第二个会话的回复' in panel.transcript.toPlainText())
        assert calls['第二个问题'] == ((), None)
        finish.set()
        _wait(app, lambda: not window.jobs)
        assert window.stacks.currentWidget() is window.chats

        panel.conversation_picker.setCurrentIndex(0)
        assert panel.prompt.text() == '第一草稿' and panel.days.currentData() == 30
        assert '甲乙丙丁' in panel.transcript.toPlainText()
        assert '继续此操作' in panel.transcript.toPlainText()
        assert '第二个会话的回复' not in panel.transcript.toPlainText()
        records, active = read_conversations(tmp_path, 'first-account')
        assert active == records[0]['id']
        assert records[0]['turns'][0]['answer'] == '甲乙丙丁'
        assert records[0]['turns'][0]['session_id'] == 'group-a@chatroom'
        assert 'action' not in records[0]['turns'][0]
        assert records[1]['turns'][0]['answer'] == '第二个会话的回复'

        window.apply_connection({'connected': False, 'account_id': 'second-account'})
        assert panel.conversation_picker.count() == 1 and not panel.turns
        assert '第一个问题' not in panel.transcript.toPlainText()
        window.apply_connection({'connected': False, 'account_id': 'first-account'})
        assert panel.conversation_picker.count() == 2
        assert '甲乙丙丁' in panel.transcript.toPlainText()
        assert '继续此操作' not in panel.transcript.toPlainText()
    finally:
        output.set()
        finish.set()
        window.close()
        _wait(app, lambda: not window.jobs)


def test_whole_json_provider_still_outputs_gradually(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)

    class Engine:
        def __init__(self, _):
            pass

        def ask(self, text, *, on_stream, **_):
            on_stream('waiting', '')
            return {'answer': '一二三四五六七八九十'}

    monkeypatch.setattr('gui.desktop_assistant.AssistantEngine', Engine)
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel
        panel.prompt.setText('回复给我')
        panel.send_button.click()
        _wait(app, lambda: '一' in panel.transcript.toPlainText())
        assert '一二三四五六七八九十' not in panel.transcript.toPlainText()
        assert '正在输出' in panel.status.text()
        _wait(app, lambda: bool(panel.turns[-1].get('answer')))
        assert '一二三四五六七八九十' in panel.transcript.toPlainText()
        assert panel.send_button.isEnabled()
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)
