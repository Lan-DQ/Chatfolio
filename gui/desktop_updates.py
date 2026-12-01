"""Check public GitHub releases asynchronously and launch the Windows updater."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import mkdtemp

from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QDialog

from gui.desktop_widgets import box, button, label
from workspace_updates import (APP_VERSION, LATEST_RELEASE_API, MIRROR_RELEASE_API, RELEASES_URL,
                               mirror_manifest, newer_release, release_tag_from_redirect, release_update)


LATEST_RELEASE_PAGE = RELEASES_URL + '/latest'


class UpdateChecker(QObject):
    changed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.tag = None
        self.status = '可以检查 GitHub 上的最新正式版本。'
        self.reply = None
        self.installer = None
        self.control = None
        self.install_timer = QTimer(self, interval=400)
        self.install_timer.timeout.connect(self._watch_installer)
        self.body = bytearray()
        self.manager = QNetworkAccessManager(self)
        # This public metadata request has no need for cookies or saved credentials.
        self.deadline = QTimer(self, singleShot=True, interval=8000)
        self.deadline.timeout.connect(self._timed_out)
        self.mirror_request = False
        self.schedule = QTimer(self, interval=6 * 60 * 60 * 1000)
        self.schedule.timeout.connect(self.check)

    def check(self):
        if self.reply is not None or self.installer is not None:
            return
        self._request(LATEST_RELEASE_API)

    def _request(self, url, *, redirect_only=False, mirror=False):
        self.mirror_request = mirror
        request = QNetworkRequest(QUrl(url))
        attributes = QNetworkRequest.Attribute
        policies = QNetworkRequest.RedirectPolicy
        request.setAttribute(attributes.RedirectPolicyAttribute,
                             policies.ManualRedirectPolicy if redirect_only else policies.SameOriginRedirectPolicy)
        for attr in (attributes.CookieLoadControlAttribute, attributes.CookieSaveControlAttribute,
                     attributes.AuthenticationReuseAttribute):
            request.setAttribute(attr, QNetworkRequest.LoadControl.Manual)
        if not redirect_only:
            request.setRawHeader(b'Accept', b'application/vnd.github+json')
            request.setRawHeader(b'X-GitHub-Api-Version', b'2022-11-28')
        request.setRawHeader(b'User-Agent', b'WeChatExportPlus-UpdateChecker')
        self.reply = reply = self.manager.get(request)
        self.body.clear()
        self.status = '正在检查更新…'
        reply.readyRead.connect(lambda: self._read(reply))
        reply.finished.connect(lambda: self._finished(reply, redirect_only, mirror))
        self.deadline.start()
        self.changed.emit()

    def _read(self, reply):
        if self.reply is not reply:
            return
        if len(self.body) + reply.bytesAvailable() > 1024 * 1024:
            self._abort('GitHub 返回的更新信息过大。')
            return
        self.body.extend(bytes(reply.readAll()))

    def _abort(self, message):
        reply, self.reply = self.reply, None
        self.deadline.stop()
        if reply is not None:
            reply.abort()
            self.status = message
            self.changed.emit()

    def _timed_out(self):
        self._abort('检查更新超时，请稍后重试。')
        if not self.mirror_request:
            self._request(MIRROR_RELEASE_API, mirror=True)

    def _finished(self, reply, redirect_only, mirror):
        reply.deleteLater()
        if self.reply is not reply:
            return
        self._read(reply)
        if self.reply is not reply:
            return
        self.reply = None
        self.deadline.stop()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if mirror:
            try:
                if reply.error() != QNetworkReply.NetworkError.NoError or status != 200:
                    raise ValueError('备用服务器不可用。')
                self._available(newer_release(mirror_manifest(self.body)['tag_name'], APP_VERSION))
            except ValueError:
                self.status = 'GitHub 和备用服务器暂时都无法检查更新。'
        elif redirect_only:
            target = reply.attribute(QNetworkRequest.Attribute.RedirectionTargetAttribute)
            try:
                tag = release_tag_from_redirect(reply.url().resolved(target).toString()) if target else None
                if tag is None:
                    raise ValueError('没有收到版本跳转地址。')
                self._available(newer_release(tag, APP_VERSION))
            except ValueError:
                self._request(MIRROR_RELEASE_API, mirror=True)
                return
        elif status in (403, 429):
            self._request(LATEST_RELEASE_PAGE, redirect_only=True)
            return
        elif reply.error() != QNetworkReply.NetworkError.NoError or status != 200:
            if status == 404:
                self.tag = None
            self._request(MIRROR_RELEASE_API, mirror=True)
            return
        else:
            try:
                self._available(release_update(self.body, APP_VERSION))
            except ValueError:
                self._request(MIRROR_RELEASE_API, mirror=True)
                return
        self.changed.emit()

    def _available(self, tag):
        self.tag = tag
        self.status = f'发现新版 {tag}。' if tag else '当前已是最新版本。'

    def install_latest(self):
        if not self.tag or self.installer is not None:
            return
        if not getattr(sys, 'frozen', False) or os.name != 'nt':
            raise OSError('当前运行环境未打包 Windows 更新程序。')
        path = Path(sys.executable).resolve()
        helper = path.parent / '_internal' / 'update' / 'Chatfolio-Update-Windows.exe'
        if not helper.is_file():
            raise OSError('缺少更新组件，请使用完整的 Chatfolio 安装包。')
        control = Path(mkdtemp(prefix='chatfolio-update-launch-'))
        try:
            runner = control / helper.name
            shutil.copy2(helper, runner)
            self.installer = subprocess.Popen(
                [str(runner), '--install-dir', str(path.parent), '--parent-pid', str(os.getpid()),
                 '--control-dir', str(control), '--current-version', APP_VERSION],
                cwd=control, env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'},
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError:
            runner.unlink(missing_ok=True)
            control.rmdir()
            raise
        self.control = control
        self.status = f'正在下载 {self.tag}。校验成功后会保存并重启。'
        self.install_timer.start()
        self.changed.emit()

    def _watch_installer(self):
        if self.installer.poll() is not None:
            self.installer = None
            try:
                (self.control / 'ready').unlink(missing_ok=True)
                (self.control / 'Chatfolio-Update-Windows.exe').unlink(missing_ok=True)
                self.control.rmdir()
            except OSError:
                pass
            self.control = None
            self.status = '更新窗口已关闭。可以重新尝试。'
            self.install_timer.stop()
            self.changed.emit()
        elif (self.control / 'ready').is_file():
            self.status = '已校验更新，正在保存并退出。'
            self.changed.emit()
            self.install_timer.stop()
            self.parent().close()

    def stop(self):
        self.schedule.stop()
        self.install_timer.stop()
        self._abort('')


class UpdatePage(QDialog):
    def __init__(self, parent, checker, *, refresh=True):
        super().__init__(parent)
        self.checker = checker
        self.setWindowTitle('软件更新')
        self.resize(440, 195)
        layout = box(self, margins=(22, 20, 22, 18), spacing=10)
        layout.addWidget(label('软件更新', 'large'))
        layout.addWidget(label(f'当前版本 v{APP_VERSION}', 'section'))
        layout.addWidget(label('正式版本由 GitHub 发布。应用会自动检查，也可以在这里手动查询。', 'muted', True))
        self.status = label('', '', True)
        layout.addWidget(self.status)
        layout.addStretch()
        actions = box(horizontal=True)
        actions.addStretch()
        actions.addWidget(button('返回', self.reject, 'quiet'))
        self.check_again = button('检查更新', checker.check, 'quiet')
        self.install_button = button('下载并更新', self._install, 'primary')
        self.open_release = button('打开发布页', self._open, 'quiet')
        actions.addWidget(self.check_again)
        actions.addWidget(self.open_release)
        actions.addWidget(self.install_button)
        self.install_hint = label('更新包由 GitHub 提供。校验通过后会原地覆盖程序并重启，保留 data 中的日程、设置和插件。', 'muted', True)
        layout.addWidget(self.install_hint)
        layout.addLayout(actions)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        checker.changed.connect(self._show_status)
        if refresh:
            checker.check()
        self._show_status()

    def _show_status(self):
        self.status.setText(self.checker.status)
        self.check_again.setEnabled(self.checker.reply is None and self.checker.installer is None)
        self.install_button.setEnabled(self.checker.installer is None and self.checker.reply is None)
        self.install_button.setVisible(bool(self.checker.tag))
        self.open_release.setVisible(bool(self.checker.tag))
        self.install_hint.setVisible(bool(self.checker.tag))

    def _install(self):
        try:
            self.checker.install_latest()
        except OSError as exc:
            self.status.setText(str(exc))

    def _open(self):
        if self.checker.tag:
            target = QUrl(f'{RELEASES_URL}/tag/{self.checker.tag}')
            if not QDesktopServices.openUrl(target):
                self.status.setText('无法打开浏览器，可稍后重试。')
