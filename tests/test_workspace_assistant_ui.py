import json
from time import monotonic, time

from PySide6.QtCore import QDate, Qt, QTimer, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from gui.desktop_calendar import EventDialog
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

    monkeypatch.setattr('gui.desktop_assistant.AssistantEngine', Engine)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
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
        panel = window.assistant_panel
        assert MANIFEST['id'] not in library.entries()
        assert panel.window() is window
        panel.prompt.setText('查一下学习群，什么时候截止？')
        panel.send_button.click()
        settle(app, lambda: '查看原文（1 条）' in panel.transcript.toPlainText())
        assert calls == [('查一下学习群，什么时候截止？', None, 14)]
        assert '<b>周五截止</b>' in panel.transcript.toPlainText()
        assert window.stacks.currentWidget() is window.calendar
        assert window.assistant_panel is panel

        assert source['text'] not in panel.transcript.toPlainText()
        assert '已读取近 14 天' not in panel.transcript.toPlainText()
        toggle = QUrl('assistant:evidence:0')
        panel.transcript.anchorClicked.emit(toggle)
        assert source['text'] in panel.transcript.toPlainText()
        assert '已读取近 14 天' in panel.transcript.toPlainText()
        panel.transcript.anchorClicked.emit(toggle)
        assert source['text'] not in panel.transcript.toPlainText()
        panel.transcript.anchorClicked.emit(toggle)
        panel.transcript.anchorClicked.emit(QUrl('assistant:source:0:0'))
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


def test_a_visible_chat_is_never_imported_and_explicit_reads_work_from_data_page(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    service._account = 'account-fixture'
    rows = [
        {'id': 'visible@chatroom', 'title': '无关闲聊群', 'category': 'group'},
        {'id': 'study@chatroom', 'title': '项目协调群', 'category': 'group'},
        {'id': 'notice@chatroom', 'title': '班委通知群', 'category': 'group'},
    ]
    looked_up, read, requests = [], [], []
    secret = '可见群内容应保持本地'
    bodies = {rows[0]['id']: secret, rows[1]['id']: '实验报告截止周五 18:00。',
              rows[2]['id']: '实验报告请按周五 18:00 的截止时间提交。'}

    class Source:
        def get_message_range(self, group, start, end):
            read.append(group)
            timestamp = int(time()) - 5
            if start <= timestamp < end:
                yield [{'local_id': 1, 'server_id': 'message-1', 'create_time': timestamp,
                        'local_type': 1, 'message_content': bodies[group], 'sender_username': 'fixture',
                        'shard_name': 'message_0.db'}]

        def stop(self):
            pass

    class Provider:
        def complete(self, messages, _tools):
            requests.append(messages)
            return {'content': '已回答。'}, {}, 'stop'

    def sessions():
        looked_up.append(True)
        return rows

    service._client = Source()
    monkeypatch.setattr(service, 'sessions', sessions)
    monkeypatch.setattr(service, 'preview', lambda *_: [])
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [
        {'provider': 'custom', 'model': 'fixture', 'base_url': 'https://fixture.invalid'}])
    monkeypatch.setattr(service, '_make_provider', lambda *_args, **_kwargs: Provider())
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.connection = {'connected': True, 'account_id': service._account}
        window.chats._load_sessions(service._account, rows)
        assert window.chats.open_session(rows[0]['id'])
        window.open_assistant()
        panel = window.assistant_panel

        def ask(text):
            before = len(panel.turns)
            panel.prompt.setText(text)
            panel.send_button.click()
            settle(app, lambda: len(panel.turns) == before + 1 and 'answer' in panel.turns[-1])
            return panel.turns[-1]

        assert 'Chatfolio' in ask('你是谁')['answer']
        assert not looked_up and not read and not requests

        window.show_page(1)
        result = ask('帮我从项目协调群和班委通知群提取实验报告的截止时间')
        assert set(read) == {rows[1]['id'], rows[2]['id']}
        assert window.stacks.currentWidget() is window.data_page
        assert {source['session_id'] for source in result['sources']} == {rows[1]['id'], rows[2]['id']}
        assert secret not in json.dumps(requests, ensure_ascii=False)
        assert len(requests) == 1

        earlier_reads = list(read)
        ask('给我讲个笑话')
        assert read == earlier_reads
        assert len(requests) == 2
        generic_request = json.dumps(requests[-1], ensure_ascii=False)
        assert '实验报告' not in generic_request and '已回答。' not in generic_request
    finally:
        window.close()
        settle(app, lambda: not window.jobs)


def test_ai_first_tour_stays_available_without_ai_and_resumes_after_asking(tmp_path):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    checks = []

    class Provider:
        def __init__(self, url, model, key):
            self.model, self.key = model, key

        def test(self):
            checks.append((self.model, self.key))
            return {'ok': True}

    service = WorkspaceService(tmp_path, provider_factory=Provider)
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.assistant_launcher.click()
        panel = window.assistant_panel
        assert panel.setup_button.isVisible()
        assert not panel.prompt.isEnabled()
        assert not panel._ask('打开数据页')
        assert not panel.turns and not checks

        window.show_onboarding()
        tour = window.onboarding
        assert tour.index == 0 and tour._target() is window.api_nav
        assert not tour.ask.isVisible()
        tour.next.click()
        assert tour.index == 1 and tour._target() is window.connect_badge
        tour.back.click()
        tour.action.click()
        settle(app, lambda: bool(window._settings_panels))
        settings = window._settings_panels[-1]
        assert settings.channels['ofm_standalone'].isChecked()
        settings.channels['deepseek'].click()
        settings.key.setText('fixture-key')
        settings.setup_lesson.next.click()
        settings.save.click()
        assert not service.assistant_ready()
        assert '请先点' in settings.status.text()
        settings.check.click()
        settle(app, lambda: 'api' not in window.jobs)
        assert checks == [('deepseek-flash', 'fixture-key')]
        assert not service.assistant_ready()
        settings.save.click()
        settle(app, settings.guide_finish.isVisible)
        assert window.stacks.currentWidget() is settings
        settings.guide_finish.click()
        assert tour.isVisible() and tour.ask.isVisible()
        assert tour.next.text() == '继续新手教程'
        tour.ask.click()
        assert not tour.isVisible() and window.assistant_panel is panel
        assert panel.prompt.isEnabled() and window.assistant_resume.isVisible()
        window.assistant_resume.click()
        assert tour.isVisible() and tour.index == 0
        assert not window.assistant_sidebar.isVisible()
        assert len(checks) == 1
    finally:
        window.close()
        app.processEvents()


def test_migrated_assistant_route_needs_one_probe_and_saved_key_change_invalidates_it(tmp_path):
    checks = []

    class Provider:
        def __init__(self, url, model, key):
            self.model, self.key = model, key

        def test(self):
            checks.append((self.model, self.key))
            return {'ok': self.key == 'working'}

    service = WorkspaceService(tmp_path, provider_factory=Provider)
    try:
        assert not service.verify_assistant_connection()
        service.save_api('https://api.deepseek.com', 'test-model', 'working')
        assert not service.assistant_ready()
        assert service.verify_assistant_connection()
        assert service.verify_assistant_connection()
        assert checks == [('test-model', 'working')]
        service.save_api('https://api.deepseek.com', 'test-model', 'changed')
        assert not service.verify_assistant_connection()
        assert checks[-1] == ('test-model', 'changed')
    finally:
        service.close()


def test_schedule_walkthrough_targets_real_form_and_acknowledges_only_saved_results(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [{'provider': 'fixture'}])
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel

        def ask():
            panel.prompt.setText('引导我一步步从0到日程的创建')
            panel.send_button.click()
            settle(app, lambda: panel.turns[-1].get('schedule_stage') == 'open')
            assert window.stacks.currentWidget() is window.calendar
            assert window.ui_guidance.overlay.target is window.calendar.new_event
            assert '第 1 / 5 步' in panel.transcript.toPlainText()

        ask()
        errors, observed = [], []

        def operate_form():
            dialog = app.activeModalWidget()
            try:
                assert isinstance(dialog, EventDialog)
                guide = dialog.event_guide
                assert guide.overlay.target is dialog.name
                assert '第 2 / 5 步' in guide.instruction.text()
                guide.next.click()
                assert guide.index == 0 and '先填一个标题' in guide.instruction.text()
                QTest.keyClick(dialog.name, Qt.Key.Key_Return)
                assert guide.index == 0 and '先填一个标题' in guide.overlay.caption.text()
                dialog.name.setText('研讨会')
                assert guide.index == 0
                QTest.keyClick(dialog.name, Qt.Key.Key_Return)
                settle(app, lambda: guide.index == 1)
                assert app.activeModalWidget() is dialog
                assert guide.overlay.target is dialog.day
                assert '第 3 / 5 步' in guide.instruction.text()
                date_input = dialog.day.lineEdit()
                date_input.setText('')
                QTest.keyClick(date_input, Qt.Key.Key_Return)
                assert guide.index == 1 and '日期无效' in guide.overlay.caption.text()
                dialog.day.setDate(QDate(2026, 12, 9))
                settle(app, lambda: guide.index == 2)
                assert guide.overlay.target is dialog.hour
                assert guide.overlay.bubble.isVisible()
                caption = guide.overlay.caption
                assert '输入四位数字，例如 0930' in caption.text()
                assert '留空按 Tab 或回车' in caption.text()
                assert caption.height() >= caption.heightForWidth(caption.width())
                QTest.keyClicks(dialog.hour, '2959')
                guide.next.click()
                assert guide.index == 2 and '时间不完整或无效' in guide.overlay.caption.text()
                dialog.hour.clear()
                QTest.keyClicks(dialog.hour, '0930')
                settle(app, lambda: guide.index == 3)
                assert guide.overlay.target is dialog.save_button
                assert '第 5 / 5 步' in guide.instruction.text()
                assert service.schedule() == []
                assert '已保存' not in panel.transcript.toPlainText()
                dialog.save_button.click()
                observed.append(dialog.values()['time'])
            except BaseException as error:
                errors.append(error)
                if dialog is not None:
                    dialog.reject()

        QTimer.singleShot(80, operate_form)
        window.calendar.new_event.click()
        assert not errors, errors
        assert observed == ['09:30']
        settle(app, lambda: panel.turns[-1].get('schedule_stage') == 'saved')
        assert '已保存「研讨会」到 2026-12-09 09:30' in panel.transcript.toPlainText()
        assert [row['title'] for row in service.schedule()] == ['研讨会']

        ask()
        def use_default_date_and_skip_the_optional_time():
            dialog = app.activeModalWidget()
            try:
                guide = dialog.event_guide
                original_date = dialog.day.date()
                QTest.keyClicks(dialog.name, 'Cancel this draft')
                QTest.keyClick(dialog.name, Qt.Key.Key_Tab)
                settle(app, lambda: guide.index == 1)
                QTest.keyClick(dialog.day, Qt.Key.Key_Return)
                settle(app, lambda: guide.index == 2)
                assert dialog.day.date() == original_date
                QTest.keyClick(dialog.hour, Qt.Key.Key_Tab)
                settle(app, lambda: guide.index == 3)
                assert dialog.hour.value() == ''
            except BaseException as error:
                errors.append(error)
            finally:
                dialog.reject()

        QTimer.singleShot(80, use_default_date_and_skip_the_optional_time)
        panel._open_link(QUrl('assistant:schedule:1'))
        settle(app, lambda: panel.turns[-1].get('schedule_stage') == 'cancelled')
        assert not errors, errors
        assert '本次没有创建事项' in panel.transcript.toPlainText()
        assert [row['title'] for row in service.schedule()] == ['研讨会']

        deadline = monotonic() + 2

        def cancel_direct_creation():
            dialog = app.activeModalWidget()
            if dialog is not None:
                observed.append(isinstance(dialog, EventDialog))
                dialog.reject()
            elif monotonic() < deadline:
                QTimer.singleShot(20, cancel_direct_creation)

        panel.prompt.setText('帮我添加一个日程')
        panel.send_button.click()
        QTimer.singleShot(80, cancel_direct_creation)
        settle(app, lambda: panel.turns[-1].get('schedule_stage') == 'cancelled')
        assert observed == ['09:30', True]
        assert [row['title'] for row in service.schedule()] == ['研讨会']

        ask()

        def disk_error(*args, **kwargs):
            raise OSError('模拟磁盘写入失败')

        monkeypatch.setattr(service, 'save_event', disk_error)

        def attempt_save():
            dialog = app.activeModalWidget()
            dialog.name.setText('失败的事项')
            dialog.save_button.click()

        QTimer.singleShot(80, attempt_save)
        window.calendar.new_event.click()
        settle(app, lambda: panel.turns[-1].get('schedule_stage') == 'failed')
        assert '保存失败 · 模拟磁盘写入失败' in panel.turns[-1]['note']
        assert '重新开始引导' in panel.transcript.toPlainText()
        assert [row['title'] for row in service.schedule()] == ['研讨会']
    finally:
        window.close()
        app.processEvents()
