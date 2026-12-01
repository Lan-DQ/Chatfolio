from copy import deepcopy

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QPushButton

from gui.desktop import MainWindow
from gui.desktop_plugins import BUILT_IN_ASSISTANT_ID, PluginDialog
from workspace_plugins import CATALOG, PluginLibrary, compatible, validate
from workspace_service import WorkspaceService


def test_plugin_host_version_and_page_validation():
    assert compatible(validate(deepcopy(CATALOG[0])))
    for change in ({'host_api': 2}, {'min_app_version': '999.0.0'}):
        manifest = validate({**deepcopy(CATALOG[0]), **change})
        assert not compatible(manifest)
    for pages in (['chats', 'chats'], ['unknown'], [{'page': 'chats'}]):
        with pytest.raises(ValueError, match='页面入口'):
            validate({**deepcopy(CATALOG[0]), 'pages': pages})


def test_main_window_plugin_dock_switch_reopen_and_disable(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    library = PluginLibrary(tmp_path)
    manifest = {**deepcopy(CATALOG[0]), 'pages': ['chats']}
    library.install(manifest)
    legacy = {key: value for key, value in manifest.items()
              if key not in ('host_api', 'min_app_version', 'view', 'pages')}
    legacy.update(schema=1, id='example.legacy', name='旧版工具')
    library.install(legacy)
    library.install(dict(schema=2, id='example.external', name='独立工具', version='1.0.0',
                         publisher='示例', description='独立工具', kind='desktop-tool', sha256='a' * 64))
    monkeypatch.setattr('gui.desktop_plugins.refresh_index', lambda _: {})

    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    window.show()
    app.processEvents()
    host = window.plugin_host
    try:
        assert host.isHidden() and host.page_launcher.isVisible()
        assert [action.text() for action in host.page_launcher.menu().actions()] == [manifest['name']]
        assert {action.text() for action in host.launcher.menu().actions()} == {manifest['name'], legacy['name']}
        host.page_launcher.menu().actions()[0].trigger()
        app.processEvents()
        assert host.isVisible() and host.window() is window
        assert window.workspace_splitter.indexOf(host) == 1
        widget = host.views.currentWidget()
        source, result = widget.findChildren(QPlainTextEdit)
        source.setPlainText('甲\n\n甲\n乙 ')
        next(button for button in widget.findChildren(QPushButton) if button.text() == '运行').click()
        assert result.toPlainText() == '甲\n乙'
        window.show_page(2)
        app.processEvents()
        assert host.isVisible() and host.page_launcher.isHidden()
        assert host.views.currentWidget() is widget
        next(button for button in host.findChildren(QPushButton) if button.text() == '收起').click()
        assert host.isHidden() and host.open(manifest['id'])
        assert host.views.currentWidget() is widget and result.toPlainText() == '甲\n乙'

        window.show_plugins()
        manager = window.stacks.currentWidget()
        assert isinstance(manager, PluginDialog)
        manager._run(legacy)
        assert host.active_id == legacy['id'] and window.stacks.currentWidget() is window.calendar
        library.set_enabled(legacy['id'], False)
        host.reload()
        assert host.isHidden() and not host.open(legacy['id'])
        assert [action.text() for action in host.launcher.menu().actions()] == [manifest['name']]
    finally:
        window.close()
        app.processEvents()


def test_new_host_renderer_uses_in_app_panel(tmp_path):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    manifest = {key: value for key, value in CATALOG[0].items() if key != 'actions'}
    manifest.update(id='example.panel', name='示例面板', view='example-view', pages=['data'])
    PluginLibrary(tmp_path).install(manifest)
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    try:
        host = window.plugin_host
        assert not host.open(manifest['id'])
        host.register_view('example-view', lambda item: QLabel(item['name']))
        window.show_page(1)
        assert [action.text() for action in host.page_launcher.menu().actions()] == [manifest['name']]
        assert host.open(manifest['id'])
        assert host.views.currentWidget().text() == '示例面板'
        assert host.views.currentWidget().window() is window
    finally:
        window.close()
        app.processEvents()


def test_installed_catalog_update_and_built_in_assistant_compatibility(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    library = PluginLibrary(tmp_path)
    old = deepcopy(CATALOG[0])
    new = {**deepcopy(old), 'version': '2.0.0'}
    assistant = {key: value for key, value in old.items() if key != 'actions'}
    assistant.update(id=BUILT_IN_ASSISTANT_ID, name='旧版群聊助手', view='group-assistant')
    library.install(old)
    library.set_enabled(old['id'], False)
    library.install(assistant)
    catalog = {item['id']: {'manifest': item} for item in (new, assistant)}
    monkeypatch.setattr('gui.desktop_plugins.cached_index', lambda _: catalog)
    monkeypatch.setattr('gui.desktop_plugins.refresh_index', lambda _: catalog)
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    try:
        manager = PluginDialog(window)
        assert all(widget.text() != assistant['name'] for widget in manager.findChildren(QLabel))
        assert not window.plugin_host.supports(assistant)
        local_pane = manager.pages.widget(1)
        update = next(widget for widget in local_pane.findChildren(QPushButton) if widget.text() == '更新')
        assert update.toolTip() == '更新到 v2.0.0'
        monkeypatch.setattr(manager, '_download', lambda record: manager._install(record['manifest']))
        update.click()
        state = library.entries()
        assert state[old['id']]['manifest']['version'] == '2.0.0'
        assert not state[old['id']]['enabled']
        assert state[assistant['id']]['enabled']
        manager._install({**assistant, 'version': '2.0.0'})
        assert '已内置' in manager.feedback.text()
        assert library.entries()[assistant['id']]['manifest']['version'] == assistant['version']
    finally:
        window.close()
        app.processEvents()
