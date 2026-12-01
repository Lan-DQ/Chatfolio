"""Replay the connection-to-tracking request with real controller and Qt widgets."""

from time import monotonic

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication

from gui.desktop import MainWindow
from gui.desktop_assistant_workflow import OVERVIEW_STEPS
from gui.desktop_calendar import EventDialog
from workspace_service import WorkspaceService


def _wait(app, predicate):
    until = monotonic() + 5
    while not predicate() and monotonic() < until:
        app.processEvents()
        QTest.qWait(10)
    assert predicate()


def test_new_user_connects_and_tracks_through_guided_controls(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    account = {'id': 'fixture', 'label': '测试账号', 'path': str(tmp_path / 'wechat'), 'has_key': True}
    discovered = {'data_dir': str(tmp_path / 'wechat'), 'accounts': [account]}
    connected = {**discovered, 'connected': True, 'account': account, 'account_id': account['id']}
    sessions = [{'id': 'fixture@chatroom', 'title': '示例群', 'category': 'group'}]
    requests = []
    verification_attempts = []

    def verify(*_args):
        verification_attempts.append(True)
        if len(verification_attempts) == 1:
            raise ValueError('本机数据库暂时不可用')
        return connected

    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [{'provider': 'fixture'}])
    monkeypatch.setattr(service, 'discover', lambda _: discovered)
    monkeypatch.setattr(service, 'connect', verify)
    monkeypatch.setattr(service, 'sessions', lambda: sessions)
    window = MainWindow(service, startup=False)
    monkeypatch.setattr(window, 'auto_refresh', lambda: None)

    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel
        panel.prompt.setText('教我怎么连接微信，再追踪一个群')
        QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)
        _wait(app, lambda: window._connection_dialog is not None)
        workflow, connection = panel.feature_workflow, window._connection_dialog
        assert connection.setup_lesson.isVisible()
        _wait(app, connection.setup_lesson.bubble.isVisible)
        assert '先点「检测」' in connection.setup_lesson.detail.text()
        connection.reject()
        _wait(app, lambda: window._connection_dialog is None)
        assert workflow.index == 0 and not workflow.done
        assert '微信尚未连接' in workflow.detail.text()
        QTest.mouseClick(workflow.locate, Qt.MouseButton.LeftButton)
        _wait(app, lambda: window._connection_dialog is not None)
        connection = window._connection_dialog
        QTest.mouseClick(connection.detect, Qt.MouseButton.LeftButton)
        _wait(app, lambda: connection.accounts.count() == 1 and not connection.busy)
        assert connection.setup_lesson.isVisible()
        QTest.mouseClick(connection.connect, Qt.MouseButton.LeftButton)
        _wait(app, lambda: not connection.busy and '暂时不可用' in connection.state.text())
        assert workflow.index == 0 and connection.setup_lesson.bubble.isVisible()
        QTest.mouseClick(connection.connect, Qt.MouseButton.LeftButton)
        _wait(app, lambda: window._connection_dialog is None)
        assert window.account_id() == 'fixture'
        _wait(app, lambda: workflow.index == 1)
        assert workflow.isVisible()
        assert window.stacks.currentWidget() is window.data_page
        assert window.ui_guidance.overlay.target is window.data_page.tour_select

        QTest.mouseClick(workflow.next, Qt.MouseButton.LeftButton)
        assert '还没有选中' in workflow.detail.text()
        QTest.mouseClick(window.data_page.tour_select, Qt.MouseButton.LeftButton)
        _wait(app, lambda: window.chats.model.rowCount() == 1)
        assert window.ui_guidance.overlay.target is window.chats.session_list
        window.chats.search.setText('无匹配的群')
        _wait(app, lambda: '当前筛选下没有会话' in workflow.detail.text())
        assert workflow.tracking_index == 0
        assert window.ui_guidance.overlay.target is window.chats.search
        window.chats.search.clear()
        _wait(app, lambda: window.ui_guidance.overlay.target is window.chats.session_list)
        listing = window.chats.session_list
        rect = listing.visualRect(listing.model().index(0, 0))
        QTest.mouseClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left() + 12, rect.center().y()))
        assert window.selected_sessions() == ['fixture@chatroom']

        _wait(app, lambda: workflow.tracking_index == 1)
        assert window.ui_guidance.overlay.target is window.data_page.track_scope.mode
        QTest.mouseClick(workflow.next, Qt.MouseButton.LeftButton)
        assert '先选择首次读取范围' in workflow.detail.text()
        scope = window.data_page.track_scope
        scope.mode.showPopup()
        QTest.keyClick(scope.mode.popup, Qt.Key.Key_Down)
        QTest.keyClick(scope.mode.popup, Qt.Key.Key_Return)
        _wait(app, lambda: workflow.tracking_index == 2)
        assert window.ui_guidance.overlay.target is window.data_page.start_button
        scope.days.setValue(3)
        assert not requests

        def start(ids, scope):
            requests.append((ids, scope))
            if len(requests) == 1:
                raise ValueError('连接断开')
            return {}

        monkeypatch.setattr(window, 'analysis_call', lambda work, *args: work(*args))
        monkeypatch.setattr(service, 'start_tracking', start)
        QTest.mouseClick(window.data_page.start_button, Qt.MouseButton.LeftButton)
        assert '已提交追踪请求' in workflow.detail.text()
        _wait(app, lambda: '未完成' in workflow.detail.text())
        assert not workflow.done
        assert window.ui_guidance.overlay.target is window.data_page.start_button
        QTest.mouseClick(window.data_page.start_button, Qt.MouseButton.LeftButton)
        _wait(app, lambda: workflow.done)
        assert '追踪已开启' in workflow.detail.text()
        assert requests == [(['fixture@chatroom'], {'mode': 'days', 'days': 3})] * 2
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)


def test_open_schedule_moves_from_pending_to_month_without_a_confirmation(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [{'provider': 'fixture'}])
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.show_page(2)
        window.calendar._show(1)
        window.show_page(0)
        window.open_assistant()
        panel = window.assistant_panel
        panel.prompt.setText('你把日程打开')
        QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)
        _wait(app, lambda: window.stacks.currentWidget() is window.calendar)
        assert window.calendar.body.currentIndex() == 0
        assert '已打开「日程」' in panel.transcript.toPlainText()
        assert not app.activeModalWidget()
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)


def test_full_product_tour_replays_the_reported_prompt_and_leads_to_completion(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [{'provider': 'fixture'}])
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel

        def ask(text):
            panel.prompt.setText(text)
            QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)

        ask('我的意思是你来带我做新手教程，，跟着你做，，不是那个死的新手教程')
        _wait(app, lambda: panel.feature_workflow is not None)
        tour = panel.feature_workflow
        assert tour.heading.text() == '全程导览 · 第 1 / 10 步'
        assert tour.next.isVisible() and window.ui_guidance.overlay.target is window.api_nav
        assert window.ui_guidance.overlay.bubble.isVisible()
        assert '打开「AI 与接口」' in window.ui_guidance.overlay.caption.text()
        ask('然后呢')
        assert tour.index == 1
        QTest.mouseClick(tour.next, Qt.MouseButton.LeftButton)
        assert window.ui_guidance.overlay.target is window.chats.search
        QTest.mouseClick(tour.back, Qt.MouseButton.LeftButton)
        assert tour.index == 1

        QTest.mouseClick(panel.new_conversation, Qt.MouseButton.LeftButton)
        assert panel.feature_workflow is None
        panel.conversation_picker.setCurrentIndex(0)
        assert '继续全程导览' in panel.transcript.toPlainText()
        ask('继续导览')
        tour = panel.feature_workflow
        assert tour.index == 1
        for index in range(2, len(OVERVIEW_STEPS)):
            QTest.mouseClick(tour.next, Qt.MouseButton.LeftButton)
            expected = window.ui_guidance._target_widget(OVERVIEW_STEPS[index][1])
            assert tour.index == index and expected is not None
            assert window.ui_guidance.overlay.target is expected
        QTest.mouseClick(tour.next, Qt.MouseButton.LeftButton)
        assert '导览已完成' in panel.transcript.toPlainText()
        assert not tour.next.isVisible() and not window.ui_guidance.overlay.isVisible()
        assert not service.schedule()
        assert not window.selected_sessions()
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)


def test_overview_detects_completed_actions_without_a_next_click(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr('gui.desktop_plugins.refresh_index', lambda _: [])
    account = {'id': 'fixture', 'label': '示例账号', 'path': str(tmp_path / 'wechat'), 'has_key': True}
    discovered = {'data_dir': account['path'], 'accounts': [account]}
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [{'provider': 'fixture'}])
    monkeypatch.setattr(service, 'discover', lambda _: discovered)
    monkeypatch.setattr(service, 'connect', lambda *_: {**discovered, 'connected': True,
                                                       'account': account, 'account_id': account['id']})
    monkeypatch.setattr(service, 'sessions', lambda: [{'id': 'fixture@chatroom', 'title': '示例群', 'category': 'group'}])
    window = MainWindow(service, startup=False)
    monkeypatch.setattr(window, 'auto_refresh', lambda: None)
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel
        panel.prompt.setText('假装我第一次用，带我过一遍这个软件')
        panel.send_button.click()

        def at(index):
            _wait(app, lambda: panel.feature_workflow is not None and panel.feature_workflow.index == index)
            return panel.feature_workflow

        at(0)
        window.api_nav.click()
        tour = at(1)
        window.ui_guidance._target_widget('connection').click()
        dialog = window._connection_dialog
        assert dialog.setup_lesson.isVisible()
        assert '检测数据库' in dialog.setup_lesson.heading.text()
        dialog.reject()
        _wait(app, lambda: '微信尚未连接' in tour.detail.text())
        assert window.ui_guidance.overlay.target is window.ui_guidance._target_widget('connection')
        window.ui_guidance._target_widget('connection').click()
        dialog = window._connection_dialog
        QTest.qWait(520)
        assert tour.index == 1
        dialog.detect.click()
        _wait(app, lambda: dialog.accounts.count() == 1 and not dialog.busy)
        assert '确认微信账号' in dialog.setup_lesson.heading.text()
        assert tour.index == 1
        dialog.connect.click()

        tour = at(2)
        assert window.account_id() == 'fixture'
        assert '微信已连接' in panel.transcript.toPlainText()
        window.chats.search.setText('无匹配的群')
        QTest.keyClick(window.chats.search, Qt.Key.Key_Return)
        assert '没有匹配的会话' in tour.detail.text()
        assert window.ui_guidance.overlay.target is window.chats.search
        window.chats.search.setText('示例')
        QTest.qWait(520)
        assert tour.index == 2
        QTest.keyClick(window.chats.search, Qt.Key.Key_Return)
        at(3)
        window.data_page.tour_select.click()
        _wait(app, lambda: window.chats.model.rowCount() == 1)
        assert tour.index == 3
        assert window.ui_guidance.overlay.target is window.chats.session_list
        assert '勾选' in window.ui_guidance.overlay.caption.text()
        listing = window.chats.session_list
        rect = listing.visualRect(listing.model().index(0, 0))
        QTest.mouseClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left() + 12, rect.center().y()))
        tour = at(4)
        refresh_results = iter(({'errors': ['临时同步异常']}, {'coalesced': True},
                                {'analysis_paused': True, 'pending_batches': 2}, {}))
        monkeypatch.setattr(service, 'refresh', lambda *_args, **_kwargs: next(refresh_results))
        window.data_page.tour_refresh.click()
        assert '正在等待' in tour.detail.text()
        _wait(app, lambda: '刷新有异常' in tour.detail.text())
        assert tour.index == 4 and window.ui_guidance.overlay.target is window.data_page.tour_refresh
        window.data_page.tour_refresh.click()
        _wait(app, lambda: '有一轮刷新正在运行' in tour.detail.text())
        assert tour.index == 4
        window.data_page.tour_refresh.click()
        _wait(app, lambda: '仍有批次待分析' in tour.detail.text())
        assert tour.index == 4
        window.data_page.tour_refresh.click()
        at(5)
        form_state = []

        def check_and_cancel():
            dialog = app.activeModalWidget()
            if isinstance(dialog, EventDialog):
                if hasattr(dialog, 'event_guide'):
                    form_state.append((dialog.event_guide.overlay.target is dialog.name,
                                       dialog.event_guide.overlay.caption.text()))
                dialog.reject()

        QTimer.singleShot(60, check_and_cancel)
        window.calendar.new_event.click()
        assert form_state and form_state[0][0] and '填好标题' in form_state[0][1]
        assert tour.index == 5
        assert '本次没有创建事项' in tour.detail.text()
        assert window.ui_guidance.overlay.target is window.calendar.new_event
        day = window.calendar.day_cells[window.calendar.day]
        date_button = day.findChild(QAbstractButton, 'dateButton')
        assert date_button is not None
        date_button.click()
        at(6)
        window.calendar.tabs[1].click()
        at(7)
        window.profile_nav.click()
        at(8)
        window.ui_guidance._target_widget('tracking.usage').click()
        at(9)
        window.ui_guidance._target_widget('plugins').click()
        _wait(app, lambda: not tour.next.isVisible())
        assert '导览已完成' in panel.transcript.toPlainText()
        assert not service.schedule()
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)

def test_existing_selection_and_scope_resume_with_clickable_controls(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    rows = [{'id': 'fixture@chatroom', 'title': '已选群', 'category': 'group'}]
    monkeypatch.setattr(service, 'sessions', lambda: rows)
    window = MainWindow(service, startup=False)
    window.connection = {'connected': True, 'account_id': 'fixture'}
    from gui.desktop_assistant_workflow import show_workflow

    def click_at_displayed_position(control):
        point = control.mapToGlobal(control.rect().center())
        receiver = window.childAt(window.mapFromGlobal(point))
        assert receiver is control or control.isAncestorOf(receiver)
        QTest.mouseClick(receiver, Qt.MouseButton.LeftButton, pos=receiver.mapFromGlobal(point))

    try:
        window.show()
        window.chats.reload()
        _wait(app, lambda: window.chats.model.rowCount() == 1)
        listing = window.chats.session_list
        rect = listing.visualRect(listing.model().index(0, 0))
        QTest.mouseClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left()+12, rect.center().y()))
        window.open_assistant()
        panel = window.assistant_panel
        action = {'kind': 'guided_workflow', 'workflow': 'track'}
        turn = {'prompt': '我选好了，接着带我', 'answer': ''}
        show_workflow(panel, action, turn)
        workflow = panel.feature_workflow
        _wait(app, lambda: turn.get('tracking_stage') == 'scope' and window.data_page.track_scope.mode.isVisible())
        window.show_page(2)
        click_at_displayed_position(workflow.locate)
        _wait(app, lambda: window.stacks.currentWidget() is window.data_page)
        mode = window.data_page.track_scope.mode
        click_at_displayed_position(mode)
        _wait(app, mode.popup.isVisible)
        QTest.keyClick(mode.popup, Qt.Key.Key_Down)
        QTest.keyClick(mode.popup, Qt.Key.Key_Return)
        _wait(app, lambda: turn['tracking_stage'] == 'start')
        continued = {'prompt': '引导一下啊', 'answer': ''}
        show_workflow(panel, action, continued)
        assert panel.feature_workflow is workflow
        assert continued['tracking_stage'] == 'start'
        runs = []
        monkeypatch.setattr(window, 'analysis_call', lambda work, *args: work(*args))
        monkeypatch.setattr(service, 'start_tracking', lambda ids, scope: runs.append((ids, scope)) or {})
        click_at_displayed_position(window.data_page.start_button)
        _wait(app, lambda: continued['tracking_stage'] == 'done')
        assert runs == [(['fixture@chatroom'], {'mode':'days', 'days':30})]
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)


def test_open_connection_guide_while_connection_page_is_already_open(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.open_assistant()
        window.show_connection()
        dialog = window._connection_dialog
        assert dialog.setup_lesson is None
        from gui.desktop_assistant_workflow import show_workflow
        panel = window.assistant_panel
        show_workflow(panel, {'kind': 'guided_workflow', 'workflow':'connect'}, {})
        workflow = panel.feature_workflow
        _wait(app, lambda: dialog.setup_lesson is not None and dialog.setup_lesson.bubble.isVisible())
        click = workflow.locate
        receiver = window.childAt(click.mapTo(window, click.rect().center()))
        assert receiver is click or click.isAncestorOf(receiver)
        QTest.mouseClick(receiver, Qt.MouseButton.LeftButton)
        assert window._connection_dialog is dialog and window._connection_listeners.count(workflow.connection_closed) == 1
        dialog.reject()
        _wait(app, lambda: window._connection_dialog is None and '已关闭' in workflow.detail.text())
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)
