from types import SimpleNamespace

import pytest

from PySide6.QtWidgets import QApplication, QWidget

from gui.desktop_settings import ApiDialog


@pytest.fixture(scope='module')
def qt():
    return QApplication.instance() or QApplication(['tests', '-platform', 'offscreen'])


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.jobs = {}
        self.service = SimpleNamespace(
            ofm_standalone=SimpleNamespace(accounts=lambda channel: [], models=lambda **_: []),
            remember_ofm_platform=lambda channel: None,
        )

    def run(self, title, fn, callback, channel, error=None):
        assert channel not in self.jobs
        self.jobs[channel] = (fn, callback, error)
        return True

    def job(self, prefix):
        matching = [name for name in self.jobs if name.startswith(prefix)]
        assert len(matching) == 1, matching
        return matching[0]

    def complete(self, job):
        fn, callback, error = self.jobs.pop(job)
        try:
            reply = fn()
        except RuntimeError as exc:
            if not error:
                raise
            error(str(exc))
        else:
            callback(reply)


def open_dialog(window, qt, *, guided=False):
    settings = {'provider': 'ofm_standalone'}
    dialog = ApiDialog(window, settings, guided=guided)
    dialog.show()
    qt.processEvents()
    if not guided:
        window.complete(window.job('ofm-models:'))
    return dialog


@pytest.fixture
def login_backend(qt, monkeypatch):
    urls, requests = [], []

    def launch(url):
        urls.append(url.toString())
        return True

    monkeypatch.setattr('gui.desktop_settings.QDesktopServices.openUrl', launch)

    def login(channel):
        requests.append(channel)
        return f'{channel}-{len(requests)}', f'https://example.test/{channel}'

    window = Window()
    window.service.ofm_standalone.login = login
    window.service.ofm_standalone.login_status = lambda *_: {'done': False}
    return window, urls, requests


def test_browser_pending_never_locks_platform_picker_and_stale_poll_is_ignored(qt, login_backend):
    window, urls, _ = login_backend
    dialog = open_dialog(window, qt)
    try:
        dialog.login.click()
        window.complete(window.job('ofm-login:'))
        assert urls == ['https://example.test/buddy']
        assert dialog.ofm_channel.isEnabled() and dialog.cancel_login.isVisible()

        dialog._poll_ofm_login()
        old_poll = window.job('ofm-login:')
        dialog._poll_ofm_login()
        assert window.job('ofm-login:') == old_poll
        dialog.ofm_channel.setCurrentIndex(dialog.ofm_channel.findData('trae'))
        qt.processEvents()
        window.complete(window.job('ofm-models:'))
        assert dialog.ofm_login is None and dialog.login.isEnabled()
        assert dialog.ofm_channel.currentData() == 'trae'

        dialog.login.click()
        prepare = next(job for job in window.jobs if job != old_poll)
        window.complete(prepare)
        assert urls == ['https://example.test/buddy', 'https://example.test/trae']
        status = dialog.status.text()
        window.service.ofm_standalone.login_status = lambda *_: {'done': True, 'success': True}
        window.complete(old_poll)
        assert dialog.ofm_login.channel == 'trae' and dialog.status.text() == status and not window.jobs
    finally:
        dialog.reject()


def test_cancel_during_preparation_and_reopening_do_not_resume_old_browser_login(qt, login_backend):
    window, urls, _ = login_backend
    dialog = open_dialog(window, qt)
    dialog.login.click()
    abandoned = window.job('ofm-login:')
    dialog.cancel_login.click()
    assert dialog.ofm_login is None and dialog.login.isEnabled() and not dialog.ofm_timer.isActive()
    assert '已取消等待' in dialog.status.text()
    dialog.login.click()
    replacement = next(job for job in window.jobs if job != abandoned)
    window.complete(abandoned)
    assert urls == []
    dialog.reject()
    window.complete(replacement)
    assert urls == []

    reopened = open_dialog(window, qt)
    try:
        assert reopened.ofm_login is None and reopened.login.isEnabled()
        assert reopened.ofm_channel.isEnabled() and reopened.cancel_login.isHidden()
    finally:
        reopened.reject()


def test_guided_login_poll_loads_authorized_models_and_shows_next_step(qt, login_backend):
    window, _, _ = login_backend
    dialog = open_dialog(window, qt, guided=True)
    try:
        assert not dialog.guide_method_confirmed
        dialog.channels['ofm_standalone'].click()
        qt.processEvents()
        window.complete(window.job('ofm-models:'))
        dialog.setup_lesson.next.click()
        assert dialog.guide_platform_confirmed == dialog.ofm_channel.currentData()

        dialog.login.click()
        window.complete(window.job('ofm-login:'))
        dialog._poll_ofm_login()
        window.complete(window.job('ofm-login:'))
        assert dialog.ofm_login is not None

        backend = window.service.ofm_standalone
        backend.login_status = lambda *_: {'done': True, 'success': True}
        backend.accounts = lambda channel: [{'id': f'{channel}-2'}]
        backend.models = lambda **_: ['buddy/model']
        dialog._poll_ofm_login()
        window.complete(window.job('ofm-login:'))
        window.complete(window.job('ofm-models:'))
        assert dialog.ofm_login is None and dialog.ofm_model.count() == 2
        assert dialog.ofm_model.itemData(1) == 'buddy/model'
        assert '已登录 1 个账号' in dialog.status.text()
        assert dialog.setup_lesson.heading.text() == '第 2 / 4 步 · 选择账号模型'
    finally:
        dialog.reject()


def test_login_timeout_unlocks_retry_even_with_an_outstanding_poll(qt, login_backend, monkeypatch):
    window, _, _ = login_backend
    clock = [0]
    monkeypatch.setattr('gui.desktop_settings.monotonic', lambda: clock[0])
    dialog = open_dialog(window, qt)
    try:
        dialog.login.click()
        window.complete(window.job('ofm-login:'))
        dialog._poll_ofm_login()
        poll = window.job('ofm-login:')
        clock[0] = 601
        dialog._poll_ofm_login()
        assert dialog.ofm_login is None and dialog.login.isEnabled()
        assert dialog.ofm_channel.isEnabled() and '等待超时' in dialog.status.text()
        window.complete(poll)
        assert dialog.ofm_login is None and '等待超时' in dialog.status.text()
    finally:
        dialog.reject()

@pytest.mark.parametrize('provider', ['deepseek', 'custom'])
def test_guided_api_checks_saved_configuration_before_testing(qt, provider):
    window = Window()
    received = []

    def test_api(url, model, key, *, provider):
        received.append((url, model, key, provider))
        return {'message': '已验证工具调用'}

    window.service.test_api = test_api
    settings = {
        'provider': provider,
        'base_url': 'https://api.deepseek.com' if provider == 'deepseek' else 'https://example.test/v1',
        'model': 'saved-model',
        'has_key': True,
    }
    dialog = ApiDialog(window, settings, guided=True)
    try:
        lesson = dialog.setup_lesson
        assert lesson.heading.text().startswith('第 1 / 4 步')
        assert lesson.ring.targets == (dialog.method_choices,)
        assert dialog.channels[provider].isChecked()

        dialog.channels[provider].click()
        assert lesson.heading.text().startswith('第 2 / 4 步')
        assert '已保存' in lesson.detail.text()
        assert dialog.key.text() == ''
        lesson.next.click()
        assert lesson.heading.text().startswith('第 3 / 4 步')
        assert not received

        dialog.model.setText('edited-model')
        assert lesson.heading.text().startswith('第 2 / 4 步')
        lesson.next.click()
        dialog.check.click()
        window.complete(window.job('api'))
        assert received == [(settings['base_url'], 'edited-model', '', provider)]
        assert lesson.heading.text().startswith('第 4 / 4 步')
        assert lesson.ring.targets == (dialog.save,)
    finally:
        dialog.reject()
