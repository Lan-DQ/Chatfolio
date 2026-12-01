"""Replay the user's conversation, clicking the widget under each visible target."""
from time import monotonic

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_service import WorkspaceService


def test_tracking_conversation_with_real_clicks_and_a_failed_start(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    service._account = 'training'
    sessions = [{'id': 'lab@chatroom', 'title': '实验小组', 'category': 'group'}]
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'sessions', lambda: sessions)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [])
    window = MainWindow(service, startup=False)
    window.connection = {'connected': True, 'account_id': 'training'}
    starts = []

    def start(ids, scope):
        starts.append((list(ids), dict(scope)))
        if len(starts) == 1:
            raise ValueError('测试连接中断')
        return {}

    monkeypatch.setattr(window, 'analysis_call', lambda work, *args: work(*args))
    monkeypatch.setattr(service, 'start_tracking', start)

    def wait(condition):
        end = monotonic() + 4
        while not condition() and monotonic() < end:
            app.processEvents()
            QTest.qWait(10)
        assert condition()

    def click(widget, pos=None):
        app.processEvents()
        assert widget.isVisible() and widget.isEnabled(), widget
        global_pos = widget.mapToGlobal(pos if pos is not None else widget.rect().center())
        receiver = app.widgetAt(global_pos) or window.childAt(window.mapFromGlobal(global_pos))
        assert receiver is not None and (receiver is widget or widget.isAncestorOf(receiver)), (widget, receiver)
        QTest.mouseClick(receiver, Qt.MouseButton.LeftButton, pos=receiver.mapFromGlobal(global_pos))

    try:
        window.resize(1320, 840)
        window.show()
        window.chats.reload()
        wait(lambda: window.chats.model.rowCount() == 1)
        window.open_assistant()
        panel = window.assistant_panel

        def ask(prompt):
            panel.prompt.setText(prompt)
            click(panel.send_button)
            wait(lambda: not panel.prompt.text() and not window.jobs and panel._conversation.pending is None)
            transcript = panel.transcript.toPlainText()
            assert prompt in transcript
            assert '你想让我引导哪个功能' not in transcript

        ask('？如我没成功链接数据库，，该怎么链接')
        ask('微信怎么连接')
        ask('追踪功能怎么用')
        ask('哪里勾选会话，，不到啊')
        flow = panel.feature_workflow
        assert flow is not None and not flow.done
        if window.stacks.currentWidget() is window.data_page:
            click(window.data_page.tour_select)
        assert window.stacks.currentWidget() is window.chats, (flow.detail.text(), panel.turns[-1], window.stacks.currentWidget().windowTitle())
        wait(lambda: window.chats.model.rowCount() == 1)
        ask('然后呢')
        if window.stacks.currentWidget() is window.data_page:
            click(window.data_page.tour_select)
        listing = window.chats.session_list
        rect = listing.visualRect(listing.model().index(0, 0))
        click(listing.viewport(), QPoint(rect.left() + 12, rect.center().y()))
        wait(lambda: flow.tracking_index == 1)
        for prompt in ('我选好了', '引导一下', '就上面说的全过程', '引导一下啊'):
            ask(prompt)
            assert panel.feature_workflow is flow and flow.tracking_index == 1
            assert window.ui_guidance.overlay.target is window.data_page.track_scope.mode
            assert starts == []
        replies = [turn['answer'] for turn in panel.turns[-4:]]
        assert len(set(replies)) == 4, replies
        assert '三步' in replies[2] and '下拉框' in replies[3]
        scope = window.data_page.track_scope
        click(scope.mode)
        QTest.keyClick(scope.mode.popup, Qt.Key.Key_Down)
        QTest.keyClick(scope.mode.popup, Qt.Key.Key_Return)
        wait(lambda: flow.tracking_index == 2)
        ask('我卡在哪一步')
        click(window.data_page.start_button)
        wait(lambda: len(starts) == 1 and not window.jobs)
        assert '未完成' in flow.detail.text()
        ask('点了没反应')
        click(window.data_page.start_button)
        wait(lambda: flow.done)
        assert len(starts) == 2 and starts[0] == starts[1]
        ask('打开月历')
        assert window.stacks.currentWidget() is window.calendar
        assert panel.feature_workflow is None
    finally:
        window.close()
        app.processEvents()
