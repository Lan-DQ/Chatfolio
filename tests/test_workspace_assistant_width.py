from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_service import WorkspaceService


def test_drag_assistant_keeps_pages_accessible_and_restores_width(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    layout_path = str(tmp_path / 'window.ini')
    monkeypatch.setattr('gui.desktop.QSettings', lambda *_: QSettings(layout_path, QSettings.Format.IniFormat))
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    try:
        window.show()
        window.assistant_launcher.click()
        app.processEvents()
        splitter = window.workspace_splitter
        handle = splitter.handle(2)
        assert handle.isVisible()
        previous = window.assistant_sidebar.width()
        middle = handle.rect().center()
        QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=middle)
        QTest.mouseMove(handle, middle - QPoint(180, 0))
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=middle)
        app.processEvents()
        wider = window.assistant_sidebar.width()
        assert wider >= previous + 150
        window.show_page(2)
        app.processEvents()
        assert window.assistant_sidebar.width() == wider
        work = splitter.widget(0)
        assert work.horizontalScrollBar().maximum() > 0
        window.close_assistant()
        window.open_assistant()
        app.processEvents()
        assert abs(window.assistant_sidebar.width() - wider) <= 2
    finally:
        window.close()
        app.processEvents()

    reopened = MainWindow(WorkspaceService(tmp_path), startup=False)
    try:
        reopened.show()
        reopened.open_assistant()
        app.processEvents()
        assert abs(reopened.assistant_sidebar.width() - wider) <= 2
        reopened.resize(1060, 700)
        app.processEvents()
        assert reopened.workspace_splitter.widget(0).width() >= 360
        assert reopened.assistant_sidebar.width() >= 300
    finally:
        reopened.close()
        app.processEvents()
