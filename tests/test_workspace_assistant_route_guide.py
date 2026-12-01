"""Exercise assistant-led tasks through actual desktop controls."""
from time import monotonic

from PySide6.QtCore import QPoint, QRect
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget

from gui.desktop import MainWindow
from workspace_service import WorkspaceService


def test_route_topic_survives_follow_ups_and_guides_actual_backup_setup(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    tested = []

    class Provider:
        def __init__(self, _url, model, _key):
            self.model = model

        def test(self):
            tested.append(self.model)
            if self.model == 'invalid-fixture':
                raise ValueError('测试模型无法连接')
            return {'ok': True}

    def wait_for(predicate):
        deadline = monotonic() + 5
        while not predicate() and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(5)
        assert predicate()

    service = WorkspaceService(tmp_path, provider_factory=Provider)
    url = 'https://api.deepseek.com'
    service.save_api(url, 'primary-fixture', 'fixture-key', provider='deepseek')
    assert service.test_api(url, 'primary-fixture', provider='deepseek')['ok']
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel

        def ask(prompt, page, note='已打开'):
            count = len(panel.turns)
            panel.prompt.setText(prompt)
            panel.send_button.click()
            wait_for(lambda: len(panel.turns) == count + 1 and 'answer' in panel.turns[-1]
                     and 'chat-assistant' not in window.jobs and 'api_settings' not in window.jobs)
            turn = panel.turns[-1]
            assert window.stacks.currentWidget().windowTitle() == page, turn
            assert turn.get('note', '').startswith(note), turn
            return window.stacks.currentWidget()

        settings = ask('路由怎么搞', 'AI 与接口')
        for follow_up in ('ai里面的', '怎么配置这个路由', '软件内的', '我说的是ai与接口里面的'):
            assert ask(follow_up, 'AI 与接口') is settings
        assert settings.guide_goal == 'backup'
        window.show_page(0)
        settings = ask('没打开啊', 'AI 与接口')
        assert settings.guide_goal == 'backup'
        assert panel.guide_card.isVisible()
        assert panel.guide_title.text().startswith('第 1 / 4 步')
        settings.channels['deepseek'].click()
        settings.model.setText('invalid-fixture')
        settings.setup_lesson.next.click()
        settings.check.click()
        wait_for(lambda: '测试连接失败' in panel.turns[-1]['note'])
        assert '第 3 / 4 步' in panel.turns[-1]['note']
        assert '测试模型无法连接' in panel.turns[-1]['note']
        assert settings.check in settings.setup_lesson.ring.targets
        assert not service.backup_routes()
        turns = len(panel.turns)
        panel.prompt.setText('我卡在哪一步？')
        panel.send_button.click()
        assert '测试模型无法连接' in panel.status.text()
        assert len(panel.turns) == turns
        settings.model.setText('backup-fixture')
        settings.setup_lesson.next.click()
        assert settings.check in settings.setup_lesson.ring.targets
        settings.check.click()
        wait_for(lambda: settings.add_backup in settings.setup_lesson.ring.targets)
        assert '测试通过' in panel.turns[-1]['note']
        assert panel.guide_title.text().startswith('第 4 / 4 步')
        bubble = settings.setup_lesson.bubble
        wait_for(bubble.isVisible)
        target = QRect(settings.add_backup.mapTo(settings, QPoint()), settings.add_backup.size())
        assert not bubble.geometry().intersects(target)
        assert bubble.geometry().adjusted(-22, -22, 22, 22).intersects(target)
        assert 'background: #F2E9FF' in bubble.styleSheet() or 'background: #38264F' in bubble.styleSheet()
        settings.add_backup.click()
        wait_for(lambda: panel.guide_title.text() == '第 4 / 4 步 · 已完成')
        assert '备用模型已保存' in panel.guide_detail.text()
        assert '第 4 / 4 步 · 已完成' not in panel.transcript.toPlainText()
        assert settings.setup_lesson.ring.targets == (settings.guide_finish,)
        assert service.backup_routes() == [{'provider': 'deepseek', 'model': 'backup-fixture'}]
        assert service.api_settings()['model'] == 'primary-fixture'
        assert tested == ['primary-fixture', 'invalid-fixture', 'backup-fixture']

        settings.route_button.click()
        assert panel.guide_title.text() == '第 4 / 4 步 · 已完成'
        window.stacks.currentWidget().reject()
        routes = ask('打开备用路由', '备用路由')
        assert 'backup-fixture' in routes.findChild(QListWidget).item(0).text()

        window.show_page(0)
        run = window.run

        def failed_open(title, fn, callback=None, channel='', error=None):
            if channel == 'api_settings':
                error('测试故障')
                return False
            return run(title, fn, callback, channel, error)

        monkeypatch.setattr(window, 'run', failed_open)
        ask('没打开啊', window.chats.windowTitle(), note='未能打开')
        assert window.stacks.currentWidget() is window.chats
        wait_for(lambda: not window.jobs)
    finally:
        window.close()
        app.processEvents()


def test_recheck_estimates_before_offering_start_and_reacts_to_scope(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])
    service = WorkspaceService(tmp_path)
    estimates, started = [], []

    def estimate(days):
        estimates.append(days)
        return {'resuming': False, 'messages': 0 if days == 7 else 15, 'total_low': 120, 'total_high': 500}

    def recheck(days, progress=None):
        started.append(days)
        return {'recheck_batches': 2}

    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    monkeypatch.setattr(service, 'estimate_recheck', estimate)
    monkeypatch.setattr(service, 'recheck', recheck)
    window = MainWindow(service, startup=False)
    try:
        window.show()
        window.connection = {'connected': True, 'account_id': 'fixture'}
        window.open_assistant()
        panel = window.assistant_panel
        overlay = window.ui_guidance.overlay
        data = window.data_page
        estimate_button = lambda: window.ui_guidance._target_widget('tracking.recheck_estimate')
        start_button = lambda: window.ui_guidance._target_widget('tracking.recheck')

        def wait_for(predicate):
            deadline = monotonic() + 5
            while not predicate() and monotonic() < deadline:
                app.processEvents()
                QTest.qWait(5)
            assert predicate()

        panel.prompt.setText('带我做一次全部复查')
        panel.send_button.click()
        wait_for(lambda: estimate_button() is not None and overlay.target is estimate_button())
        assert not estimates and not started
        data.recheck_range.setCurrentIndex(data.recheck_range.findData(7))
        estimate_button().click()
        wait_for(lambda: overlay.target is data.recheck_range)
        assert '没有已分析的消息' in panel.turns[-1]['note']
        assert not started

        data.recheck_range.setCurrentIndex(data.recheck_range.findData(30))
        wait_for(lambda: overlay.target is estimate_button())
        estimate_button().click()
        wait_for(lambda: overlay.target is start_button())
        assert '120–500 Token' in panel.turns[-1]['note']
        assert not started
        data.recheck_range.setCurrentIndex(data.recheck_range.findData(90))
        wait_for(lambda: overlay.target is estimate_button())
        estimate_button().click()
        wait_for(lambda: overlay.target is start_button())
        start_button().click()
        wait_for(lambda: '本轮复查已结束' in panel.turns[-1]['note'] and not window.jobs)
        assert estimates == [7, 30, 90] and started == [90]
    finally:
        window.close()
        app.processEvents()
