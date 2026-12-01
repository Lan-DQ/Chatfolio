from time import monotonic

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from workspace_service import WorkspaceService
from workspace_ui_guidance import matching_targets, parse_action


def action(operation, target='', message=''):
    return {'kind': 'ui_guide', 'operation': operation, 'target': target, 'message': message}


def settle(app, predicate):
    deadline = monotonic() + 3
    while not predicate() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert predicate()


def test_registry_has_specific_matches_and_disallows_sensitive_clicks():
    found = matching_targets('怎么估算复查用量？', 'tracking', limit=3)
    assert found[0]['id'] == 'tracking.recheck_estimate'
    assert len(found) == 3
    assert parse_action(action('invoke', 'api.test')) == action('invoke', 'api.test')
    for key in ('api.key', 'api.login', 'api.set_primary', 'updates.install', 'archive.export', 'unknown'):
        assert parse_action(action('invoke', key)) is None
    assert parse_action(action('callout', 'api.key', ' a\n b ')) == action('callout', 'api.key', 'a b')
    assert len(parse_action(action('callout', 'api.key', '字' * 300))['message']) == 120


def test_guidance_opens_settings_points_to_real_button_and_respects_clicks(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    window = MainWindow(service, startup=False)
    try:
        window.show()
        app.processEvents()
        guidance = window.ui_guidance
        assert guidance.snapshot()['page'] == 'chats'
        assert 'api.key' not in guidance.snapshot()['visible']
        msg = '<b>点这个按钮</b>'
        assert '测试连接' in guidance.apply(action('callout', 'api.test', msg))
        settle(app, lambda: guidance.overlay.bubble.isVisible())
        panel = window.stacks.currentWidget()
        assert guidance.snapshot()['page'] == 'api'
        assert guidance.overlay.target is panel.check
        assert guidance.overlay.caption.textFormat() == Qt.TextFormat.PlainText
        assert guidance.overlay.caption.text() == msg
        assert guidance.overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert not guidance.overlay.bubble.geometry().intersects(guidance.overlay.target_rect)

        old_rect = guidance.overlay.target_rect
        window.resize(window.width() - 50, window.height() + 45)
        settle(app, lambda: guidance.overlay.target_rect != old_rect)

        pressed = []
        monkeypatch.setattr(panel, '_run', lambda *args, **kwargs: pressed.append('tested'))
        QTest.mouseClick(panel.check, Qt.MouseButton.LeftButton)
        assert pressed == ['tested']
        assert guidance.overlay.target is None
        assert '已触发' in guidance.apply(action('invoke', 'api.test'))
        assert pressed == ['tested', 'tested']

        panel.check.setEnabled(False)
        assert '无法触发' in guidance.apply(action('invoke', 'api.test'))
        assert pressed == ['tested', 'tested']
        assert '不在' in guidance.apply(action('invoke', 'api.key'))
    finally:
        settle(app, lambda: not window.jobs)
        window.close()
        app.processEvents()


def test_guidance_uses_correct_subtab_and_drops_stale_nested_navigation(tmp_path):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    window = MainWindow(WorkspaceService(tmp_path), startup=False)
    try:
        window.show()
        app.processEvents()
        guidance = window.ui_guidance
        assert '归档格式' in guidance.apply(action('highlight', 'archive.format'))
        assert guidance.snapshot()['page'] == 'archive'
        assert guidance.overlay.target is window.data_page.archive_format
        assert guidance.overlay.isVisible()
        assert not guidance.overlay.bubble.isVisible()
        window.data_page.show_tab(0)
        assert guidance.overlay.target is None

        assert '正在打开' in guidance.apply(action('callout', 'backups.save', '选好以后保存'))
        settle(app, lambda: guidance.overlay.bubble.isVisible())
        assert guidance.snapshot()['page'] == 'backups'
        assert guidance.overlay.target.text() == '保存顺序'
        window.show_page(0)

        assert '正在打开' in guidance.apply(action('callout', 'backups.save', '选好以后保存'))
        QTest.mouseClick(window.nav[0], Qt.MouseButton.LeftButton)
        settle(app, lambda: not window.jobs)
        QTest.qWait(100)
        assert guidance.snapshot()['page'] != 'backups'
        assert guidance.pending is None
    finally:
        settle(app, lambda: not window.jobs)
        window.close()
        app.processEvents()
