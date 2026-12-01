"""Plugin catalog and local utility runner."""
from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QLineEdit, QMenu, QMessageBox,
                               QPlainTextEdit, QStackedWidget, QWidget)
from shiboken6 import isValid

from gui.desktop_ai_guidance import GuideOverlay
from gui.desktop_appearance import Mascot
from gui.desktop_motion import Dropdown, SlidingChoices
from gui.desktop_onboarding import DialogGuide
from gui.desktop_process_plugin import ProcessPluginPanel
from gui.desktop_widgets import box, button, card, empty_layout, label, scroll
from workspace_plugin_catalog import cached_index, check_program, download_plugin, program_path, refresh_index
from workspace_plugins import CATALOG, PROGRAM_SCHEMAS, PluginLibrary, compatible, read_package


BUILT_IN_ASSISTANT_ID = 'chatfolio.group-assistant'


def _plain(widget):
    widget.setTextFormat(Qt.TextFormat.PlainText)
    return widget


class PluginHost(QWidget):
    """Main-window extension slots with host-owned views and plugin lifetimes."""

    def __init__(self, data_root, *, controller=None):
        super().__init__()
        self.data_root = data_root
        self.controller = controller
        self.library = PluginLibrary(data_root) if data_root is not None else None
        self.factories = {'text-actions': lambda manifest: TextActions(self.library, manifest)}
        self.bundled = []
        self._entries = {}
        self._views = {}
        self.active_id = None
        self.page = None
        self.setObjectName('pluginSidebar')
        self.setMinimumWidth(258)
        layout = box(self, margins=(10, 10, 12, 10), spacing=8)
        header = box(horizontal=True)
        self.title = _plain(label('', 'section', True))
        header.addWidget(self.title, 1)
        header.addWidget(button('收起', self.hide, 'quiet'))
        layout.addLayout(header)
        self.views = QStackedWidget()
        layout.addWidget(self.views, 1)
        self.launcher = button('插件工具', name='quiet', symbol='plugin')
        self.page_launcher = button('本页工具', name='quiet', symbol='plugin')
        self.launcher.setMenu(QMenu(self.launcher))
        self.page_launcher.setMenu(QMenu(self.page_launcher))
        self.hide()
        self.reload()

    def register_view(self, name, factory, *, bundled=None):
        """Register a host-owned panel renderer before enabling its plugin entries."""
        if name in self.factories:
            raise ValueError('插件视图已注册。')
        self.factories[name] = factory
        if bundled is not None:
            self.bundled.append(bundled)
        self.reload()

    @staticmethod
    def view_name(manifest):
        return manifest.get('view', 'text-actions')

    def supports(self, manifest):
        if manifest['id'] == BUILT_IN_ASSISTANT_ID or not compatible(manifest):
            return False
        if manifest['schema'] == 4:
            return self.controller is not None
        return manifest['schema'] == 2 or self.view_name(manifest) in self.factories

    def reload(self):
        try:
            entries = self.library.entries() if self.library else {}
        except (ValueError, OSError):
            entries = {}
        eligible = {key: state['manifest'] for key, state in entries.items() if state['enabled']
                    and state['manifest']['schema'] != 2 and self.supports(state['manifest'])}
        reopen = self.active_id if not self.isHidden() else None
        for key in tuple(self._views):
            if eligible.get(key) != self._entries.get(key):
                view = self._views.pop(key)
                if hasattr(view, 'dispose'):
                    view.dispose()
                self.views.removeWidget(view)
                view.deleteLater()
                if key == self.active_id:
                    self.active_id = None
                    self.hide()
        self._entries = eligible
        self.set_page(self.page)
        if reopen in eligible and self.active_id is None:
            self.open(reopen)

    def set_page(self, page):
        self.page = page
        self.launcher.setVisible(bool(self._entries))
        self.page_launcher.setVisible(page is not None and any(
            page in item.get('pages', ()) for item in self._entries.values()))
        self._update_menu(self.launcher.menu(), False)
        self._update_menu(self.page_launcher.menu(), True)

    def _update_menu(self, menu, page_only):
        menu.clear()
        for key, manifest in sorted(self._entries.items(), key=lambda item: item[1]['name']):
            if not page_only or self.page in manifest.get('pages', ()):
                action = menu.addAction(manifest['name'])
                action.triggered.connect(lambda _, identifier=key: self.open(identifier))

    def open(self, identifier):
        if identifier not in self._entries:
            return False
        manifest = self._entries[identifier]
        if identifier not in self._views:
            if manifest['schema'] == 4:
                view = ProcessPluginPanel(self.controller, self.data_root, manifest)
            else:
                view = self.factories[self.view_name(manifest)](manifest)
            self._views[identifier] = view
            self.views.addWidget(view)
        self.active_id = identifier
        self.title.setText(manifest['name'])
        self.views.setCurrentWidget(self._views[identifier])
        close_assistant = getattr(self.controller, 'close_assistant', None)
        if close_assistant is not None:
            close_assistant()
        self.show()
        return True

    def dispose(self):
        for view in self._views.values():
            if hasattr(view, 'dispose'):
                view.dispose()


class PluginDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.data_root = window.service.data_root
        self.library = PluginLibrary(self.data_root)
        self.catalog = cached_index(self.data_root)
        self.busy = False
        self._busy_channel = ''
        self._guide_mode = ''
        self._guide_report = None
        self._guide_done = False
        self._panel_closed = False
        self._catalog_failed = False
        self._failed_plugin_id = ''
        self._requested_plugin = None
        self.install_guide = None
        self.setWindowTitle('插件中心')
        self.resize(710, 530)
        layout = box(self, margins=(22, 18, 22, 16), spacing=10)
        header, content = card('intro', horizontal=True, margins=(17, 12, 14, 10))
        titles = box(spacing=4)
        titles.addWidget(label('插件中心', 'large'))
        titles.addWidget(label('搜索并安装适合你的实用工具。', 'muted', True))
        content.addLayout(titles, 1)
        content.addWidget(Mascot('guide', height=69, max_width=96))
        layout.addWidget(header)

        controls = box(horizontal=True, spacing=8)
        tabs = SlidingChoices()
        self.pages = QStackedWidget()
        self.lists = []
        self.tabs = []
        for index, title in enumerate(('发现插件', '已安装')):
            tab = button(title, lambda _, n=index: self.pages.setCurrentIndex(n), 'chip')
            tabs.add(tab)
            self.tabs.append(tab)
            pane = QWidget()
            rows = box(pane, margins=(1, 4, 6, 5), spacing=8)
            self.lists.append(rows)
            self.pages.addWidget(scroll(pane))
        tabs.select(0, animate=False)
        self.pages.currentChanged.connect(tabs.select)
        controls.addWidget(tabs)
        controls.addStretch()
        self.import_button = button('从文件安装', self._import, 'primary')
        controls.addWidget(self.import_button)
        layout.addLayout(controls)
        discovery = box(horizontal=True, spacing=8)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索插件名称、功能或发布者')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._search_changed)
        self.search.textChanged.connect(self.refresh)
        discovery.addWidget(self.search, 1)
        self.reload_button = button('刷新目录', self._reload_catalog, 'quiet', 'refresh')
        discovery.addWidget(self.reload_button)
        layout.addLayout(discovery)
        layout.addWidget(self.pages, 1)
        footer = box(horizontal=True)
        self.feedback = _plain(label('', 'muted', True))
        footer.addWidget(self.feedback, 1)
        footer.addWidget(button('关闭', self.accept, 'quiet'))
        layout.addLayout(footer)
        self.tabs[0].clicked.connect(self._discover_clicked)
        self.pages.currentChanged.connect(self._guide_page_changed)
        self.finished.connect(self._guide_closed)
        self.refresh()
        QTimer.singleShot(0, self._reload_catalog)

    def start_install_guide(self, mode, report):
        if mode not in ('catalog', 'file', 'choose'):
            raise ValueError('未知的插件安装引导方式。')
        if self.install_guide is None:
            self.install_guide = DialogGuide(self)
            _plain(self.install_guide.detail)
            self.install_guide.step_changed.connect(self._report_guide_step)
        self._guide_mode = mode
        self._guide_report = report
        self._guide_done = False
        self._failed_plugin_id = ''
        if mode == 'file':
            self._file_guide()
        elif mode == 'catalog':
            self.pages.setCurrentIndex(0)
            self._catalog_guide()
        else:
            self._guide_step('第 1 / 3 步 · 选择安装方式', '想在线找插件就点「发现插件」。已有插件 ZIP 就点「从文件安装」。',
                             self.tabs[0], self.import_button)

    def stop_install_guide(self):
        self._guide_mode = ''
        self._guide_report = None
        self._guide_done = False
        if self.install_guide:
            self.install_guide.step('', '')
            self.install_guide.ring_update.stop()
            self.install_guide.ring.hide()
            self.install_guide.bubble.hide()

    def _guide_step(self, heading, detail, *targets):
        if self._guide_mode:
            self.install_guide.step(heading, detail, *targets)

    def _report_guide_step(self, heading, detail):
        if self._guide_report:
            self._guide_report(heading, detail)

    def _guide_closed(self, _):
        self._panel_closed = True
        if self._guide_mode and not self._guide_done:
            if self._busy_channel == 'plugin-download':
                self._report_guide_step('插件中心已关闭', '下载可能继续，但关闭后不会安装。重新打开插件中心可以再点「安装」。')
            else:
                self._report_guide_step('插件安装导览已退出', '可以随时重新打开插件中心继续。')
        self.stop_install_guide()

    def _discover_clicked(self):
        if self._guide_mode and not self._guide_done and self._busy_channel != 'plugin-download':
            self._guide_mode = 'catalog'
            self._catalog_guide()

    def _guide_page_changed(self, page):
        if self._guide_mode == 'catalog' and not self._guide_done and self._busy_channel != 'plugin-download':
            if page == 1 and not self._failed_plugin_id:
                self._guide_step('第 1 / 3 步 · 回到「发现插件」', '这里显示已安装的插件。继续找新插件时，点「发现插件」。', self.tabs[0])
            else:
                self._catalog_guide()

    def _search_changed(self):
        self._failed_plugin_id = ''
        if self._guide_mode == 'choose' and self.pages.currentIndex() == 0:
            self._guide_mode = 'catalog'

    def _catalog_guide(self):
        if self._guide_mode != 'catalog' or self._guide_done:
            return
        if self._busy_channel == 'plugin-download':
            self._guide_step('第 3 / 3 步 · 正在下载并校验插件',
                             f'正在处理「{self._requested_plugin["name"]}」。安装完成后会出现在「已安装」。',
                             self.feedback)
            return
        if self._failed_plugin_id:
            targets = self._update_targets if self.pages.currentIndex() == 1 else self._install_targets
            _, retry = targets.get(self._failed_plugin_id, ('', self.search))
            self._guide_step('第 3 / 3 步 · 插件操作未完成',
                             '请查看插件中心底部的错误。可以重新点「安装」或「更新」重试，也可以选另一个插件。', retry)
        elif self.pages.currentIndex() != 0:
            return
        elif self.search.text().strip() and self._busy_channel != 'plugin-catalog':
            if not self._visible_matches:
                self._guide_step('第 1 / 3 步 · 没有匹配的插件', '换个词或清空搜索，也可以点「刷新目录」获取最新插件。',
                                 self.search, self.reload_button)
            elif len(self._install_targets) == 1:
                name, control = next(iter(self._install_targets.values()))
                self.pages.currentWidget().ensureWidgetVisible(control)
                self._guide_step('第 2 / 3 步 · 找到可安装的插件', f'检查「{name}」的名称和发布者，然后点高亮的按钮。', control)
            else:
                self._guide_step('第 2 / 3 步 · 查看搜索结果', '对照名称和发布者，点目标插件旁的「安装」。已安装的插件可从「已安装」打开。',
                                 self.search, self.tabs[1])
        elif self._busy_channel == 'plugin-catalog':
            self._guide_step('第 1 / 3 步 · 正在刷新插件目录', '目录加载完成后，可以用这里的搜索框查找插件。', self.search)
        elif self._catalog_failed:
            self._guide_step('第 1 / 3 步 · 目录刷新失败', '仍可以搜索现有条目。要重试请点「刷新目录」，已有 ZIP 也可从文件安装。',
                             self.reload_button, self.search, self.import_button)
        else:
            self._guide_step('第 1 / 3 步 · 搜索插件', '输入插件名称或功能，例如「文本」。看到合适的插件后，再点它旁边的「安装」。',
                             self.search)

    def _file_guide(self, heading='从 ZIP 文件安装',
                    detail='点击「从文件安装」，并选择插件的 ZIP 文件。选好后会显示名称和发布者供你确认。', *, step=1):
        if not self._guide_done:
            self._guide_step(f'第 {step} / 3 步 · {heading}', detail, self.import_button)

    def _reload_catalog(self):
        self._background('正在刷新插件目录…', lambda: refresh_index(self.data_root),
                         self._catalog_ready, 'plugin-catalog')

    def _catalog_ready(self, catalog):
        self._catalog_failed = False
        self.catalog = catalog
        self.feedback.setText(f'目录已更新 · {len(catalog)} 个 GitHub 插件')

    def _background(self, message, work, done, channel):
        if self.busy:
            return
        self.busy = True
        self._busy_channel = channel
        if channel == 'plugin-download':
            self.import_button.setEnabled(False)
        self.reload_button.setEnabled(False)
        self.feedback.setText(message)
        self.refresh()

        def finish():
            self.busy = False
            self._busy_channel = ''
            self.reload_button.setEnabled(True)
            self.import_button.setEnabled(True)

        def success(value):
            if self._panel_closed or not isValid(self):
                return
            finish()
            done(value)
            self.refresh()

        def failed(error):
            if self._panel_closed or not isValid(self):
                return
            finish()
            self.feedback.setText(error)
            if channel == 'plugin-catalog':
                self._catalog_failed = True
            elif channel == 'plugin-download':
                self._failed_plugin_id = self._requested_plugin['id']
            self.refresh()

        if not self.window.run(message.rstrip('…'), work, success, channel, failed):
            failed('正在处理另一项插件操作。')

    def _matches(self, manifest):
        query = self.search.text().strip().casefold()
        return all(term in ' '.join(manifest[key] for key in ('id', 'name', 'publisher', 'description')).casefold()
                   for term in query.split())

    def refresh(self, *_):
        self._install_targets = {}
        self._update_targets = {}
        self._visible_matches = 0
        for rows in self.lists:
            empty_layout(rows)
        try:
            installed = self.library.entries()
            installed.pop(BUILT_IN_ASSISTANT_ID, None)
        except (OSError, ValueError) as exc:
            self.feedback.setText(str(exc))
            return
        bundled, local = self.lists
        entries = {manifest['id']: (manifest, None) for manifest in (*CATALOG, *self.window.plugin_host.bundled)}
        for key, record in self.catalog.items():
            manifest = record['manifest']
            if key not in entries or self._version(manifest) >= self._version(entries[key][0]):
                entries[key] = (manifest, record)
        for manifest, remote in sorted(entries.values(), key=lambda entry: entry[0]['name']):
            if manifest['id'] == BUILT_IN_ASSISTANT_ID or not self._matches(manifest):
                continue
            self._visible_matches += 1
            existing = installed.get(manifest['id'])
            current = self._version(existing['manifest']) if existing else ()
            _, actions = self._entry(bundled, manifest, 'GitHub' if remote else '随工作台提供')
            if current >= self._version(manifest):
                actions.addWidget(label('已安装', 'badge'))
            elif not self.window.plugin_host.supports(manifest):
                actions.addWidget(label('需要新版 Chatfolio', 'badge'))
            else:
                install = button('更新' if existing else '安装', lambda _, item=manifest, record=remote:
                                 self._download(record) if record else self._install(item), 'primary')
                install.setEnabled(not self.busy if remote else self._busy_channel != 'plugin-download')
                actions.addWidget(install)
                if install.isEnabled():
                    self._install_targets[manifest['id']] = (manifest['name'], install)
        if not self._visible_matches:
            bundled.addWidget(label('没有找到匹配的插件。', 'muted'))
        shown = 0
        for key, state in sorted(installed.items(), key=lambda pair: pair[1]['manifest']['name']):
            manifest = state['manifest']
            if not self._matches(manifest):
                continue
            shown += 1
            enabled = state['enabled']
            _, actions = self._entry(local, manifest, '已启用' if enabled else '已停用')
            run = button('打开', lambda _, item=manifest: self._launch_program(item) if item['schema'] == 2 else self._run(item), 'primary')
            run.setEnabled(enabled and self.window.plugin_host.supports(manifest))
            actions.addWidget(run)
            latest, remote = entries.get(key, (manifest, None))
            if self._version(latest) > self._version(manifest) and self.window.plugin_host.supports(latest):
                update = button('更新', lambda _, item=latest, record=remote:
                                self._download(record) if record else self._install(item), 'quiet')
                update.setToolTip(f"更新到 v{latest['version']}")
                update.setEnabled(not self.busy)
                actions.addWidget(update)
                if update.isEnabled():
                    self._update_targets[key] = (manifest['name'], update)
            actions.addWidget(button('停用' if enabled else '启用', lambda _, k=key, e=enabled:
                                     self._change(lambda: self.library.set_enabled(k, not e),
                                                  '插件已停用。' if e else '插件已启用。'), 'quiet'))
            actions.addWidget(button('卸载', lambda _, item=manifest: self._remove(item), 'quiet'))
        if installed and not shown:
            local.addWidget(label("没有找到匹配的插件。", "muted"))
        if not installed:
            frame, body = card('intro')
            body.addWidget(label('还没有安装插件', 'section'))
            body.addWidget(label('去「发现插件」试试文本整理台，或者从本机选择插件 ZIP。', 'muted', True))
            local.addWidget(frame)
        for rows in self.lists:
            rows.addStretch()
        if self._guide_mode == 'catalog':
            QTimer.singleShot(0, self, self._catalog_guide)

    @staticmethod
    def _version(manifest):
        return tuple(map(int, manifest['version'].split('.')))

    def _download(self, record):
        if self.busy:
            return
        self._requested_plugin = record['manifest']
        name = self._requested_plugin['name']
        self._failed_plugin_id = ''
        if self._guide_mode and not self._guide_done:
            self._guide_mode = 'catalog'
            self._guide_step('第 3 / 3 步 · 正在下载并校验插件', f'正在处理「{name}」。安装完成后会出现在「已安装」。',
                             self.feedback)
        self._background(f"正在下载「{name}」…",
                         lambda: download_plugin(self.data_root, record), self._install, 'plugin-download')

    def _launch_program(self, manifest):
        choice = QMessageBox.question(self, '打开独立工具',
                                      '此工具会作为独立 Windows 程序运行，具有当前用户的权限。继续打开？',
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if choice != QMessageBox.StandardButton.Yes:
            return

        def launch(path):
            started, _ = QProcess.startDetached(str(path), [], str(path.parent))
            self.feedback.setText('工具已打开。' if started else 'Windows 无法启动此工具。')

        self._background('正在校验工具文件…', lambda: check_program(self.data_root, manifest),
                         launch, 'plugin-program')

    def _entry(self, rows, manifest, status):
        frame, body = card(margins=(14, 10, 14, 10), spacing=6)
        head = box(horizontal=True, spacing=9)
        head.addWidget(_plain(label(manifest['name'], 'section', True)), 1)
        head.addWidget(label(status, 'badge'))
        body.addLayout(head)
        body.addWidget(_plain(label(f"{manifest['publisher']} · v{manifest['version']}", 'small', True)))
        body.addWidget(_plain(label(manifest['description'], wrap=True)))
        actions = box(horizontal=True, spacing=6)
        actions.addStretch()
        body.addLayout(actions)
        rows.addWidget(frame)
        return frame, actions

    def _change(self, one, success):
        try:
            one()
        except (ValueError, OSError) as exc:
            self.feedback.setText(str(exc))
            return False
        self.feedback.setText(success)
        self.window.plugin_host.reload()
        self.refresh()
        return True

    def _install(self, manifest, *, method='catalog'):
        if self._guide_mode and not self._guide_done:
            self._guide_mode = method
        name = manifest['name']
        try:
            if manifest['id'] == BUILT_IN_ASSISTANT_ID:
                raise ValueError('群聊助手已内置，请使用主窗口里的「AI 助手」。')
            if not self.window.plugin_host.supports(manifest):
                raise ValueError('此插件需要新版 Chatfolio。')
            previous = self.library.entries().get(manifest['id'], {}).get('manifest')
            self.library.install(manifest)
        except (ValueError, OSError) as exc:
            self.feedback.setText(str(exc))
            if method == 'file':
                self._file_guide('插件未安装', '请查看底部提示。可以换一个兼容的 ZIP 重试。')
            else:
                self._failed_plugin_id = manifest['id']
                self._catalog_guide()
            return
        self.feedback.setText(f'已安装「{name}」。')
        self._discard_program(previous)
        self.window.plugin_host.reload()
        guided = self._guide_mode and not self._guide_done
        if guided:
            self._guide_done = True
            if not self._matches(manifest):
                self.search.clear()
        self.refresh()
        self.pages.setCurrentIndex(1)
        if guided:
            self._guide_step('第 3 / 3 步 · 插件安装完成',
                             f'「{name}」已在「已安装」列表中。可以对照名称，再按需要点「打开」。', self.tabs[1])

    def _import(self):
        if self._guide_mode and not self._guide_done:
            self._guide_mode = 'file'
            self._file_guide('选择插件 ZIP', '在文件窗口选一个插件 ZIP。返回后会显示插件名称和发布者。')
        path, _ = QFileDialog.getOpenFileName(self, '选择工作台插件包', '', '插件包 (*.zip)')
        if not path:
            self._file_guide('没有选择文件', '可以再点「从文件安装」选择 ZIP，或去「发现插件」在线查找。')
            return
        try:
            manifest = read_package(Path(path))
        except ValueError as exc:
            self.feedback.setText(str(exc))
            self._file_guide('无法读取这个 ZIP', '请查看底部提示，然后重新选择插件 ZIP。独立工具可从插件目录安装。')
            return
        if not self.window.plugin_host.supports(manifest):
            self._install(manifest, method='file')
            return
        confirmation = QMessageBox(self)
        confirmation.setWindowTitle('确认安装插件')
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setText(f"安装「{manifest['name']}」 v{manifest['version']}？")
        confirmation.setInformativeText(f"发布者：{manifest['publisher']}\n只在确认来源可信时安装。")
        confirmation.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirmation.button(QMessageBox.StandardButton.Yes).setText('确认安装')
        confirmation.button(QMessageBox.StandardButton.No).setText('取消')
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        self._file_guide('确认安装信息', '核对弹窗中的插件名称和发布者，再决定是否确认安装。', step=2)
        modal_guide = None
        if self._guide_mode and not self._guide_done:
            modal_guide = GuideOverlay(confirmation, keep_during_input=True)
            QTimer.singleShot(0, confirmation,
                              lambda: modal_guide.point_to(confirmation.button(QMessageBox.StandardButton.Yes)))
        confirmed = confirmation.exec() == QMessageBox.StandardButton.Yes
        if modal_guide is not None:
            modal_guide.clear()
        confirmation.deleteLater()
        if not confirmed:
            self._file_guide('已取消安装', '插件尚未安装。想重试可以重新选择同一个 ZIP，或选择别的文件。')
            return
        self._install(manifest, method='file')

    def _remove(self, manifest):
        if self._change(lambda: self.library.remove(manifest['id']), f"已卸载「{manifest['name']}」。"):
            self._discard_program(manifest)

    def _discard_program(self, manifest):
        if not manifest or manifest['schema'] not in PROGRAM_SCHEMAS:
            return
        try:
            if any(entry['manifest'].get('sha256') == manifest['sha256'] for entry in self.library.entries().values()):
                return
            program_path(self.data_root, manifest).unlink(missing_ok=True)
        except OSError:
            self.feedback.setText('插件已移除。退出仍在运行的工具后，可删除剩余程序文件。')


    def _run(self, manifest):
        if self.window.plugin_host.open(manifest['id']):
            self.accept()


class TextActions(QWidget):
    def __init__(self, library, manifest):
        super().__init__()
        layout = box(self, spacing=9)
        action = Dropdown()
        for item in manifest['actions']:
            action.addItem(item['title'], item['id'])
        layout.addWidget(action)
        source = QPlainTextEdit()
        source.setPlaceholderText('粘贴要处理的文本')
        source.setAccessibleName('待处理文本')
        target = QPlainTextEdit()
        target.setReadOnly(True)
        target.setPlaceholderText('处理结果会显示在这里')
        target.setAccessibleName('处理结果')
        layout.addWidget(source, 1)
        layout.addWidget(target, 1)
        status = _plain(label('', 'muted', True))
        layout.addWidget(status)
        actions = box(horizontal=True)
        copy = button('复制结果', lambda: QApplication.clipboard().setText(target.toPlainText()), 'quiet')
        copy.setEnabled(False)

        def run():
            target.clear()
            copy.setEnabled(False)
            try:
                result = library.run(manifest['id'], action.currentData(), source.toPlainText())
            except (ValueError, OSError) as exc:
                status.setText(str(exc))
                return
            target.setPlainText(result)
            status.setText('处理完成。' if result else '处理完成，结果为空。')
            copy.setEnabled(bool(result))

        actions.addWidget(button('运行', run, 'primary'))
        actions.addWidget(copy)
        actions.addStretch()
        layout.addLayout(actions)
        self.setFocusProxy(source)
