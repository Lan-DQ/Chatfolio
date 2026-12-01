"""First-run guide painted over the actual desktop controls."""
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal, QVariantAnimation
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import QDialog, QFrame, QScrollArea, QWidget
from shiboken6 import isValid

from gui.desktop_appearance import palette, reduce_motion
from gui.desktop_ai_guidance import guide_colors, nearby_guide_position, paint_guide_arrow, style_guide_bubble
from gui.desktop_widgets import box, button, card, label


@dataclass(frozen=True)
class Lesson:
    title: str
    text: str
    extra_title: str = ''
    extra: str = ''


LESSONS = (
    Lesson('先接入 AI',
           '第三方通常可用已有免费额度，但响应可能较慢或不稳定，适合搭配多个路由。DeepSeek 官方接口通常更快，按量收费，可先看用量估算和官方价格。打开「AI 与接口」可以跟着步骤配置。',
           '登录后的聊天数据发给谁？',
           '启用 AI 追踪后，相关聊天和必要依据会发给所选供应商。切换到备用路由时，备用供应商也可能收到分析资料。'),
    Lesson('连接微信数据库',
           '用「连接微信」打开设置。检测本机数据目录，选中微信账号，再获取密钥或使用已保存的密钥。',
           '有多个微信账号？',
           '在连接设置中选择本次要使用的账号。每次只连接一个账号，各账号的会话标签、追踪进度和日程会分别保存。'),
    Lesson('勾选要关注的会话',
           '在会话列表搜索或勾选会话，再到「数据」开启追踪。经常选同一组，可以打包成标签。以后可点击标签一次选中整组。'),
    Lesson('开启追踪',
           '在「数据 → 追踪」选择首次读取范围，再点「开启追踪」。应用会先读取你选的范围，并把之后的新增消息接续保存。'),
    Lesson('自动同步，也能手动刷新',
           '软件运行时，每个会话每 12 小时自动同步。关着时错过的同步，下次打开并连接微信后会补上。想立即更新，可点「全部刷新」，或在某条追踪任务上点「刷新」。同步成功后，该会话重新计 12 小时。',
           '「刷新」和「全部复查」有什么区别？',
           '日常更新用刷新，只查新增或变更。怀疑先前漏了事项才用全部复查，它会重新分析所选范围的已分析消息。可先点旁边的「估算复查用量」。'),
    Lesson('按需要控制用量',
           'AI 复核在写入前核对候选。极省 Token 优先在本地筛选，可能漏掉线索较弱的通知。并行默认 3 路。只想整理文件，可以用「普通导出」。'),
    Lesson('试着核对一条日程',
           '打开示例，看看「周五 20:00 截止」是从哪条群通知提取的。展开上下文，还可以核对后续的提交方式。'),
    Lesson('让 AI 记住常用信息',
           '在「画像与记忆」，可以填写课程班等资料，也可以先留空。遇到需要确认的日程时，可以把你的回答保存下来，供下次直接使用。',
           '课表会自动加进月历吗？',
           '课表和其他排程资料可提炼成记忆，供判断调课、考试和时间冲突。需要时，你可以在记忆里自己选择加入日历。'),
)


class DialogGuide(QWidget):
    """Place an interactive callout beside the dialog's focused control."""
    step_changed = Signal(str, str)

    def __init__(self, dialog):
        super().__init__(dialog)
        self.setFixedHeight(0)
        self.bubble, body = card('dialogGuideBubble', margins=(13, 9, 13, 9), spacing=5)
        self.bubble.setParent(dialog)
        self.bubble.hide()
        self.bubble.setAccessibleName('当前步骤提示')
        self.ring = _ControlRing(dialog, self.bubble)
        self.ring_update = QTimer(self)
        self.ring_update.setSingleShot(True)
        self.ring_update.timeout.connect(self._sync_ring)
        head = box(horizontal=True)
        self.heading = label('', 'kicker', True)
        head.addWidget(self.heading, 1)
        self.next = button('', self._next, 'chip')
        head.addWidget(self.next)
        body.addLayout(head)
        self.detail = label('', '', True)
        body.addWidget(self.detail)
        self.continue_step = None
        dialog.installEventFilter(self)

    def step(self, heading, detail, *targets, action=None):
        self.heading.setText(heading)
        self.detail.setText(detail)
        for target in self.ring.targets:
            if isValid(target):
                target.removeEventFilter(self)
        self.ring.targets = targets
        for target in targets:
            target.installEventFilter(self)
        self.continue_step = action[1] if action else None
        self.next.setVisible(action is not None)
        if action:
            self.next.setText(action[0])
        self.ring_update.start(0)
        self.step_changed.emit(heading, detail)

    def _next(self):
        if self.continue_step:
            self.continue_step()

    def _sync_ring(self):
        dialog = self.parentWidget()
        if dialog and dialog.isVisible():
            visible = [QRect(dialog.mapFromGlobal(target.mapToGlobal(QPoint())), target.size())
                       for target in self.ring.targets if isValid(target) and target.isVisibleTo(dialog)]
            style_guide_bubble(self.bubble)
            width = min(336, dialog.width() - 16)
            height = self.bubble.layout().heightForWidth(width)
            size = QSize(width, max(height, self.bubble.minimumSizeHint().height()))
            corner = nearby_guide_position(dialog.rect(), visible[0], size, avoid=visible[1:]) if visible else None
            self.ring.setGeometry(dialog.rect())
            self.ring.raise_()
            self.ring.show()
            if corner is None:
                self.bubble.hide()
            else:
                self.bubble.setGeometry(QRect(corner, size))
                self.bubble.raise_()
                self.bubble.show()
            self.ring.update()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move,
                            QEvent.Type.LayoutRequest):
            self.ring_update.start(0)
        return super().eventFilter(obj, event)


class _ControlRing(QWidget):
    def __init__(self, parent, bubble):
        super().__init__(parent)
        self.bubble = bubble
        self.targets = ()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor(guide_colors()[2])
        painter.setBrush(Qt.BrushStyle.NoBrush)
        primary = None
        for target in self.targets:
            if not isValid(target) or not target.isVisibleTo(self.parentWidget()):
                continue
            corner = self.mapFromGlobal(target.mapToGlobal(QPoint()))
            rect = QRect(corner, target.size()).adjusted(-3, -3, 3, 3)
            if primary is None:
                primary = rect
            glow = QColor(accent)
            glow.setAlpha(56)
            painter.setPen(QPen(glow, 6))
            painter.drawRoundedRect(QRectF(rect), 11, 11)
            painter.setPen(QPen(accent, 1.8))
            painter.drawRoundedRect(QRectF(rect), 10, 10)
        if primary is not None and self.bubble.isVisible():
            bubble = QRect(self.mapFromGlobal(self.bubble.mapToGlobal(QPoint())), self.bubble.size())
            paint_guide_arrow(painter, bubble, primary, accent)


class Onboarding(QWidget):
    def __init__(self, window):
        super().__init__(window.centralWidget())
        self.window = window
        self.index = 0
        self.target_rect = QRectF()
        self.appear = 1.0
        self.suspended_shortcuts = []
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName('新手教程')
        self.parentWidget().installEventFilter(self)
        self.setGeometry(self.parentWidget().rect())
        self.panel, body = card('panel', margins=(20, 16, 20, 16), spacing=9)
        self.panel.setParent(self)
        self.panel.setFixedWidth(388)
        self.panel.setFrameShape(QFrame.Shape.StyledPanel)
        header = box(horizontal=True)
        self.counter = label('', 'kicker')
        header.addWidget(self.counter, 1)
        self.skip = button('跳过教程', self.finish, 'quiet')
        header.addWidget(self.skip)
        body.addLayout(header)
        self.title = label('', 'large', True)
        self.text = label('', '', True)
        body.addWidget(self.title)
        body.addWidget(self.text)
        self.note = label('', 'success', True)
        body.addWidget(self.note)
        self.info = button('', self.toggle_info, 'quiet')
        self.info.setAccessibleName('查看本步补充说明')
        body.addWidget(self.info, alignment=Qt.AlignmentFlag.AlignLeft)
        self.extra = label('', 'muted', True)
        self.extra.hide()
        body.addWidget(self.extra)
        self.action = button('', self.activate_target, 'chip', 'link')
        body.addWidget(self.action, alignment=Qt.AlignmentFlag.AlignLeft)
        self.verify = button('验证已保存的 AI', window.verify_assistant_readiness, 'chip')
        body.addWidget(self.verify, alignment=Qt.AlignmentFlag.AlignLeft)
        self.ask = button('问 AI 助手', self.ask_assistant, 'chip', 'chat')
        body.addWidget(self.ask, alignment=Qt.AlignmentFlag.AlignLeft)
        controls = box(horizontal=True)
        self.back = button('上一步', lambda: self.goto(self.index - 1), 'quiet')
        controls.addWidget(self.back)
        controls.addStretch()
        self.next = button('下一步', self.advance, 'primary')
        controls.addWidget(self.next)
        body.addLayout(controls)
        self.motion = QVariantAnimation(self)
        self.motion.setDuration(220)
        self.motion.valueChanged.connect(self._animate)
        self.escape = QShortcut(QKeySequence('Escape'), self, self.finish)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        for target in self._targets():
            if target is not None:
                target.installEventFilter(self)
        self.hide()

    def showEvent(self, event):
        super().showEvent(event)
        self.suspended_shortcuts = [action for action in self.window.actions()
                                    if action.isEnabled() and action.shortcuts()]
        for action in self.suspended_shortcuts:
            action.setEnabled(False)

    def hideEvent(self, event):
        for action in self.suspended_shortcuts:
            action.setEnabled(True)
        self.suspended_shortcuts.clear()
        super().hideEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize and obj is self.parentWidget():
            self.setGeometry(obj.rect())
        if self.isVisible() and event.type() in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move,
                                                 QEvent.Type.Resize):
            QTimer.singleShot(0, self.place)
        return super().eventFilter(obj, event)

    def focusNextPrevChild(self, forward):
        controls = [item for item in (self.skip, self.info, self.action, self.verify, self.ask, self.back, self.next)
                    if item.isVisible() and item.isEnabled()]
        if not controls:
            return False
        current = self.focusWidget()
        index = controls.index(current) if current in controls else (-1 if forward else 0)
        controls[(index + (1 if forward else -1)) % len(controls)].setFocus()
        return True

    def start(self):
        self.show()
        self.raise_()
        self.goto(0)

    def resume(self):
        self.show()
        self.raise_()
        self.goto(self.index)

    def ask_assistant(self):
        if self.window.assistant_ready():
            self.hide()
            self.window.open_assistant(from_onboarding=True)

    def goto(self, index):
        if not 0 <= index < len(LESSONS):
            return
        self.index = index
        lesson = LESSONS[index]
        self.counter.setText(f'新手教程  ·  {index + 1} / {len(LESSONS)}')
        self.title.setText(lesson.title)
        self.text.setText(lesson.text)
        self.info.setText('ⓘ  ' + lesson.extra_title)
        self.info.setVisible(bool(lesson.extra_title))
        self.extra.setText(lesson.extra)
        self.extra.hide()
        self.back.setVisible(index > 0)
        self.action.setVisible(index in (0, 1, 6, 7))
        self.action.setText({0: '进入 AI 配置引导', 1: '进入连接引导', 6: '打开示例日程', 7: '打开画像与记忆'}.get(index, ''))
        if index <= 2:
            self.window.show_page(0)
        elif index < 6:
            self.window.show_page(1)
            self.window.data_page.show_tab(0, False)
            self._reveal_data_target()
        else:
            self.window.show_page(2)
        self.refresh()
        QTimer.singleShot(45, self.place)
        self.motion.stop()
        if not reduce_motion():
            self.motion.setStartValue(0.0)
            self.motion.setEndValue(1.0)
            self.motion.start()
        else:
            self._animate(1.0)
        (self.next if self.next.isEnabled() else self.action).setFocus()

    def _reveal_data_target(self):
        target = self._target()
        parent = target.parentWidget()
        while parent and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent:
            parent.ensureWidgetVisible(target, 15, 25)

    def _target(self):
        if self.index == 2:
            chats = self.window.chats
            if chats.session_list.isVisible():
                return chats.session_list
            return chats.search
        return self._targets()[self.index]

    def _targets(self):
        window = self.window
        data = window.data_page
        return (window.api_nav, window.connect_badge, window.chats.search, data.start_button,
                data.tour_refresh, getattr(data, 'tour_options', data.tabs[1]), window.calendar.tabs[0],
                window.profile_nav, window.chats.session_list)

    def refresh(self):
        connected = bool(self.window.connection.get('connected'))
        ready = self.window.assistant_ready()
        verifying = 'assistant-verify' in self.window.jobs
        can_verify = self.index == 0 and not (ready or verifying) and self.window.assistant_configured()
        self.ask.setVisible(ready)
        self.verify.setVisible(can_verify)
        next_text = '开始使用' if self.index == len(LESSONS) - 1 else '下一步'
        if self.index == 0:
            if ready:
                self.note.setText('AI 已接通。可以继续教程，或向助手提问。')
                next_text = '继续新手教程'
            elif verifying:
                self.note.setText('正在验证已保存的 AI 路由。')
                next_text = '暂不配置，继续教程'
            else:
                self.note.setText('可以验证已保存的 AI，或进入配置更换路由。' if can_verify else
                                  '测试连接并保存首位响应后，即可使用助手。')
                next_text = '暂不配置，继续教程'
        elif self.index == 1:
            self.note.setText('微信数据库已连接，可以继续。' if connected else '连接后可以查看已有会话，也可以现在先熟悉界面。')
            if not connected:
                next_text = '暂不连接，继续教程'
        self.note.setVisible(self.index in (0, 1))
        self.next.setText(next_text)
        name = 'quiet' if (self.index == 0 and not ready) or (self.index == 1 and not connected) else 'primary'
        if self.next.objectName() != name:
            self.next.setObjectName(name)
            self.next.style().unpolish(self.next)
            self.next.style().polish(self.next)
        self.place()

    def toggle_info(self):
        self.extra.setVisible(self.extra.isHidden())
        self.place()

    def advance(self):
        if self.index == len(LESSONS) - 1:
            self.finish()
        else:
            self.goto(self.index + 1)

    def finish(self):
        self.hide()
        self.motion.stop()
        self.window.finish_onboarding()

    def activate_target(self):
        if self.index == 6:
            self._show_example()
            return
        if self.index not in (0, 1, 7):
            return
        self.hide()
        if self.index == 0:
            if not self.window.show_api(after=lambda _: self._restore(), guided=True):
                self._restore()
        elif self.index == 1:
            if not self.window.show_connection(guided=True, after=self._restore):
                self._restore()
        elif not self.window.show_profile(after=lambda _: self._restore(), guided=True):
            self._restore()

    def _show_example(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('示例日程')
        available = self.screen().availableGeometry()
        dialog.resize(min(525, available.width() - 32), min(335, available.height() - 42))
        layout = box(dialog, margins=(21, 18, 21, 18), spacing=10)
        hero, title = card('hero')
        title.addWidget(label('提交实验报告', 'heroTitle'))
        title.addWidget(label('教程示例 · 不会加入你的日历', 'heroSub'))
        layout.addWidget(hero)
        event, details = card()
        details.addWidget(label('截止任务  ·  12 月 4 日（周五）20:00', 'section', True))
        details.addWidget(label('在课程平台提交 PDF。', 'muted', True))
        details.addWidget(label('来自「工程实践课 · 示例群」的通知', 'small', True))
        layout.addWidget(event)
        layout.addStretch()
        controls = box(horizontal=True)
        controls.addStretch()
        controls.addWidget(button('返回教程', dialog.accept, 'quiet'))
        evidence = button('查看依据', lambda: self._example_evidence(dialog), 'primary', 'link')
        controls.addWidget(evidence)
        layout.addLayout(controls)
        evidence.setFocus()
        dialog.exec()

    def _example_evidence(self, parent):
        sent = int(datetime(2026, 11, 30, 14, 30).timestamp())
        self.window.calendar._evidence_dialog('示例 · 提交实验报告', [{
            'title': '工程实践课 · 示例群', 'sender': '课程助教（示例）', 'sent_at': sent,
            'field': '截止日期与时间', 'text': '实验报告请在 12 月 4 日（周五）20:00 前提交。',
            'context': [{'sender': '课程助教（示例）', 'sent_at': sent + 60,
                         'text': '补充提交方式：上传 PDF 到课程平台的「实验报告」入口。截止时间不变。'}],
        }], parent=parent, compact=True)

    def _restore(self):
        if self.window.closing:
            return
        self.show()
        self.raise_()
        self.refresh()
        (self.next if self.next.isEnabled() else self.action).setFocus()

    def place(self):
        if not self.isVisible():
            return
        available = self.screen().availableGeometry()
        origin = self.mapFromGlobal(available.topLeft())
        view = QRectF(self.rect()).intersected(QRectF(origin, available.size()))
        if view.isEmpty():
            view = QRectF(self.rect())
        target = self._target()
        if target and target.isVisible():
            point = self.mapFromGlobal(target.mapToGlobal(QPoint()))
            self.target_rect = QRectF(point.x(), point.y(), target.width(), target.height()).adjusted(-4, -4, 4, 4)
            if self.index == 2 and target is self.window.chats.session_list:
                self.target_rect.setHeight(min(150, self.target_rect.height()))
            bounds = view.adjusted(3, 3, -3, -3)
            ancestor = target.parentWidget()
            while ancestor is not None and ancestor is not self.parentWidget():
                if isinstance(ancestor, QScrollArea):
                    viewport = ancestor.viewport()
                    origin = self.mapFromGlobal(viewport.mapToGlobal(QPoint()))
                    bounds = bounds.intersected(QRectF(origin.x(), origin.y(), viewport.width(), viewport.height()))
                ancestor = ancestor.parentWidget()
            self.target_rect = self.target_rect.intersected(bounds)
        else:
            self.target_rect = QRectF()
        self.panel.adjustSize()
        width, height = self.panel.width(), self.panel.height()
        target = self.target_rect
        center = target.center() if not target.isEmpty() else view.center()
        x, y = center.x() - width / 2, center.y() - height / 2
        right, left = target.right() + 32, target.left() - width - 32
        below, above = target.bottom() + 32, target.top() - height - 32
        choices = [(x, below), (x, above), (right, y), (left, y)]
        if target.isEmpty():
            choices = [(x, y)]
        elif self.index == 1:
            choices.insert(0, (target.right() - width, below))
        elif self.index in (0, 2, 6, 7):
            choices.insert(0, (right, y))
        positions = [QRectF(max(view.left() + 15, min(px, view.right() - width - 15)),
                            max(view.top() + 15, min(py, view.bottom() - height - 15)), width, height)
                     for px, py in choices]
        def overlap(panel):
            area = panel.intersected(target.adjusted(-16, -16, 16, 16))
            return area.width() * area.height()
        panel = min(positions, key=overlap)
        if self.panel.pos() != panel.topLeft().toPoint():
            self.panel.move(panel.topLeft().toPoint())
        self.update()

    def _animate(self, value):
        self.appear = value
        self.update()

    def mousePressEvent(self, event):
        if self.index in (0, 1, 6, 7) and self.target_rect.contains(event.position()):
            self.activate_target()
        else:
            event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        backdrop, cut = QPainterPath(), QPainterPath()
        backdrop.addRect(QRectF(self.rect()))
        if not self.target_rect.isEmpty():
            cut.addRoundedRect(self.target_rect, 11, 11)
        painter.fillPath(backdrop.subtracted(cut), QColor(14, 18, 38, round(155 + 25 * self.appear)))
        if cut.isEmpty():
            return
        color = QColor(palette()['accent'])
        glow = QColor(color)
        glow.setAlpha(round(74 * (1 - self.appear)))
        painter.setPen(QPen(glow, 8))
        painter.drawPath(cut)
        painter.setPen(QPen(color, 2.6))
        painter.drawPath(cut)
        panel = QRectF(self.panel.geometry())
        if panel.intersects(self.target_rect):
            return
        aim = self.target_rect.center()
        if panel.top() >= self.target_rect.bottom():
            end = QPointF(aim.x(), self.target_rect.bottom() + 4)
            start = QPointF(max(panel.left() + 16, min(aim.x(), panel.right() - 16)), panel.top())
        elif panel.bottom() <= self.target_rect.top():
            end = QPointF(aim.x(), self.target_rect.top() - 4)
            start = QPointF(max(panel.left() + 16, min(aim.x(), panel.right() - 16)), panel.bottom())
        elif panel.left() >= self.target_rect.right():
            end = QPointF(self.target_rect.right() + 4, aim.y())
            start = QPointF(panel.left(), max(panel.top() + 16, min(aim.y(), panel.bottom() - 16)))
        else:
            end = QPointF(self.target_rect.left() - 4, aim.y())
            start = QPointF(panel.right(), max(panel.top() + 16, min(aim.y(), panel.bottom() - 16)))
        delta = end - start
        norm = max(1.0, (delta.x() ** 2 + delta.y() ** 2) ** 0.5)
        vector = delta / norm
        flank = QPointF(-vector.y(), vector.x()) * 5
        tail = end - vector * 10
        painter.drawLine(start, tail)
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF([end, tail + flank, tail - flank]))
