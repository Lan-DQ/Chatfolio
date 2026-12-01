"""Step-by-step local lessons in the assistant sidebar."""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFrame

from gui.desktop_ai_guidance import style_guide_bubble
from gui.desktop_widgets import box, button, label


TRACK_STEPS = (
    ('tracking.select', '点击「选择会话」，勾选一个要追踪的群。选好后引导会回到数据页。'),
    ('tracking.scope', '在「首次读取范围」选择从哪天开始读。选好后引导会标出「开启追踪」。'),
    ('tracking.start', '确认所选会话和范围，再点「开启追踪」。数据页会显示同步和分析进度。'),
)

OVERVIEW_STEPS = (
    ('先接入 AI', 'api',
     '你的 AI 已经接通。打开「AI 与接口」看看，换模型、测试连接和备用路由都在这里。'),
    ('连接本机微信', 'connection',
     '要读会话，先从「微信连接」选本机微信账号。已有连接和密钥可以直接沿用。'),
    ('找到会话', 'chats.search',
     '在这里搜群名或标签。输好后按回车，或直接点击一条会话预览。'),
    ('选择要追踪的会话', 'tracking.select',
     '点「选择会话」进入会话列表，我会提示你勾选哪一处。'),
    ('区分刷新和复查', 'tracking.refresh',
     '「全部刷新」同步新增消息，「全部复查」重新检查已分析内容。可点「下一步」直接继续，也可以先试一次刷新。'),
    ('查看或新建日程', 'calendar.new',
     '点「新建事项」后我会带你填表，也可以在月历中选一天看安排。'),
    ('处理待定事项', 'pending',
     '信息不足的事项会留在「待定」。可以先看依据，再选方案、补充回答，或决定不加入日历。'),
    ('补充画像与记忆', 'profile',
     '在这里补充班级或偏好，帮助判断通知和你是否有关。也可以先留空。'),
    ('查看 AI 用量', 'tracking.usage',
     '「用量与路由」会把 AI 助手、追踪分析和连接测试的 Token 分开显示。'),
    ('插件和使用指南', 'plugins',
     '在「插件中心」安装或更新工具。忘了某个按钮怎么用，可以从左侧「使用指南」搜索。'),
)


def _selection_tip(chats):
    if chats.model.rowCount():
        return 'chats.list', '勾选目标会话左边的方框。选好后我会带你回到数据页。'
    if chats.rows:
        return 'chats.search', '当前筛选下没有会话。换个关键词或清除筛选，再勾选要追踪的会话。'
    return 'chats.search', '列表里暂时没有可选会话。等会话加载出来后再勾选，或检查微信连接。'


class OverviewTour(QFrame):
    def __init__(self, panel, turn):
        super().__init__(panel)
        self.setObjectName('assistantOverviewGuide')
        style_guide_bubble(self)
        self.panel = panel
        self.host = panel.host
        self.turn = turn
        self.index = max(0, min(turn.get('overview_step', 0), len(OVERVIEW_STEPS) - 1))
        self._watching = []
        self._pointing = False
        self._showing_tracking_list = False
        self._showing_connection = False
        self._refresh_waiting = False
        self._schedule_report = self._schedule_progress
        self._advance_timer = QTimer(self, singleShot=True, interval=450)
        self._advance_timer.timeout.connect(self._advance_after_action)
        body = box(self, margins=(10, 8, 10, 8), spacing=5)
        self.heading = label('', 'section')
        self.detail = label('', 'muted', True)
        self.heading.setAccessibleName('全程导览进度')
        body.addWidget(self.heading)
        body.addWidget(self.detail)
        actions = box(horizontal=True, spacing=4)
        self.back = button('上一步', self.previous, 'quiet')
        self.locate = button('指给我看', self.point, 'quiet')
        self.next = button('下一步', self.advance, 'primary')
        self.exit = button('结束', self.end, 'quiet')
        for control in (self.back, self.locate, self.next, self.exit):
            actions.addWidget(control)
        body.addLayout(actions)

    def show_step(self):
        self._stop_observing()
        self._showing_tracking_list = False
        self._showing_connection = False
        self._refresh_waiting = False
        title, _, instruction = OVERVIEW_STEPS[self.index]
        self.heading.setText(f'全程导览 · 第 {self.index + 1} / {len(OVERVIEW_STEPS)} 步')
        self.detail.setText(f'{title}。{instruction}')
        self.back.setEnabled(self.index > 0)
        self.next.setText('完成' if self.index == len(OVERVIEW_STEPS) - 1 else '下一步')
        self.turn['overview_step'] = self.index
        self.panel._save_conversations()
        self.point()
        self._observe_step()
        self.panel._update_suggestion()

    def point(self):
        _, target, instruction = OVERVIEW_STEPS[self.index]
        if (target == 'tracking.select' and self._showing_tracking_list
                and self.host.stacks.currentWidget() is self.host.chats):
            target, instruction = _selection_tip(self.host.chats)
        self._point_at(target, instruction)

    def _point_at(self, target, instruction):
        self._pointing = True
        try:
            self.host.ui_guidance.apply({'kind': 'ui_guide', 'operation': 'callout',
                                     'target': target, 'message': instruction})
        finally:
            self._pointing = False

    @property
    def waiting_for_connection(self):
        return self.index == 1 and self.turn.get('overview_step') == 1

    def _watch(self, signal, ready=None, handler=None):
        def check(*args):
            if self.isVisible() and not self._pointing and (ready is None or ready()):
                if handler is None:
                    self._mark_step_done()
                else:
                    handler(*args)
        signal.connect(check)
        self._watching.append((signal, check))

    def _mark_step_done(self, message='这一步已完成，正在带你进入下一步…'):
        self.detail.setText(message)
        if not self._advance_timer.isActive():
            self._advance_timer.start()

    def _observe_step(self):
        host = self.host
        _, target, _ = OVERVIEW_STEPS[self.index]
        page = {'api': 'AI 与接口', 'profile': '画像与记忆',
                'tracking.usage': '用量与路由', 'plugins': '插件中心'}.get(target)
        if page:
            def page_ready():
                active = host.stacks.currentWidget()
                return active is not None and active.windowTitle() == page
            self._watch(host.stacks.currentChanged, page_ready)
        elif target == 'connection':
            self._watch(host.stacks.currentChanged, handler=self._connection_navigation)
        elif target == 'chats.search':
            self._watch(host.chats.search.returnPressed, handler=self._search_entered)
            self._watch(host.chats.session_list.clicked)
        elif target == 'tracking.select':
            self._watch(host.stacks.currentChanged, lambda: host.stacks.currentWidget() is host.chats,
                        self._tracking_list_opened)
            self._watch(host.chats.model.modelReset, handler=self._tracking_list_changed)
            self._watch(host.chats.selection_edited, lambda: bool(host.selected_sessions()))
        elif target == 'tracking.refresh':
            self._watch(host.data_page.refresh_submitted, handler=self._refresh_started)
            self._watch(host.data_page.refresh_result, handler=self._refresh_finished)
        elif target == 'calendar.new':
            host.calendar.create_event_guide = self._schedule_report
            self._watch(host.calendar.day_picked)
            self._watch(host.calendar.event_saved)
        elif target == 'pending':
            self._watch(host.calendar.tabs[1].clicked)

    def _stop_observing(self):
        if self.host.calendar.create_event_guide is self._schedule_report:
            self.host.calendar.create_event_guide = None
        self._advance_timer.stop()
        for signal, handler in self._watching:
            signal.disconnect(handler)
        self._watching.clear()

    def _connection_navigation(self, _):
        dialog = self.host._connection_dialog
        if dialog is not None and self.host.stacks.currentWidget() is dialog:
            if self.host.connection.get('connected'):
                self._mark_step_done('已确认微信连接，正在带你查看会话…')
            else:
                self._showing_connection = True
                dialog.show_setup_guide()
                self.detail.setText('微信连接已打开。按页面气泡完成账号验证，成功后我会继续带你。')
        elif self._showing_connection and not self.host.connection.get('connected'):
            self._showing_connection = False
            QTimer.singleShot(0, self, self._connection_closed)

    def _connection_closed(self):
        if (not self.isVisible() or not self.waiting_for_connection
                or self.host.connection.get('connected') or self.host._connection_dialog is not None):
            return
        message = '已关闭连接页面，微信尚未连接。重新打开「微信连接」可以继续验证。'
        self.detail.setText(message)
        self._point_at('connection', message)

    def _search_entered(self):
        chats = self.host.chats
        if not chats.search.text().strip():
            self.detail.setText('请输入群名或标签，按回车，或直接点击一条会话。')
        elif not chats.model.rowCount():
            message = '这个关键词没有匹配的会话。可以换个词，或清除筛选后再找。'
            self.detail.setText(message)
            self._point_at('chats.search', message)
        else:
            self._mark_step_done()

    def _tracking_list_changed(self):
        if self._showing_tracking_list:
            QTimer.singleShot(0, self, self._tracking_list_opened)

    def _tracking_list_opened(self, *_):
        if (not self.isVisible() or OVERVIEW_STEPS[self.index][1] != 'tracking.select' or self._advance_timer.isActive()
                or self.host.stacks.currentWidget() is not self.host.chats):
            return
        self._showing_tracking_list = True
        target, instruction = _selection_tip(self.host.chats)
        self.detail.setText(instruction)
        self._point_at(target, instruction)

    def _refresh_started(self):
        self._refresh_waiting = True
        self.detail.setText('已开始刷新，正在等待同步和分析结果。')

    def _refresh_finished(self, result, error):
        if not self._refresh_waiting:
            return
        self._refresh_waiting = False
        if error or result.get('errors'):
            message = '本次刷新有异常。请查看数据页的结果或底部提示，再重试「全部刷新」。'
        elif result.get('coalesced'):
            message = '有一轮刷新正在运行。等它结束后，可以再试「全部刷新」。'
        elif result.get('analysis_wait') or result.get('analysis_paused') or result.get('pending_batches'):
            message = '刷新已返回，仍有批次待分析。可以先看数据页进度，再点「下一步」继续导览。'
        else:
            self._mark_step_done('刷新已完成，正在带你进入下一步…')
            return
        self.detail.setText(message)
        self._point_at('tracking.refresh', message)

    def _schedule_progress(self, stage, message):
        if (not self.isVisible() or self.panel.feature_workflow is not self
                or self.turn.get('overview_step') != self.index
                or OVERVIEW_STEPS[self.index][1] != 'calendar.new'):
            return
        self.detail.setText(message)
        if stage in ('cancelled', 'failed'):
            self.host.calendar.create_event_guide = self._schedule_report
            self.point()

    def _advance_after_action(self):
        if self.isVisible() and self.panel.feature_workflow is self:
            self.advance()

    def previous(self):
        if self.index:
            self.index -= 1
            self.show_step()

    def advance(self):
        if self.index == len(OVERVIEW_STEPS) - 1:
            self.finish('导览已完成。接下来可以让我带你新建日程，或者直接问怎么查会话。')
            return
        self.index += 1
        self.show_step()

    def end(self):
        self.finish('已结束本次导览。想再看一遍时，对我说「带我过一遍这个软件」。')

    def finish(self, message):
        self._stop_observing()
        self.host.ui_guidance.clear()
        self.turn.update(overview_step=-1, note=message)
        self.panel._save_conversations()
        self.panel._paint()
        self.heading.setText(message.split('。', 1)[0])
        self.panel._update_suggestion()
        self.detail.hide()
        for control in (self.back, self.locate, self.next, self.exit):
            control.hide()

    def closeEvent(self, event):
        self._stop_observing()
        self.host.ui_guidance.clear()
        super().closeEvent(event)


class Workflow(QFrame):
    def __init__(self, panel, name, turn):
        super().__init__(panel)
        self.setObjectName('assistantTaskGuide')
        style_guide_bubble(self)
        self.panel = panel
        self.host = panel.host
        self.name = name
        self.turn = turn
        self.steps = (('connection',) if name == 'connect' else
                      ('connection', 'tracking') if name == 'connect-track' or not self.host.connection.get('connected')
                      else ('tracking',))
        self.index = 0
        self.tracking_index = 0
        self.done = False
        self._tracking_waiting = False
        body = box(self, margins=(10, 8, 10, 8), spacing=5)
        self.heading = label('', 'section')
        self.detail = label('', 'muted', True)
        body.addWidget(self.heading)
        body.addWidget(self.detail)
        actions = box(horizontal=True)
        self.locate = button('指给我看', self.point, 'quiet')
        self.next = button('下一步', self.advance, 'primary')
        actions.addWidget(self.locate)
        actions.addWidget(self.next)
        actions.addWidget(button('结束', self.end, 'quiet'))
        body.addLayout(actions)
        self.host.stacks.currentChanged.connect(self._page_changed)
        self.host.chats.model.modelReset.connect(self._chat_results_changed)
        self.host.chats.selection_edited.connect(self._selection_edited)
        scope = self.host.data_page.track_scope
        scope.mode.activated.connect(self._scope_edited)
        scope.days.editingFinished.connect(self._scope_edited)
        scope.date.editingFinished.connect(self._scope_edited)
        self.host.data_page.tracking_submitted.connect(self._tracking_requested)
        self.host.data_page.tracking_result.connect(self._tracking_finished)

    def record_stage(self, stage):
        if 'tracking' in self.steps:
            self.turn.update(guide_subject='tracking', tracking_stage=stage)
            self.panel._save_conversations()
        self.panel._update_suggestion()

    def sync_tracking(self):
        if self.host.selected_sessions():
            self.tracking_index = 2 if self.host.data_page.track_scope.value() else 1
        else:
            self.tracking_index = 0

    def show_step(self):
        stage = self.steps[self.index]
        if stage == 'connection':
            self.heading.setText('微信连接')
            connected = self.host.connection.get('connected')
            self.detail.setText('当前微信已连接。可以打开连接引导查看步骤，或直接继续。' if connected else
                                '在微信连接引导中按顺序检测目录、确认账号并验证连接。')
            self.locate.setText('打开微信连接引导')
            self.next.setText('继续追踪' if len(self.steps) > 1 else '完成')
            self.record_stage('connection')
            return

        target, instruction = TRACK_STEPS[self.tracking_index]
        self.heading.setText(f'追踪会话 · 第 {self.tracking_index + 1} / {len(TRACK_STEPS)} 步')
        self.detail.setText(instruction)
        self.locate.setText('指给我看')
        self.next.setVisible(self.tracking_index < len(TRACK_STEPS) - 1)
        self.next.setText('下一步')
        if self.tracking_index == 0 and self.index == 0 and self.host.stacks.currentWidget() is self.host.chats:
            target, instruction = _selection_tip(self.host.chats)
            self.detail.setText(instruction)
        self._point_to(target, instruction)
        self.record_stage(('select', 'scope', 'start')[self.tracking_index])

    def point(self):
        if self.steps[self.index] == 'connection':
            if not self.host.show_connection(guided=True, after=self.connection_closed):
                self.detail.setText('连接页面正在工作。请先完成当前窗口的操作，再点「打开微信连接引导」。')
            return
        target, instruction = TRACK_STEPS[self.tracking_index]
        if target == 'tracking.select' and self.host.stacks.currentWidget() is self.host.chats:
            target, instruction = _selection_tip(self.host.chats)
        self._point_to(target, instruction)

    def _point_to(self, target, instruction):
        status = self.host.ui_guidance.apply({'kind': 'ui_guide', 'operation': 'callout',
                                              'target': target, 'message': instruction})
        if not status.startswith(('已标出', '正在打开')):
            self.detail.setText(status)

    def _chat_results_changed(self):
        if self._on_tracking_step(0) and self.host.stacks.currentWidget() is self.host.chats:
            QTimer.singleShot(0, self, self._page_changed)

    def _page_changed(self, *_):
        if not self._on_tracking_step(0) or self.host.stacks.currentWidget() is not self.host.chats:
            return
        target, instruction = _selection_tip(self.host.chats)
        self.detail.setText(instruction)
        self._point_to(target, instruction)

    def connection_closed(self):
        if self.host.assistant_panel is not self.panel or self.panel.feature_workflow is not self or self.done or self.steps[self.index] != 'connection':
            return
        if self.host.connection.get('connected'):
            QTimer.singleShot(0, self, self._connection_verified)
        elif self.isVisible():
            self.show_step()
            self.detail.setText('连接页面已关闭，微信尚未连接。可以重新打开引导继续验证。')

    def _connection_verified(self):
        if self.isVisible() and not self.done and self.steps[self.index] == 'connection':
            self.advance()

    def _on_tracking_step(self, index):
        return (self.isVisible() and not self.done and self.steps[self.index] == 'tracking'
                and self.tracking_index == index)

    def _selection_edited(self):
        if not self.isVisible() or self.done or self.steps[self.index] != 'tracking' or self._tracking_waiting:
            return
        if self._on_tracking_step(0) and self.host.selected_sessions():
            QTimer.singleShot(0, self, self._selection_committed)
        elif self.tracking_index and not self.host.selected_sessions():
            self.tracking_index = 0
            self.show_step()

    def _selection_committed(self):
        if self._on_tracking_step(0) and self.host.selected_sessions():
            self.advance()

    def _scope_edited(self, *_):
        if self._on_tracking_step(2) and not self._tracking_waiting and not self.host.data_page.track_scope.value():
            self.tracking_index = 1
            self.show_step()
        elif self._on_tracking_step(1) and self.host.data_page.track_scope.value():
            QTimer.singleShot(0, self, self._scope_committed)

    def _scope_committed(self):
        if self._on_tracking_step(1) and self.host.data_page.track_scope.value():
            self.advance()

    def advance(self):
        if self.done:
            return
        if self.steps[self.index] == 'connection':
            if not self.host.connection.get('connected'):
                self.detail.setText('微信尚未连接。先打开连接引导，完成账号验证后再继续。')
                return
            if self.index + 1 == len(self.steps):
                self.finish('当前微信已连接，可以在「会话」查看消息。')
                return
            self.index += 1
            self.sync_tracking()
        elif self.tracking_index == 0:
            if not self.host.selected_sessions():
                self.detail.setText('还没有选中会话。先点「选择会话」，勾选一个群。')
                self.point()
                return
            self.sync_tracking()
        elif self.tracking_index == 1:
            if not self.host.data_page.track_scope.value():
                self.detail.setText('先选择首次读取范围，再进入下一步。')
                self.point()
                return
            self.tracking_index += 1
        self.show_step()

    def _tracking_requested(self):
        if self._on_tracking_step(len(TRACK_STEPS) - 1):
            self._tracking_waiting = True
            self.record_stage('waiting')
            self.detail.setText('已提交追踪请求。正在等待同步和分析结果，可以在数据页查看进度。')

    def _tracking_finished(self, result, error):
        if not self._on_tracking_step(len(TRACK_STEPS) - 1) or not self._tracking_waiting:
            return
        self._tracking_waiting = False
        if error:
            self.record_stage('start')
            self.detail.setText('追踪请求未完成。请查看底部提示，排除问题后重试「开启追踪」。')
            self.point()
        elif result.get('errors'):
            self.finish('追踪已开启，本次同步或分析有异常。请查看数据页结果，稍后可用「全部刷新」重试。')
        elif result.get('coalesced') or result.get('pending_batches'):
            self.finish('追踪已开启，仍有消息待同步或分析。请留在数据页查看进度。')
        else:
            self.finish('追踪已开启。可以在数据页查看结果，或到「日程」查看提取的事项。')

    def finish(self, message):
        self.done = True
        self.host.ui_guidance.clear()
        self.heading.setText('本段引导结束')
        self.detail.setText(message)
        self.record_stage('done')
        self.locate.hide()
        self.next.hide()

    def end(self):
        if not self.done:
            self.done = True
            self.record_stage('cancelled')
        self.close()

    def closeEvent(self, event):
        self.host.ui_guidance.clear()
        super().closeEvent(event)


def show_workflow(panel, action, turn):
    name = action.get('workflow')
    if name not in ('connect', 'track', 'connect-track', 'overview'):
        return
    previous = getattr(panel, 'feature_workflow', None)
    if (isinstance(previous, Workflow) and previous.name == name and previous.isVisible()
            and not previous.done):
        previous.turn = turn
        if previous._tracking_waiting:
            previous.record_stage('waiting')
        else:
            if previous.steps[previous.index] == 'tracking':
                previous.sync_tracking()
            previous.show_step()
        return
    if previous is not None:
        previous.close()
        previous.deleteLater()
    workflow = panel.feature_workflow = OverviewTour(panel, turn) if name == 'overview' else Workflow(panel, name, turn)
    panel.layout().insertWidget(2, workflow)
    workflow.show()
    if name == 'overview':
        workflow.show_step()
    else:
        if workflow.steps[0] == 'tracking':
            workflow.sync_tracking()
        workflow.show_step()
        if workflow.steps[0] == 'connection':
            workflow.point()
