from copy import deepcopy
from time import monotonic

from PySide6.QtCore import QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_plugins import PluginLibrary
from workspace_service import WorkspaceService


MANIFEST = dict(schema=3, id='chatfolio.group-assistant', name='群聊助手', version='1.0.0',
                publisher='Chatfolio', description='在右侧问群聊和日程。', host_api=1,
                min_app_version='4.0.0', view='group-assistant', pages=['chats', 'data', 'calendar'])


def settle(app, predicate):
    deadline = monotonic() + 5
    while not predicate() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert predicate()


def test_assistant_dock_jumps_to_exact_source_and_clears_on_account_switch(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    source = {'id': 'original-id', 'version': 2, 'wxid': 'study@chatroom',
              'session_id': 'study@chatroom', 'title': '学习群', 'time': '昨天',
              'text': '原始通知，周五截止', 'timestamp': 1710000000}
    calls = []

    class Engine:
        def __init__(self, _):
            pass

        def ask(self, prompt, **kwargs):
            calls.append((prompt, kwargs['session_id'], kwargs['days']))
            kwargs['progress']('正在找消息')
            return {'answer': '<b>周五截止</b>', 'coverage': '已读取近 14 天', 'sources': [dict(source)],
                    'action': {'kind': 'open_page', 'page': 'calendar'}}

    monkeypatch.setattr('gui.desktop.bundled_assistant', lambda: (deepcopy(MANIFEST), Engine))
    monkeypatch.setattr(service, 'preview', lambda *args: [])
    monkeypatch.setattr(service.workspace, 'message', lambda account, identifier, version: (
        source if (account, identifier, version) == ('account-a', 'original-id', 2) else None))
    monkeypatch.setattr(service.workspace, 'context', lambda *args, **kwargs: [dict(source, text='后续版本')])
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.connection = {'connected': True, 'account_id': 'account-a'}
        window.chats._load_sessions('account-a', [{'id': 'study@chatroom', 'title': '学习群', 'category': 'group'}])
        library = PluginLibrary(tmp_path)
        assert MANIFEST['id'] not in library.entries()
        window.assistant_launcher.click()
        panel = window.plugin_host.views.currentWidget()
        assert library.entries()[MANIFEST['id']]['enabled']
        assert panel.window() is window
        panel.prompt.setText('什么时候截止？')
        panel.send_button.click()
        settle(app, lambda: '已读取近 14 天' in panel.transcript.toPlainText())
        assert calls == [('什么时候截止？', 'study@chatroom', 14)]
        assert '<b>周五截止</b>' in panel.transcript.toPlainText()
        assert window.stacks.currentWidget() is window.calendar
        assert window.plugin_host.views.currentWidget() is panel

        panel._open_link(QUrl('assistant:source:0:0'))
        settle(app, lambda: window.chats.preview_reference == 'original-id')
        assert window.stacks.currentWidget() is window.chats
        assert '原始通知，周五截止' in window.chats.messages.toPlainText()
        assert '后续版本' not in window.chats.messages.toPlainText()

        window.apply_connection({'connected': False, 'account_id': 'account-b'})
        assert not panel.turns
        assert '周五截止' not in panel.transcript.toPlainText()
        settle(app, lambda: not window.jobs)
    finally:
        window.close()
        app.processEvents()
