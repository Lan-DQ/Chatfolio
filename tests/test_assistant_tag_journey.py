"""Replay the tag conversation through the main window with isolated synthetic WeChat data."""
from threading import Event
from time import monotonic, time

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_service import WorkspaceService


def test_task_group_tag_is_visible_after_chat_switch_and_survives_reopen(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = WorkspaceService(tmp_path)
    account = 'qa-isolated-tag-account'
    service._account = account
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    first = 'course@chatroom'
    second = 'practice@chatroom'
    leisure = 'music@chatroom'
    previous = 'game@chatroom'
    manual = 'club@chatroom'
    capped = 'lab@chatroom'
    texts = {first: '请大家在周四前提交实验报告。', second: '今天辛苦大家了。', leisure: '请大家周末来听歌，一起聊聊喜欢的歌。'}
    names = {first: '课程群', second: '实习群', leisure: '兴趣群'}
    texts.update({previous: '请大家提交战绩截图。', manual: '今天放假。', capped: '请大家填写实验意向调查。'})
    names.update({previous: '游戏同好', manual: '动漫兴趣小组', capped: '实验室通知'})
    latest = int(time()) - 60
    gate = Event()
    gate.set()
    reading = Event()

    class SyntheticWeChat:
        source_dir = ''

        def get_sessions(self):
            return [{'username': key, 'nickname': name, 'last_timestamp': latest}
                    for key, name in names.items()]

        def get_display_names(self, keys):
            return {key: names.get(key, '群成员') for key in keys}

        def get_messages(self, wxid, limit):
            return [self.message(wxid)]

        def get_message_range(self, wxid, start, end):
            reading.set()
            assert gate.wait(5)
            yield [self.message(wxid)] if start <= latest < end else []

        def message(self, wxid):
            return {'local_id': 1, 'server_id': '100', 'create_time': latest, 'local_type': 1,
                    'message_content': texts[wxid], 'sender_username': 'member', 'shard_name': 'message_0.db'}

        def stop(self):
            pass

    service._client = SyntheticWeChat()
    service.set_tag([manual], '任务通知')
    for index in range(6):
        service.set_tag([capped], f'已有标签{index}')
    window = MainWindow(service, startup=False)
    window.connection = {'connected': True, 'account_id': account}

    def wait(done):
        deadline = monotonic() + 6
        while not done() and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(8)
        assert done()

    try:
        window.show()
        window.chats.reload()
        wait(lambda: len(window.chats.rows) == len(names))
        window.chats.open_session(second)
        window.open_assistant()
        panel = window.assistant_panel
        panel.prompt.setText('你看看哪些群聊之类的对我有实质性的信息，帮我包成一个标签')
        panel.send_button.click()
        wait(lambda: panel.turns and 'answer' in panel.turns[0] and not window.jobs)
        assert not panel.turns[0].get('interrupted')
        assert {row['id'] for row in service.sessions() if '任务通知' in row['tags']} == {first, manual, previous}
        assert '上限' in panel.turns[0]['answer']

        # A newly arrived assignment must become visible even when another assistant chat is active.
        texts[second] = '请同学们于明天中午前提交实习报告。'
        reading.clear()
        gate.clear()
        panel.prompt.setText('兴趣之类的不要，那种布置任务的群聊提炼出来，然后在软件内打包成一个标签')
        panel.send_button.click()
        wait(reading.is_set)
        panel.new_conversation.click()
        assert not panel.turns
        gate.set()
        wait(lambda: not window.jobs and '任务通知' in window.chats.chat_subtitle.text())
        assert window.chats.tag_buttons['任务通知'].isVisible()
        window.chats.tag_buttons['任务通知'].click()
        assert set(window.chats.model.selected) == {first, second, manual}
        assert not panel.turns
        panel.conversation_picker.setCurrentIndex(0)
        assert len(panel.turns) == 2 and panel.turns[-1]['action']['kind'] == 'tags_saved'
        assert '兴趣群' not in panel.turns[-1]['answer']
        assert '怎么查看带「任务通知」标签的会话' in panel.prompt.placeholderText() and panel.prompt.text() == ''
        reopened = WorkspaceService(tmp_path)
        try:
            reopened._account = account
            reopened._client = SyntheticWeChat()
            assert {row['id'] for row in reopened.sessions() if '任务通知' in row['tags']} == {first, second, manual}
        finally:
            reopened.close()
    finally:
        gate.set()
        wait(lambda: not window.jobs)
        window.close()
        app.processEvents()
