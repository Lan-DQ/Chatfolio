"""Exercise the suggestion the user sees throughout a live tracking lesson."""
from time import monotonic

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from gui.desktop import MainWindow
from gui.desktop_assistant_prompt import AssistantPrompt, TRACKING_QUESTIONS
from workspace_service import WorkspaceService


def test_full_tracking_lesson_updates_tab_after_real_clicks(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'analysis_routes', lambda: [{'provider': 'fixture'}])
    monkeypatch.setattr(service, 'sessions', lambda: [{'id': 'a@chatroom', 'title': '群 A', 'category': 'group'}])
    window = MainWindow(service, startup=False)
    window.connection = {'connected': True, 'account_id': 'fixture'}
    service._account = 'fixture'

    def wait(done):
        until = monotonic() + 5
        while not done() and monotonic() < until:
            app.processEvents()
            QTest.qWait(8)
        assert done()

    try:
        window.show()
        window.chats.reload()
        wait(lambda: window.chats.model.rowCount() > 0)
        window.open_assistant()
        panel = window.assistant_panel
        field = panel.prompt
        field.setText('教我怎么追踪一个群聊')
        QTest.keyClick(field, Qt.Key_Return)
        wait(lambda: panel.feature_workflow is not None and not window.jobs)
        workflow = panel.feature_workflow
        for step, expected in enumerate(TRACKING_QUESTIONS):
            wait(lambda: len(panel.turns) and expected in (field.placeholderText() + field.overflow.text())
                 and workflow.tracking_index == step)
            field.setFocus()
            QTest.keyClick(field, Qt.Key_Tab)
            assert field.text() == expected
            QTest.keyClick(field, Qt.Key_Return)
            assert field.text() == '' and workflow.tracking_index == step
            assert expected in panel.transcript.toPlainText()
            if step == 0:
                QTest.mouseClick(window.data_page.tour_select, Qt.LeftButton)
                wait(lambda: window.chats.model.rowCount() > 0)
                view = window.chats.session_list
                rect = view.visualRect(view.model().index(0, 0))
                QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=QPoint(rect.left() + 12, rect.center().y()))
            elif step == 1:
                mode = window.data_page.track_scope.mode
                mode.showPopup()
                QTest.keyClick(mode.popup, Qt.Key_Down)
                QTest.keyClick(mode.popup, Qt.Key_Return)
        assert not workflow.done and not service.workspace.tracking('fixture')
    finally:
        window.close()
        wait(lambda: not window.jobs)


def test_long_hint_wraps_without_overwriting_user_draft():
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    layout = QVBoxLayout(host)
    field = AssistantPrompt()
    preview = field.create_overflow_hint()
    layout.addWidget(preview)
    layout.addWidget(field)
    host.setFixedWidth(155)
    host.show()
    app.processEvents()
    question = '帮我看看当前追踪群聊的首次读取范围是从哪天开始的'
    field.set_suggestion(question)
    assert preview.isVisible() and preview.text() == question
    assert 'Tab' in field.placeholderText()
    assert preview.heightForWidth(preview.width()) > preview.fontMetrics().height()
    QTest.keyClick(field, Qt.Key_Tab)
    assert not preview.isVisible() and field.text() == question
    field.clear()
    field.setText('写到一半')
    assert not preview.isVisible()
    QTest.keyClick(field, Qt.Key_Tab)
    assert field.text() == '写到一半'
    host.close()
