"""Drive the native plugin installation buttons and verify the guide's feedback."""

import json
from threading import Event
from time import monotonic
from zipfile import ZipFile

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from gui.desktop import MainWindow
from gui.desktop_ai_guidance import GuideOverlay
from workspace_plugins import CATALOG, MANIFEST
from workspace_service import WorkspaceService


def _wait(app, predicate):
    deadline = monotonic() + 3
    while not predicate() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)
    assert predicate()


def test_catalog_guide_follows_real_refresh_search_download_failure_and_retry(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    manifest = {**CATALOG[0], 'id': 'example.catalog-tool', 'name': '目录测试工具'}
    record = {'manifest': manifest}
    catalog_attempts = []
    install_attempts = []

    def refresh_index(_):
        catalog_attempts.append(True)
        if len(catalog_attempts) == 1:
            raise ValueError('目录暂时不可用')
        return {manifest['id']: record}

    def download_plugin(_, requested):
        install_attempts.append(requested)
        if len(install_attempts) == 1:
            raise ValueError('下载暂时不可用')
        return manifest

    monkeypatch.setattr('gui.desktop_plugins.refresh_index', refresh_index)
    monkeypatch.setattr('gui.desktop_plugins.download_plugin', download_plugin)
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    reports = []
    try:
        window.show()
        panel = window.show_plugins()
        panel.start_install_guide('choose', lambda *report: reports.append(report))
        _wait(app, lambda: panel.install_guide.bubble.isVisible())
        guide = panel.install_guide
        assert guide.ring.targets == (panel.tabs[0], panel.import_button)
        assert '选择安装方式' in reports[-1][0]
        assert not install_attempts and not panel.library.entries()

        QTest.mouseClick(panel.tabs[0], Qt.MouseButton.LeftButton)
        _wait(app, lambda: '目录刷新失败' in reports[-1][0])
        assert guide.ring.targets[0] is panel.reload_button
        QTest.mouseClick(panel.reload_button, Qt.MouseButton.LeftButton)
        _wait(app, lambda: '搜索插件' in reports[-1][0])
        assert guide.ring.targets[0] is panel.search

        panel.search.setFocus()
        QTest.keyClicks(panel.search, 'absent')
        _wait(app, lambda: '没有匹配' in reports[-1][0])
        assert guide.ring.targets[0] is panel.search
        QTest.keyClick(panel.search, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(panel.search, 'catalog-tool')
        _wait(app, lambda: '找到可安装的插件' in reports[-1][0])
        assert guide.ring.targets[0].text() == '安装'
        assert guide.bubble.isVisible()
        assert not install_attempts and not panel.library.entries()

        QTest.mouseClick(guide.ring.targets[0], Qt.MouseButton.LeftButton)
        assert '正在下载并校验' in reports[-1][0]
        _wait(app, lambda: '操作未完成' in reports[-1][0])
        assert not panel.library.entries()
        assert guide.ring.targets[0].text() == '安装'
        QTest.mouseClick(guide.ring.targets[0], Qt.MouseButton.LeftButton)
        _wait(app, lambda: '插件安装完成' in reports[-1][0])
        assert panel.pages.currentIndex() == 1
        assert guide.ring.targets[0] is panel.tabs[1]
        assert panel.library.entries()[manifest['id']]['enabled']
        assert install_attempts == [record, record]
        report_count = len(reports)
        panel.stop_install_guide()
        panel.tabs[0].click()
        app.processEvents()
        assert len(reports) == report_count and not guide.bubble.isVisible()
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)


def test_file_install_requires_confirmation_and_preserves_retry_after_cancel(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    manifest = {**CATALOG[0], 'id': 'example.zip-tool', 'name': '离线插件示例'}
    valid = tmp_path / 'plugin.zip'
    with ZipFile(valid, 'w') as archive:
        archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False))
    invalid = tmp_path / 'invalid.zip'
    invalid.write_bytes(b'invalid zip')
    selected_files = iter(('', str(invalid), str(valid), str(valid)))
    monkeypatch.setattr('gui.desktop_plugins.refresh_index', lambda _: {})
    monkeypatch.setattr('gui.desktop_plugins.QFileDialog.getOpenFileName', lambda *_: (next(selected_files), ''))
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    reports = []
    try:
        window.show()
        panel = window.show_plugins()
        panel.start_install_guide('file', lambda *report: reports.append(report))
        guide = panel.install_guide
        _wait(app, lambda: guide.bubble.isVisible())
        assert guide.ring.targets == (panel.import_button,)
        assert 'ZIP 文件安装' in reports[-1][0]

        QTest.mouseClick(panel.import_button, Qt.MouseButton.LeftButton)
        assert '没有选择文件' in reports[-1][0]
        QTest.mouseClick(panel.import_button, Qt.MouseButton.LeftButton)
        assert '无法读取' in reports[-1][0]
        assert not panel.library.entries()

        confirmations = []

        def answer(choice):
            modal = app.activeModalWidget()
            if not isinstance(modal, QMessageBox):
                return
            overlay = modal.findChild(GuideOverlay)
            confirmations.append((modal.text(), modal.informativeText(), reports[-1][0], panel.library.entries(),
                                  overlay.target is modal.button(QMessageBox.StandardButton.Yes)))
            QTest.mouseClick(modal.button(choice), Qt.MouseButton.LeftButton)

        QTimer.singleShot(50, lambda: answer(QMessageBox.StandardButton.No))
        QTest.mouseClick(panel.import_button, Qt.MouseButton.LeftButton)
        assert '已取消安装' in reports[-1][0] and not panel.library.entries()
        QTimer.singleShot(50, lambda: answer(QMessageBox.StandardButton.Yes))
        QTest.mouseClick(panel.import_button, Qt.MouseButton.LeftButton)
        assert len(confirmations) == 2
        for text, details, step, installed, targeted in confirmations:
            assert '离线插件示例' in text and '发布者：Chatfolio' in details
            assert '确认安装信息' in step and not installed and targeted
        assert '插件安装完成' in reports[-1][0]
        assert panel.pages.currentIndex() == 1
        assert panel.library.entries()[manifest['id']]['enabled']
    finally:
        window.close()
        _wait(app, lambda: not window.jobs)


def test_closing_plugin_panel_during_download_reports_that_install_will_not_complete(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    manifest = {**CATALOG[0], 'id': 'example.close-tool', 'name': '关闭页面测试工具'}
    record = {'manifest': manifest}
    release_download = Event()

    def download_plugin(*_):
        release_download.wait(3)
        return manifest

    monkeypatch.setattr('gui.desktop_plugins.refresh_index', lambda _: {manifest['id']: record})
    monkeypatch.setattr('gui.desktop_plugins.download_plugin', download_plugin)
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    reports = []
    try:
        window.show()
        panel = window.show_plugins()
        library = panel.library
        panel.start_install_guide('catalog', lambda *report: reports.append(report))
        panel.search.setText('close-tool')
        _wait(app, lambda: '找到可安装的插件' in reports[-1][0])
        QTest.mouseClick(panel.install_guide.ring.targets[0], Qt.MouseButton.LeftButton)
        assert '正在下载并校验' in reports[-1][0]
        panel.reject()
        assert '关闭后不会安装' in reports[-1][1]
        release_download.set()
        _wait(app, lambda: 'plugin-download' not in window.jobs)
        assert not library.entries()
    finally:
        release_download.set()
        window.close()
        _wait(app, lambda: not window.jobs)
