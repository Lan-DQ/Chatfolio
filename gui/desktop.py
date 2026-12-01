from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import re
import sys
import traceback

from PySide6.QtCore import QObject, QSettings, QSize, Qt, QTimer, QUrl, Signal, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QGraphicsOpacityEffect, QMainWindow, QPlainTextEdit, QProgressBar, QScrollArea, QSplitter, QStackedWidget, QWidget

from gui.desktop_ai_guidance import UiGuidance
from gui.desktop_appearance import app_icon, appearance, apply_theme, nav_ink, palette, reduce_motion
from gui.desktop_assistant import AssistantPanel
from gui.desktop_motion import SlidingChoices
from gui.desktop_onboarding import Onboarding
from gui.desktop_help import HelpDialog
from gui.desktop_updates import UpdateChecker, UpdatePage
from gui.desktop_calendar import CalendarPage
from gui.desktop_chats import ChatsPage
from gui.desktop_data import DataPage
from gui.desktop_settings import ApiDialog, ConnectionDialog
from gui.desktop_personal import AppearanceDialog, ProfileDialog
from gui.desktop_plugins import PluginDialog, PluginHost
from gui.desktop_progress import ANALYSIS_PHASE, analysis_model_text, analysis_timeline, batch_context, batch_counts, lane_batch_caption, lane_caption, last_request_caption
from gui.desktop_theme_art import RailThemeArt
from gui.desktop_style import icon
from gui.desktop_widgets import box, button, label, refresh_button_icons
from workspace_updates import APP_VERSION
from workspace_plugins import HOST_PAGES


PAGES = (
    ("会话", "浏览群聊和联系人，查看消息并选择需要追踪或归档的会话。", "chat"),
    ("数据", "管理持续追踪、手动刷新和普通导出。", "data"),
    ("日程", "在月历查看安排，核对依据并确认待定事项。", "calendar"),
)
ERROR_REDACTION = re.compile(r"(?<![A-Fa-f0-9])(?:sk-[A-Za-z0-9_-]{8,}|[A-Fa-f0-9]{64})(?![A-Fa-f0-9])")


class Dispatch(QObject):
    finished = Signal(object, object, object)
    analysis_progress = Signal(object)
    assistant_progress = Signal(object, str)
    account_changed = Signal()


class MainWindow(QMainWindow):
    def __init__(self, service, startup=True):
        super().__init__()
        self.service = service
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wechat-workspace")
        self.read_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wechat-preview")
        self.pending_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wechat-pending")
        self.review_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wechat-review")
        self.ofm_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="wechat-ofm")
        self.assistant_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="chatfolio-assistant")
        self.analysis_dialog = None
        self.dispatch = Dispatch(self)
        self.dispatch.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.jobs = {}
        self.closing = False
        self.connection = {}
        self._connection_dialog = None
        self.onboarding = None
        self._notice_is_error = False
        self._page_motion = None
        self.setWindowTitle(f"Chatfolio {APP_VERSION.split('.', 1)[0]}")
        self._update_app_icon()
        self.resize(1270, 840)
        self.setMinimumSize(1060, 700)
        wrapper = QWidget()
        wrapper.setObjectName("workspace")
        frame = box(wrapper, horizontal=True, spacing=0)
        self.setCentralWidget(wrapper)
        frame.addWidget(self._rail())
        inner = QWidget()
        inner_layout = box(inner, margins=(23, 18, 23, 13), spacing=11)
        self.hero = QFrame()
        self.hero.setObjectName("pageBar")
        header = box(self.hero, horizontal=True, margins=(16, 5, 9, 5), spacing=13)
        self.title = label("", "pageTitle")
        header.addWidget(self.title)
        self.subtitle = label("", "muted", True)
        header.addWidget(self.subtitle, 1)
        self.connect_badge = button("连接微信", self.show_connection, "quiet", "link")
        header.addWidget(self.connect_badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        inner_layout.addWidget(self.hero)
        self.stacks = QStackedWidget()
        self._settings_panels = []
        self._main_page = 0
        self.chats = ChatsPage(self)
        self.stacks.addWidget(self.chats)
        self.data_page = DataPage(self)
        self.stacks.addWidget(self.data_page)
        self.calendar = CalendarPage(self)
        self.stacks.addWidget(self.calendar)
        self.plugin_host = PluginHost(getattr(service, 'data_root', None), controller=self)
        self.assistant_panel = None
        self.assistant_sidebar = QWidget()
        self.assistant_sidebar.setObjectName('pluginSidebar')
        self.assistant_sidebar.setMinimumWidth(300)
        self.assistant_layout = box(self.assistant_sidebar, margins=(10, 10, 12, 10), spacing=8)
        assistant_header = box(horizontal=True)
        assistant_header.addWidget(label('Chatfolio 助手', 'section'), 1)
        self.assistant_resume = button('回到新手教程', self.resume_onboarding, 'quiet')
        self.assistant_resume.hide()
        assistant_header.addWidget(self.assistant_resume)
        assistant_header.addWidget(button('收起', self.close_assistant, 'quiet'))
        self.assistant_layout.addLayout(assistant_header)
        self.assistant_sidebar.hide()
        self.stacks.currentChanged.connect(self._set_plugin_surface)
        self.dispatch.analysis_progress.connect(self.data_page.analysis_progress)
        self.dispatch.analysis_progress.connect(self._analysis_calendar_progress)
        self.dispatch.analysis_progress.connect(self._update_analysis_activity)
        self.analysis_calendar_timer = QTimer(self)
        self.analysis_calendar_timer.setSingleShot(True)
        self.analysis_calendar_timer.setInterval(200)
        self.analysis_calendar_timer.timeout.connect(self.calendar.reload)
        inner_layout.addWidget(self.stacks, 1)
        footer = box(horizontal=True)
        self.status = label("就绪", "small", True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        footer.addWidget(self.status, 1)
        self.assistant_launcher = button('AI 助手', self.open_assistant, 'quiet', 'chat')
        self.assistant_launcher.setToolTip('在右侧打开 Chatfolio 助手')
        footer.addWidget(self.assistant_launcher)
        footer.addWidget(self.plugin_host.page_launcher)
        footer.addWidget(self.plugin_host.launcher)
        self.update_checker = UpdateChecker(self)
        self.update_page = None
        self.update_checker.changed.connect(self._show_available_update)
        self.analysis_indicator = button("AI · 空闲", self.show_analysis_activity, "quiet")
        self.analysis_indicator.setVisible(hasattr(self.service, 'analysis_activity'))
        footer.addWidget(self.analysis_indicator)
        self.spinner = QProgressBar()
        self.spinner.setTextVisible(False)
        self.spinner.setRange(0, 0)
        self.spinner.setFixedWidth(85)
        self.spinner.hide()
        footer.addWidget(self.spinner)
        inner_layout.addLayout(footer)
        self.workspace_splitter = QSplitter(Qt.Orientation.Horizontal)
        # Wide calendar and settings pages can scroll when the user widens the assistant.
        workspace_view = QScrollArea()
        workspace_view.setWidgetResizable(True)
        workspace_view.setFrameShape(QFrame.Shape.NoFrame)
        workspace_view.setMinimumWidth(360)
        workspace_view.setWidget(inner)
        inner.setAutoFillBackground(False)
        workspace_view.viewport().setAutoFillBackground(False)
        self.workspace_splitter.addWidget(workspace_view)
        self.workspace_splitter.addWidget(self.plugin_host)
        self.workspace_splitter.addWidget(self.assistant_sidebar)
        self.workspace_splitter.setChildrenCollapsible(False)
        self.workspace_splitter.setSizes([920, 315, 345])
        self.workspace_splitter.setStretchFactor(0, 1)
        self.workspace_splitter.setStretchFactor(1, 0)
        self.workspace_splitter.setStretchFactor(2, 0)
        self.workspace_splitter.setHandleWidth(12)
        assistant_handle = self.workspace_splitter.handle(2)
        assistant_handle.setToolTip('左右拖动，调整助手宽度')
        grip = label('⋮', 'muted')
        grip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        box(assistant_handle).addWidget(grip)
        self.layout_settings = QSettings('Chatfolio', 'WindowLayout')
        self.workspace_splitter.splitterMoved.connect(self._remember_assistant_width)
        frame.addWidget(self.workspace_splitter, 1)
        self._set_plugin_surface(self.stacks.currentIndex())
        self.ui_guidance = UiGuidance(self)

        self._shortcuts()
        self.show_page(0)
        self.scheduler = QTimer(self)
        self.scheduler.setInterval(60_000)
        self.scheduler.timeout.connect(self.auto_refresh)
        self.scheduler.start()
        self.live_chat_timer = QTimer(self)
        self.live_chat_timer.setInterval(8_000)
        self.live_chat_timer.timeout.connect(self._poll_live_chats)
        self.live_chat_timer.start()
        self.activity_timer = QTimer(self)
        self.activity_timer.setInterval(1000)
        self.activity_timer.timeout.connect(self._update_analysis_activity)
        self.activity_timer.start()
        if startup:
            QTimer.singleShot(0, self.startup)
            QTimer.singleShot(440, self.maybe_onboard)
            QTimer.singleShot(2400, self._start_update_checks)

    @property
    def data_root(self):
        path = self.connection.get("data_root")
        if path:
            return str(path)
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
        return str(base / "data")

    def _rail(self):
        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(193)
        outer = box(rail, margins=(14, 21, 14, 14), spacing=8)
        mark = box(horizontal=True, spacing=8)
        logo = QWidget()
        logo.setObjectName("brandIcon")
        logo.setFixedSize(38, 38)
        mark_layout = box(logo)
        self.brand_logo = label()
        self.brand_logo.setPixmap(self.windowIcon().pixmap(38, 38))
        mark_layout.addWidget(self.brand_logo, alignment=Qt.AlignmentFlag.AlignCenter)
        mark.addWidget(logo)
        brand = box(spacing=0)
        brand.addWidget(label("Chatfolio", "brand"))
        brand.addWidget(label(f"微信会话手账 · {APP_VERSION.split('.', 1)[0]}", "railCaption"))
        mark.addLayout(brand)
        mark.addStretch()
        outer.addLayout(mark)
        outer.addSpacing(21)
        self.nav = []
        self.rail_icons = []
        self.nav_track = SlidingChoices(vertical=True, gap=8)
        for index, (title, _, symbol) in enumerate(PAGES):
            item = button(f"  {title}", lambda _, n=index: self.show_page(n), "nav")
            self.rail_icons.append((item, symbol))
            item.setCheckable(True)
            self.nav.append(item)
            self.nav_track.add(item)
        outer.addWidget(self.nav_track)
        self.rail_art = RailThemeArt()
        outer.addWidget(self.rail_art, 1)
        divider = QFrame()
        divider.setObjectName("railRule")
        outer.addWidget(divider)
        outer.addSpacing(5)
        self.account_label = label("尚未连接微信", "railMuted", True)
        outer.addWidget(self.account_label)
        details = button("  微信连接", self.show_connection, "nav")
        self.rail_icons.append((details, "link"))
        outer.addWidget(details)
        self.api_nav = button("  AI 与接口", self.show_api, "nav")
        self.rail_icons.append((self.api_nav, "settings"))
        outer.addWidget(self.api_nav)
        profile = self.profile_nav = button("  画像与记忆", self.show_profile, "nav")
        self.rail_icons.append((profile, "person"))
        outer.addWidget(profile)
        theme = button("  主题与动效", self.show_appearance, "nav")
        self.rail_icons.append((theme, "theme"))
        outer.addWidget(theme)
        plugins = button("  插件中心", self.show_plugins, "nav")
        self.rail_icons.append((plugins, "plugin"))
        outer.addWidget(plugins)
        help_button = button("  使用指南", self.show_help, "nav")
        self.rail_icons.append((help_button, "guide"))
        outer.addWidget(help_button)
        self.update_button = button('  软件更新', lambda: self.show_updates(refresh=False), 'nav')
        self.rail_icons.append((self.update_button, 'refresh'))
        outer.addWidget(self.update_button)
        return rail

    def _shortcuts(self):
        def shortcut(sequence, callback):
            action = QAction(self)
            action.setShortcut(QKeySequence(sequence))
            action.triggered.connect(callback)
            self.addAction(action)
        for n in range(3):
            shortcut(f"Ctrl+{n+1}", lambda _checked=False, index=n: self.show_page(index))
        shortcut("Ctrl+F", self._focus_search)
        shortcut("Ctrl+R", lambda: self.data_page.refresh() if self.connection.get("connected") else self.show_connection())

    def _focus_search(self):
        self.show_page(0)
        self.chats.search.setFocus()
        self.chats.search.selectAll()

    def present_panel(self, panel, finished=None):
        parent = panel.parentWidget()
        nested = bool(self._settings_panels and parent is self._settings_panels[-1])
        if not nested:
            self._dismiss_panels()
        if self._settings_panels and not nested:
            panel.deleteLater()
            return
        panel.setWindowFlags(Qt.WindowType.Widget)
        panel.setMinimumSize(0, 0)
        self._settings_panels.append(panel)
        self.stacks.addWidget(panel)
        self.stacks.setCurrentWidget(panel)
        self.hero.hide()

        def close(result):
            if panel not in self._settings_panels:
                return
            self._settings_panels.remove(panel)
            self.stacks.removeWidget(panel)
            if self._settings_panels:
                self.stacks.setCurrentWidget(self._settings_panels[-1])
            else:
                self.stacks.setCurrentIndex(self._main_page)
                self.hero.setVisible(self._main_page != 2)
            if finished:
                finished(result)
            panel.deleteLater()

        panel.finished.connect(close)
        panel.show()

    def _dismiss_panels(self):
        while self._settings_panels:
            panel = self._settings_panels[-1]
            panel.reject()
            if self._settings_panels and self._settings_panels[-1] is panel:
                break

    def show_page(self, index):
        self._dismiss_panels()
        if self._settings_panels:
            return
        self._main_page = index
        changed = self.stacks.currentIndex() != index
        self.stacks.setCurrentIndex(index)
        self.hero.setVisible(index != 2)
        self.title.setText(PAGES[index][0])
        self.subtitle.setText(PAGES[index][1])
        for n, item in enumerate(self.nav):
            item.setChecked(n == index)
        if index == 2:
            self.calendar.refresh_illustration()
        elif index == 0:
            self.chats.mascot.refresh()
        self.rail_art.update()
        tint = nav_ink()
        for item, symbol in self.rail_icons:
            item.setIcon(icon(symbol, tint))
            item.setIconSize(QSize(21, 21))
        self.nav_track.select(index)
        if index == 0:
            self.chats._queue_avatars()
        if index == 1:
            self.data_page.selection_changed()
            self.data_page.reload()
        if index == 2:
            self.calendar.reload()
        if changed:
            self._fade_page()

    def _fade_page(self):
        if self._page_motion:
            self._page_motion.stop()
            self._page_motion.deleteLater()
            self._page_motion = None
            self.stacks.setGraphicsEffect(None)
        if reduce_motion():
            return
        effect = QGraphicsOpacityEffect(self.stacks)
        effect.setOpacity(.77)
        self.stacks.setGraphicsEffect(effect)
        motion = QPropertyAnimation(effect, b"opacity", self)
        motion.setDuration(175)
        motion.setStartValue(.77)
        motion.setEndValue(1.)
        motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._page_motion = motion

        def finish():
            self._page_motion = None
            self.stacks.setGraphicsEffect(None)
            motion.deleteLater()

        motion.finished.connect(finish)
        motion.start()

    def _update_app_icon(self):
        artwork = app_icon()
        if artwork.isNull():
            artwork = icon("logo")
        QApplication.instance().setWindowIcon(artwork)
        self.setWindowIcon(artwork)
        if hasattr(self, "brand_logo"):
            self.brand_logo.setPixmap(artwork.pixmap(38, 38))

    def show_appearance(self):
        active = self.stacks.currentWidget()
        if isinstance(active, AppearanceDialog):
            return active
        dialog = AppearanceDialog(self)
        def apply(result):
            if result == QDialog.DialogCode.Accepted:
                apply_theme(dialog.theme.currentData(), dialog.reduced.isChecked(), save=True)
                self._update_app_icon()
                refresh_button_icons(self)
                self.data_page.refresh_theme()
                self.calendar.refresh_illustration()
                self.show_page(self._main_page)
                self.chats.refresh_theme()
            dialog.report_theme_result(result)
        self.present_panel(dialog, apply)
        return dialog if self.stacks.currentWidget() is dialog else None

    def show_profile(self, _checked=False, *, after=None, guided=False):
        account = self.account_id()
        if not hasattr(self.service, 'profile') or not account:
            self.notice('请先连接微信账号，再打开画像与记忆。', True)
            return False

        def edit(state):
            if account != self.account_id():
                if after:
                    after(False)
                return
            dialog = ProfileDialog(self, state['values'], state=state, account=account, guided=guided)
            def finished(result):
                if after:
                    after(True)
                if result != QDialog.DialogCode.Accepted:
                    return
                values = dialog.values()
                if not values:
                    return
                def save():
                    if account != self.account_id():
                        raise ValueError('账号已切换，请在对应账号下操作。')
                    self.service.save_profile(values)
                self.run('保存画像', save, lambda _: self.calendar.reload(), 'calendar-write:profile-save')
            self.present_panel(dialog, finished)

        def load():
            if hasattr(self.service, 'profile_workspace'):
                return self.service.profile_workspace(account)
            return {'values': self.service.profile()}
        def failed(message):
            self.notice(message, True)
            if after:
                after(False)
        if guided and 'profile-load' in self.jobs:
            return False
        return self.run('', load, edit, 'profile-load', failed)

    def run(self, title, fn, callback=None, channel="", error=None):
        if self.closing:
            return False
        if channel and channel in self.jobs:
            if title:
                self.notice("该操作正在进行。")
            else:
                self.jobs[channel]["again"] = (title, fn, callback, channel, error)
            return False
        job = channel or object()
        self.jobs[job] = {"title": title, "callback": callback, "error": error}
        if title:
            self.notice(f"{title}…")
            self.spinner.show()
        fast_reads = {"calendar", "tracks", "sessions", "preview", "avatars", "evidence", "api_settings", "profile-load", "assistant-evidence"}
        if isinstance(channel, str) and channel.startswith(('pending-local:', 'calendar-write:')):
            pool = self.pending_pool
        elif isinstance(channel, str) and channel.startswith("pending-review:"):
            pool = self.review_pool
        elif channel in ('api', 'assistant-verify') or isinstance(channel, str) and channel.startswith('ofm-'):
            pool = self.ofm_pool
        elif isinstance(channel, str) and (channel == 'chat-assistant' or channel.startswith('chat-assistant:')):
            pool = self.assistant_pool
        else:
            pool = self.read_pool if channel in fast_reads else self.pool
        future = pool.submit(fn)
        self.jobs[job]["future"] = future

        def completed(result):
            try:
                value = result.result()
            except Exception as exc:
                self.dispatch.finished.emit(job, None, exc)
            else:
                self.dispatch.finished.emit(job, value, None)

        future.add_done_callback(completed)
        if isinstance(channel, str) and channel.startswith('pending-review:'):
            self._update_analysis_activity()
        return True

    def _finished(self, job, value, error):
        pending = self.jobs.pop(job, {})
        if not any(item.get("title") for item in self.jobs.values()):
            self.spinner.hide()
        if self.closing:
            if not self.jobs:
                self.close()
            return
        title = pending.get("title")
        if error:
            error_text = ERROR_REDACTION.sub("[已隐藏凭据]", str(error))
            message = f"{title}失败 · {error_text}" if title else error_text
            self.notice(message or type(error).__name__, True)
            handler = pending.get("error")
            if handler:
                handler(error_text)
        else:
            if title:
                self.notice(f"{title}完成")
            handler = pending.get("callback")
            if handler:
                try:
                    handler(value)
                except Exception as exc:
                    self.notice(f"界面更新失败 · {exc}", True)
                    traceback.print_exc()
        if pending.get("again"):
            self.run(*pending["again"])
        if isinstance(job, str) and job.startswith('pending-review:'):
            self._update_analysis_activity()

    def notice(self, text, error=False):
        text = ERROR_REDACTION.sub('[已隐藏凭据]', str(text))
        self.status.setText(text)
        self.status.setToolTip(text)
        if error != self._notice_is_error:
            self.status.setObjectName("error" if error else "small")
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
            self._notice_is_error = error

    def startup(self):
        self.run("", self.service.connection_info, self._startup_info, "connection")

    def maybe_onboard(self):
        preferences = getattr(self.service, 'preferences', None)
        if (not self.closing and preferences is not None
                and preferences.get('onboarding_seen_version') != self.onboarding_version()):
            if 'connection' in self.jobs or self._connection_dialog or QApplication.activeModalWidget():
                QTimer.singleShot(650, self.maybe_onboard)
            else:
                self.show_onboarding()

    def onboarding_version(self):
        return f'v{APP_VERSION}'

    def show_onboarding(self):
        if self.onboarding is None:
            self.onboarding = Onboarding(self)
        self.close_assistant()
        self.assistant_resume.hide()
        self.onboarding.start()

    def resume_onboarding(self):
        self.close_assistant()
        if self.onboarding:
            self.onboarding.resume()

    def show_plugins(self):
        active = self.stacks.currentWidget()
        if isinstance(active, PluginDialog):
            return active
        dialog = PluginDialog(self)
        self.present_panel(dialog)
        return dialog if self.stacks.currentWidget() is dialog else False

    def assistant_ready(self):
        ready = getattr(self.service, 'assistant_ready', None)
        return bool(ready and ready())

    def assistant_configured(self):
        routes = getattr(self.service, 'analysis_routes', None)
        return bool(routes and routes())

    def refresh_assistant_readiness(self):
        if self.assistant_panel:
            self.assistant_panel.refresh_readiness()
        if self.onboarding and self.onboarding.isVisible():
            self.onboarding.refresh()

    def verify_assistant_readiness(self):
        verify = getattr(self.service, 'verify_assistant_connection', None)
        if not verify or self.assistant_ready() or not self.assistant_configured() or 'assistant-verify' in self.jobs:
            return
        def checked(ready):
            if not ready:
                self.notice('暂未接通 AI。请在「AI 与接口」测试连接或更换路由。', True)
            self.refresh_assistant_readiness()
        self.run('验证已设置的 AI', verify, checked, 'assistant-verify', lambda _: checked(False))
        self.refresh_assistant_readiness()

    def open_assistant(self, *, from_onboarding=False):
        if self.assistant_panel is None:
            self.assistant_panel = AssistantPanel(self)
            self.assistant_layout.addWidget(self.assistant_panel, 1)
        if from_onboarding:
            self.assistant_resume.show()
            if not self.assistant_panel.turns and not self.assistant_panel.prompt.text():
                self.assistant_panel.prompt.setText('教我怎么连接微信，再追踪一个群')
        self.plugin_host.hide()
        was_hidden = self.assistant_sidebar.isHidden()
        self.assistant_sidebar.show()
        if was_hidden:
            available = self.workspace_splitter.width() - self.workspace_splitter.handleWidth()
            default_width = min(440, round(available * 0.36))
            preferred = self.layout_settings.value('assistantWidth', default_width, type=int)
            self.workspace_splitter.setSizes([max(1, available - preferred), 0, preferred])
        self.verify_assistant_readiness()
        self.refresh_assistant_readiness()
        if self.assistant_ready():
            self.assistant_panel.setFocus()
        else:
            self.assistant_panel.setup_button.setFocus()

    def _remember_assistant_width(self, _position, index):
        if index == 2 and self.assistant_sidebar.isVisible():
            self.layout_settings.setValue('assistantWidth', self.assistant_sidebar.width())

    def close_assistant(self):
        if self.assistant_panel is not None:
            self.assistant_panel.stop_plugin_tour()
        self.assistant_sidebar.hide()
        guidance = getattr(self, 'ui_guidance', None)
        if guidance:
            guidance.clear()

    def _set_plugin_surface(self, index):
        self.plugin_host.set_page(HOST_PAGES[index] if 0 <= index < len(HOST_PAGES) else None)

    def _start_update_checks(self):
        if not self.closing:
            self.update_checker.check()
            self.update_checker.schedule.start()

    def _show_available_update(self):
        tag = self.update_checker.tag
        self.update_button.setText('  软件更新 · 有新版' if tag else '  软件更新')
        self.update_button.setToolTip(f'GitHub 已发布 {tag}' if tag else f'当前版本 v{APP_VERSION}')

    def show_updates(self, *, parent=None, refresh=True):
        if self.update_page is not None:
            self.stacks.setCurrentWidget(self.update_page)
            if refresh:
                self.update_checker.check()
            return
        page = self.update_page = UpdatePage(parent or self, self.update_checker, refresh=refresh)
        self.present_panel(page, self._close_update_page)

    def _close_update_page(self, _):
        self.update_page = None

    def show_help(self):
        dialog = HelpDialog(self)
        def navigate(result):
            if result != QDialog.DialogCode.Accepted:
                return
            target = dialog.destination
            if target == 'connection':
                self.show_connection()
            elif target == 'api':
                self.show_api()
            elif target == 'profile':
                self.show_profile()
            elif target == 'plugins':
                self.show_plugins()
            elif target == 'assistant':
                self.open_assistant()
            else:
                self.show_page({'chats': 0, 'tracking': 1, 'archive': 1, 'calendar': 2}[target])
                if target in ('tracking', 'archive'):
                    self.data_page.show_tab(int(target == 'archive'))

        self.present_panel(dialog, navigate)

    def finish_onboarding(self):
        self.assistant_resume.hide()
        preferences = getattr(self.service, 'preferences', None)
        if preferences is not None:
            try:
                preferences.update(onboarding_seen=True, onboarding_seen_version=self.onboarding_version())
            except OSError:
                self.notice('无法保存教程状态，请检查数据目录权限。', True)

    def _startup_info(self, info):
        self.apply_connection(info)
        if info.get("connected"):
            return
        account = info.get("account") or {}
        if isinstance(account, str):
            account = next((row for row in info.get("accounts", []) if row["id"] == (info.get("account_id") or account) or row["path"] == account), {"path": account})
        if not account and len(info.get("accounts", [])) == 1:
            account = info["accounts"][0]
        if account.get("path") and (account.get("has_key") or info.get("has_key")):
            self.run("连接微信数据库", lambda: self.service.connect(account["path"]), self.apply_connection, "connection")
        elif not info.get("accounts"):
            self.run("", self.service.discover, self._discovered, "connection")

    def _discovered(self, info):
        self.apply_connection(info)
        accounts = info.get("accounts") or []
        if len(accounts) == 1 and (accounts[0].get("has_key") or info.get("has_key")):
            self.run("连接微信数据库", lambda: self.service.connect(accounts[0]["path"]),
                     self.apply_connection, "connection")

    def apply_connection(self, info):
        previous = self.account_id()
        self.connection = info or {}
        current = self.account_id()
        connected = bool(self.connection.get("connected"))
        account = self.connection.get("account") or {}
        if isinstance(account, str):
            account = next((item for item in self.connection.get("accounts", []) if item["id"] == current or item["path"] == account), {"label": Path(account).name})
        name = account.get("label") or account.get("id") or "本机微信"
        self.account_label.setText(name if connected else "尚未连接微信")
        for badge in (self.connect_badge, self.calendar.connection_badge):
            badge.setText("微信已连接" if connected else "连接微信")
            badge.setToolTip(f"切换账号 · {name}" if connected else "连接本机微信数据库")
        if self.onboarding and self.onboarding.isVisible():
            self.onboarding.refresh()
        if current != previous:
            self.chats.reset()
            self.data_page.reset()
            self.calendar.reset()
            self.dispatch.account_changed.emit()
        if connected:
            self.reload_sessions()
            self.auto_refresh()
        else:
            self.chats.clear_preview()
        if self.stacks.currentIndex() == 1:
            self.data_page.reload()
        elif self.stacks.currentIndex() == 2:
            self.calendar.reload()

    def account_id(self):
        info = self.connection.get("account")
        return self.connection.get("account_id") or (info.get("id") if isinstance(info, dict) else info)

    def show_connection(self, _checked=False, *, guided=False, after=None):
        if self._connection_dialog:
            dialog = self._connection_dialog
            if guided and self.stacks.currentWidget() is dialog:
                if after and after not in self._connection_listeners:
                    self._connection_listeners.append(after)
                dialog.show_setup_guide()
                return True
            return False
        if "connection" in self.jobs:
            self.notice("正在检测或连接微信，请稍候。")
            return False
        dialog = ConnectionDialog(self, guided=guided)
        self._connection_dialog = dialog
        listeners = self._connection_listeners = [after] if after else []
        def finished(_):
            self._connection_dialog = None
            self._connection_listeners = []
            for callback in listeners:
                callback()
        self.present_panel(dialog, finished)
        return True

    def show_api(self, _checked=False, *, after=None, guided=False, route_goal='', opened=None, still_current=None,
                 progress=None):
        def outcome(success, message):
            if opened and (still_current is None or still_current()):
                opened(success, message)

        def apply_goal(dialog):
            dialog.start_route_guide(route_goal, progress)
            if route_goal == 'manage':
                dialog._show_routes()
            page = self.stacks.currentWidget()
            expected = '备用路由' if route_goal == 'manage' else 'AI 与接口'
            success = page is not None and page.windowTitle() == expected
            outcome(success, f'已打开「{expected}」。' if success else f'未能打开「{expected}」。请关闭当前设置后重试。')

        if route_goal:
            if still_current is not None and not still_current():
                return False
            current = self.stacks.currentWidget()
            if isinstance(current, ApiDialog):
                apply_goal(current)
                return True
            if current is not None and current.windowTitle() == '备用路由':
                manage = route_goal == 'manage'
                outcome(manage, '「备用路由」已打开。' if manage else '请先关闭备用路由列表，再回到「AI 与接口」继续配置。')
                return manage
            if 'api_settings' in self.jobs:
                outcome(False, '已有一次 AI 设置正在打开。页面出现后可以继续配置。')
                return False

        def show(settings):
            if still_current is not None and not still_current():
                return
            dialog = ApiDialog(self, settings, guided=guided)
            self.present_panel(dialog, lambda _: after(self.assistant_ready()) if after else None)
            if route_goal:
                if self.stacks.currentWidget() is dialog:
                    apply_goal(dialog)
                else:
                    outcome(False, '未能打开「AI 与接口」。请先处理当前页面，再说「打开 AI 设置」。')

        def failed(message):
            self.notice(message, True)
            outcome(False, f'未能打开「AI 与接口」 · {message}')
            if after:
                after(False)
        if guided and 'api_settings' in self.jobs:
            self.notice('正在读取 AI 设置，请稍候。')
            return False
        return self.run("", self.service.api_settings, show, "api_settings", failed)

    def show_analysis_activity(self):
        if self.analysis_dialog is None:
            dialog = self.analysis_dialog = QDialog(self)
            dialog.setWindowTitle('AI 分析状态')
            dialog.resize(675, 490)
            layout = box(dialog, margins=(22, 18, 22, 18), spacing=12)
            self.activity_heading = label('', 'large')
            self.activity_details = label('', 'muted', True)
            self.activity_details.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.activity_heading)
            layout.addWidget(self.activity_details)
            layout.addWidget(label('最近步骤', 'section'))
            self.activity_timeline = QPlainTextEdit()
            self.activity_timeline.setReadOnly(True)
            self.activity_timeline.setAccessibleName('最近分析步骤')
            self.activity_timeline.setPlaceholderText('本轮的请求、回复和处理步骤会显示在这里。')
            layout.addWidget(self.activity_timeline, 1)
            layout.addWidget(button('关闭', dialog.close, 'quiet'))
            dialog.finished.connect(lambda _: self._close_analysis_activity(dialog))
            dialog.show()
        self._update_analysis_activity()
        self.analysis_dialog.raise_()
        self.analysis_dialog.activateWindow()

    def _close_analysis_activity(self, dialog):
        self.analysis_dialog = None
        dialog.deleteLater()

    def _analysis_calendar_progress(self, state):
        if (state.get('phase') == 'committed' and self.stacks.currentIndex() == 2
                and not self.analysis_calendar_timer.isActive()):
            self.analysis_calendar_timer.start()

    def _update_analysis_activity(self, snapshot=None):
        if not hasattr(self.service, 'analysis_activity'):
            return
        state = snapshot if snapshot is not None else self.service.analysis_activity()
        phase = state.get('phase')
        inflight = state.get('inflight')
        counts = state.get('batch_progress') or {}
        caption = ANALYSIS_PHASE.get(phase, '空闲')
        if phase == 'idle' and {'refresh', 'tracking'}.intersection(self.jobs):
            caption = '分析排队中'
        lanes = sorted(state.get('lanes', ()), key=lambda lane: lane.get('lane', 0))
        if len(lanes) > 1:
            waiting = sum(lane.get('inflight') is not None for lane in lanes)
            caption = f'{len(lanes)} 路处理中'
            if waiting < len(lanes):
                caption += f' · {len(lanes) - waiting} 路处理资料'
            if waiting:
                caption += f' · {waiting} 路等回复'
        elif lanes:
            caption = f"{analysis_model_text(lanes[0])} · {lane_caption(lanes[0])}"
        followups = state.get('followups') or ()
        pending_prefix = f'pending-review:{self.account_id()}:'
        queued_followup = any(isinstance(job, str) and job.startswith(pending_prefix) for job in self.jobs)
        if followups:
            caption = (f'{caption} · 同时复核待定' if lanes else
                       f'待定复核 · {analysis_model_text(followups[0])} · {lane_caption(followups[0])}')
        elif queued_followup:
            caption = f'{caption} · 待定复核排队' if lanes else '待定复核排队中'
        self.analysis_indicator.setText('AI · ' + caption)
        if state.get('last_request') and not state['last_request'].get('success'):
            last_status = '请求超时' if state['last_request'].get('timed_out') else '请求失败'
            if lanes and lanes[0].get('inflight') is not None:
                caption += f' · 上次{last_status}'
                self.analysis_indicator.setText('AI · ' + caption)
        self.data_page.set_analysis_lanes(state)
        if self.analysis_dialog is None:
            return
        details = list(filter(None, (batch_counts(counts), batch_context(counts))))
        if counts.get('held'):
            details.extend(self.data_page.held_batch_notes())
            if not state.get('requests') and not lanes:
                details.append('本轮尚未向模型发起请求。「继续挂起批次」可从保存的位置恢复。')
        if switch := state.get('route_switch'):
            details.append(f"{switch['reason']}。{switch['from']} → {switch['to']}")
        for index, lane in enumerate(lanes):
            route = f" · 路由 {lane['route']} / {lane['route_total']}" if lane.get('route_total', 0) > 1 else ''
            row = f"路线 {lane.get('lane', index) + 1} · {lane['title']} · {analysis_model_text(lane)} · {lane_caption(lane)}{route}"
            details.append(' · '.join(filter(None, (row, lane_batch_caption(lane)))))
        for item in followups:
            details.append(f"待定 · {item['title']} · {analysis_model_text(item)} · {lane_caption(item)}")
            if item['request_count']:
                details.append(f"当前待定已发出 {item['request_count']} 次请求。")
        if queued_followup and not followups:
            details.append('待定事项已进入复核队列。')
        if state.get('requests'):
            details.append(f"本轮已发出 {state['requests']} 次请求 · 返回 {state.get('replies', 0)} 次"
                           f" · 失败 {state.get('failed', 0)} 次")
            if state.get('reported'):
                details.append(f"已回报输入 {state['input_tokens']:,} · 输出 {state['output_tokens']:,} Token")
            if request := state.get('last_request'):
                details.append(f"最后完成请求 · {last_request_caption(request)}")
        if inflight is not None:
            details.append('当前请求完成后更新 Token。')
        if wait := state.get('wait'):
            until = datetime.fromtimestamp(wait['until']).strftime('%m/%d %H:%M:%S')
            details.append(f"{wait['reason']}。{until} 后自动尝试，剩余进度已保留。")
        self.activity_heading.setText(caption)
        self.activity_details.setText('\n'.join(details) or '当前没有分析请求。')
        timeline = analysis_timeline(state)
        if self.activity_timeline.toPlainText() != timeline:
            self.activity_timeline.setPlainText(timeline)

    def open_folder(self, path=None):
        folder = Path(path or self.data_root)
        if folder.is_file():
            folder = folder.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.notice(f"无法打开目录 · {exc}", True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.resolve()))):
            self.notice(f"无法打开目录 · {folder}", True)

    def _poll_live_chats(self):
        if (not self.connection.get('connected') or 'connection' in self.jobs
                or 'sessions' in self.jobs or not hasattr(self.service, 'poll_live_sessions')):
            return
        account = self.account_id()

        def loaded(rows):
            if account != self.account_id() or not self.connection.get('connected'):
                return
            if rows is not None:
                self.chats._load_sessions(account, rows)
            chat = self.chats.active_session
            if chat and self.stacks.currentIndex() == 0 and 'preview' not in self.jobs:
                bar = self.chats.messages.verticalScrollBar()
                if not self.chats.preview_is_older and bar.maximum() - bar.value() <= 16:
                    self.chats._request_preview(chat, live=True)

        self.run('', self.service.poll_live_sessions, loaded, 'sessions', lambda _: None)

    def auto_refresh(self):
        if not self.connection.get("connected") or "refresh" in self.jobs or "connection" in self.jobs:
            return
        self.run("", lambda: self.analysis_call(self.service.refresh, force=False), self.refreshed, "refresh")

    def analysis_call(self, method, *args, **kwargs):
        if hasattr(self.service, 'analysis_paused'):
            kwargs['progress'] = self.dispatch.analysis_progress.emit
        return method(*args, **kwargs)

    def refreshed(self, result):
        result = result or {}
        self.data_page.finish_analysis_progress(result)
        if 'recheck_batches' in result or any(result.get(key) for key in
                ('synced', 'added', 'events', 'analyzed', 'errors', 'operations', 'analysis_wait', 'route_switches')):
            self.data_page.show_refresh_result(result)
        counts = []
        if 'recheck_batches' in result:
            count = result['recheck_batches']
            counts.append(f'复查 {count} 批' if count else '这个范围里没有已分析的批次')
        for key, description in (("synced", "会话"), ("added", "新增"), ("events", "消息变更"),
                                 ("analyzed", "已分析"), ("created", "新日程"),
                                 ("updated", "修订"), ("pending_batches", "待分析批次"), ("errors", "异常")):
            number = result.get(key)
            if isinstance(number, (int, list)):
                number = number if isinstance(number, int) else len(number)
                if number:
                    counts.append(f"{description} {number}")
        operations = result.get("operations") or []
        if operations:
            counts.append(f"日程操作 {len(operations)}")
        if result.get("errors"):
            self.notice("刷新部分完成  ·  " + "  ·  ".join(counts) + "\n" + "\n".join(result["errors"][:4]), True)
        elif wait := result.get('analysis_wait'):
            when = datetime.fromtimestamp(wait['until']).strftime('%m/%d %H:%M')
            self.notice(f"{wait['reason']} · {when} 后自动重试 · 剩余 {result['pending_batches']} 批")
        elif counts:
            self.notice(("分析已暂停" if result.get('analysis_paused') else "刷新完成") + "  ·  " + "  ·  ".join(counts))
            self.reload_sessions()
        if self.stacks.currentIndex() == 1:
            self.data_page.reload()
        if self.stacks.currentIndex() == 2:
            self.calendar.reload()

    def reload_sessions(self):
        self.chats.reload()

    def selected_sessions(self):
        return self.chats.selected_sessions()

    def select_sessions(self):
        self.show_page(0)
        self.notice("点会话左边的方框选择。选好后回到「数据」。")
        self.chats.search.setFocus()

    def closeEvent(self, event):
        self.update_checker.stop()
        self.live_chat_timer.stop()
        self.plugin_host.dispose()
        if self.assistant_panel:
            self.assistant_panel.dispose()
        if self.jobs:
            if not self.closing:
                self.closing = True
                self.scheduler.stop()
                if hasattr(self.service, "request_stop"):
                    self.service.request_stop()
                for item in self.jobs.values():
                    item["future"].cancel()
                self.hide()
            event.ignore()
            return
        self.closing = True
        self.scheduler.stop()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.read_pool.shutdown(wait=True, cancel_futures=True)
        self.pending_pool.shutdown(wait=True, cancel_futures=True)
        self.review_pool.shutdown(wait=True, cancel_futures=True)
        self.ofm_pool.shutdown(wait=True, cancel_futures=True)
        self.assistant_pool.shutdown(wait=True, cancel_futures=True)
        if hasattr(self.service, "close"):
            self.service.close()
        event.accept()


def main(service=None):
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("WeChatExportPlus")
    app.setApplicationDisplayName("Chatfolio")
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("WeChatExportPlus")
    app.setStyle("Fusion")
    apply_theme(*appearance())
    if service is None:
        from workspace_service import WorkspaceService
        service = WorkspaceService()
    window = MainWindow(service)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
