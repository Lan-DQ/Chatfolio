"""In-app guidance for controls registered by the Chatfolio desktop host."""

import math

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import QAbstractButton, QApplication, QFrame, QScrollArea, QWidget
from shiboken6 import isValid

from gui.desktop_appearance import palette
from gui.desktop_widgets import box, button, label
from workspace_ui_guidance import TARGETS, catalog, parse_action


_MAIN_PAGES = {
    'chats': (0, None),
    'tracking': (1, 0),
    'archive': (1, 1),
    'calendar': (2, 0),
    'pending': (2, 1),
    'history': (2, 2),
}
_PAGE_ACTIONS = {
    'api': 'show_api',
    'connection': 'show_connection',
    'profile': 'show_profile',
    'appearance': 'show_appearance',
    'plugins': 'show_plugins',
    'help': 'show_help',
    'updates': 'show_updates',
    'assistant': 'open_assistant',
    'activity': 'show_analysis_activity',
}
_PANEL_TITLES = {
    'AI 与接口': 'api',
    '微信连接': 'connection',
    '画像与记忆': 'profile',
    '主题与动效': 'appearance',
    '插件中心': 'plugins',
    '使用指南': 'help',
    '软件更新': 'updates',
    '备用路由': 'backups',
    '用量与路由': 'usage',
}
_NESTED_NAVIGATION = {
    'backups': ('api', 'api.backups'),
    'accounts': ('api', 'api.accounts'),
    'usage': ('tracking', 'tracking.usage'),
}
_OPEN_TARGETS = {
    'api.backups': 'backups', 'api.accounts': 'accounts',
    'api.use_usage': 'usage', 'tracking.usage': 'usage',
}
_GEOMETRY_EVENTS = (
    QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move, QEvent.Type.Resize,
    QEvent.Type.LayoutRequest, QEvent.Type.ParentChange,
)


def guide_colors():
    if QColor(palette()['panel']).lightness() < 128:
        return '#38264F', '#F7EFFF', '#CAA5FF'
    return '#F2E9FF', '#31204D', '#7950AA'


def style_guide_bubble(bubble):
    background, foreground, accent = guide_colors()
    stylesheet = (
        f'QFrame#{bubble.objectName()} {{background: {background}; '
        f'border: 2px solid {accent}; border-radius: 12px;}} '
        f'QFrame#{bubble.objectName()} QLabel {{color: {foreground}; background: transparent;}} '
        f'QFrame#{bubble.objectName()} QLabel#guideTitle {{font-weight: 700;}}'
    )
    if bubble.styleSheet() != stylesheet:
        bubble.setStyleSheet(stylesheet)


def nearby_guide_position(bounds, target, size, *, prefer_right=False, avoid=()):
    width, height = size.width(), size.height()
    cx, cy = target.center().toTuple()
    gap = 15
    above = QPoint(cx - width // 2, target.top() - gap - height)
    below = QPoint(cx - width // 2, target.bottom() + gap)
    right = QPoint(target.right() + gap, cy - height // 2)
    left = QPoint(target.left() - gap - width, cy - height // 2)
    candidates = (right, above, below, left) if prefer_right else (above, below, right, left)
    positions = []
    for corner in candidates:
        x = max(8, min(corner.x(), bounds.width() - width - 8))
        y = max(8, min(corner.y(), bounds.height() - height - 8))
        rect = QRect(x, y, width, height)
        if not rect.intersects(target.adjusted(-7, -7, 7, 7)):
            positions.append(rect)
    return min(positions, key=lambda rect: sum(rect.intersects(item) for item in avoid)).topLeft() if positions else None


def paint_guide_arrow(painter, bubble, target, color):
    if bubble.intersects(target):
        return
    if bubble.bottom() < target.top() or bubble.top() > target.bottom():
        x = min(max(target.center().x(), bubble.left() + 10), bubble.right() - 10)
        if bubble.bottom() < target.top():
            start, end = QPointF(x, bubble.bottom()), QPointF(target.center().x(), target.top() - 4)
        else:
            start, end = QPointF(x, bubble.top()), QPointF(target.center().x(), target.bottom() + 4)
    elif bubble.right() < target.left():
        start, end = QPointF(bubble.right(), bubble.center().y()), QPointF(target.left() - 4, target.center().y())
    else:
        start, end = QPointF(bubble.left(), bubble.center().y()), QPointF(target.right() + 4, target.center().y())
    vx, vy = end.x() - start.x(), end.y() - start.y()
    scale = math.hypot(vx, vy)
    if scale < 6:
        return
    ux, uy = vx / scale, vy / scale
    painter.setPen(QPen(color, 2))
    painter.drawLine(start, end - QPointF(ux * 6, uy * 6))
    painter.setBrush(color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPolygon(QPolygonF([
        end,
        end - QPointF(ux * 10 + uy * 5, uy * 10 - ux * 5),
        end - QPointF(ux * 10 - uy * 5, uy * 10 + ux * 5),
    ]))


class GuideOverlay(QWidget):
    """Paint a mouse-transparent ring/arrow, with a separately dismissible bubble."""

    def __init__(self, root, *, keep_during_input=False, right_gutter=0):
        super().__init__(root)
        self.target = None
        self.target_rect = QRect()
        self.watched = []
        self.keep_during_input = keep_during_input
        self.right_gutter = right_gutter
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bubble = QFrame(root)
        self.bubble.setObjectName('assistantGuideBubble')
        self.bubble.setAccessibleName('助手操作指引')
        row = box(self.bubble, horizontal=True, margins=(12, 7, 6, 7), spacing=7)
        self.caption = label('', wrap=True)
        row.addWidget(self.caption, 1)
        dismiss = button('×', self.clear, 'quiet')
        dismiss.setAccessibleName('关闭助手指引')
        dismiss.setFixedWidth(26)
        self.dismiss = dismiss
        row.addWidget(dismiss, alignment=Qt.AlignmentFlag.AlignTop)
        self.schedule = QTimer(self)
        self.schedule.setSingleShot(True)
        self.schedule.timeout.connect(self._place)
        self.escape = QShortcut(QKeySequence('Escape'), root, self.clear)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.setEnabled(False)
        self.bubble.hide()
        self.hide()

    def point_to(self, target, caption=''):
        self.clear()
        self.target = target
        self.caption.setText(caption)
        self._watch_ancestors(target)
        self._place()

    def _watch_ancestors(self, target):
        for widget in self.watched:
            if isValid(widget):
                widget.removeEventFilter(self)
        self.watched.clear()
        ancestor = target
        while ancestor is not None:
            ancestor.installEventFilter(self)
            self.watched.append(ancestor)
            if ancestor is self.parentWidget():
                break
            ancestor = ancestor.parentWidget()

    def clear(self, *_):
        self.schedule.stop()
        for widget in self.watched:
            if isValid(widget):
                widget.removeEventFilter(self)
        self.watched.clear()
        self.target = None
        self.target_rect = QRect()
        self.escape.setEnabled(False)
        self.bubble.hide()
        self.hide()

    def eventFilter(self, watched, event):
        if (not self.keep_during_input and watched is self.target
                and event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress)):
            self.clear()
        elif event.type() in _GEOMETRY_EVENTS:
            if event.type() == QEvent.Type.ParentChange and self.target is not None:
                self._watch_ancestors(self.target)
            self.schedule.start(0)
        return False

    def _place(self):
        root, target = self.parentWidget(), self.target
        if target is None or not isValid(target) or not target.isVisibleTo(root):
            self.clear()
            return
        self.setGeometry(root.rect())
        visible = root.rect()
        for widget in self.watched:
            visible = visible.intersected(QRect(root.mapFromGlobal(widget.mapToGlobal(QPoint())), widget.size()))
        if visible.isEmpty():
            self.target_rect = QRect()
            self.escape.setEnabled(False)
            self.bubble.hide()
            self.hide()
            return
        self.target_rect = visible.adjusted(-3, -3, 3, 3).intersected(root.rect())
        self.escape.setEnabled(not self.keep_during_input)
        self.raise_()
        self.show()
        if self.caption.text():
            self._place_bubble()
        self.update()

    def _place_bubble(self):
        root = self.parentWidget()
        style_guide_bubble(self.bubble)
        width = min(self.right_gutter - 24 if self.right_gutter else 286, root.width() - 18)
        if width <= 40:
            self.bubble.hide()
            return
        layout = self.bubble.layout()
        margins = layout.contentsMargins()
        text_width = width - margins.left() - margins.right() - self.dismiss.width() - layout.spacing() - 4
        height = (max(self.caption.heightForWidth(max(1, text_width)), self.dismiss.sizeHint().height())
                  + margins.top() + margins.bottom() + 4)
        self.bubble.setFixedSize(width, height)
        corner = nearby_guide_position(root.rect(), self.target_rect, self.bubble.size(),
                                       prefer_right=bool(self.right_gutter))
        if corner is None:
            self.bubble.hide()
            return
        self.bubble.move(corner)
        self.bubble.raise_()
        self.bubble.show()

    def paintEvent(self, event):
        if self.target_rect.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor(guide_colors()[2])
        glow = QColor(accent)
        glow.setAlpha(85)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(glow, 8))
        painter.drawRoundedRect(QRectF(self.target_rect), 10, 10)
        painter.setPen(QPen(accent, 2.4))
        painter.drawRoundedRect(QRectF(self.target_rect), 10, 10)
        if self.bubble.isVisible():
            paint_guide_arrow(painter, self.bubble.geometry(), self.target_rect, accent)


class UiGuidance(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.overlay = GuideOverlay(window.centralWidget())
        self.pending = None
        self.retry = QTimer(self)
        self.retry.setInterval(50)
        self.retry.timeout.connect(self._retry_point)
        window.stacks.currentChanged.connect(self._clear_on_navigation)
        window.data_page.pages.currentChanged.connect(self._clear_on_navigation)
        window.calendar.body.currentChanged.connect(self._clear_on_navigation)
        window.dispatch.account_changed.connect(self.clear)
        for control in (*[item for item, _ in window.rail_icons], *window.data_page.tabs, *window.calendar.tabs):
            control.pressed.connect(self.clear)

    @staticmethod
    def catalog():
        return catalog()

    def clear(self, *_):
        self.pending = None
        self.retry.stop()
        self.overlay.clear()

    def _clear_on_navigation(self, _):
        self.overlay.clear()
        if self.pending:
            destination = self.pending[0]
            allowed = {destination, _NESTED_NAVIGATION.get(destination, ('', ''))[0]}
            if self._current_page() not in allowed:
                self.clear()

    def _current_page(self):
        window = self.window
        activity = getattr(window, 'analysis_dialog', None)
        if activity is not None and activity.isVisible() and QApplication.activeWindow() is activity:
            return 'activity'
        active = window.stacks.currentWidget()
        if active is window.chats:
            return 'chats'
        if active is window.data_page:
            return ('tracking', 'archive')[window.data_page.pages.currentIndex()]
        if active is window.calendar:
            return ('calendar', 'pending', 'history')[window.calendar.body.currentIndex()]
        if active:
            title = active.windowTitle()
            if title.endswith(' · 账号池'):
                return 'accounts'
            return _PANEL_TITLES.get(title, '')
        return ''

    def snapshot(self):
        """Only IDs and connection state leave the UI thread. Never read control text."""
        page = self._current_page()
        visible = tuple(key for key in TARGETS if self._target_widget(key) is not None)
        return {'page': page, 'visible': visible, 'wechat_connected': bool(self.window.connection.get('connected'))}

    @staticmethod
    def _find_button(scope, caption):
        if not isinstance(scope, QWidget):
            return None
        buttons = [item for item in scope.findChildren(QAbstractButton) if item.isVisible()
                   and caption in (item.text().strip(), item.accessibleName())]
        return buttons[0] if len(buttons) == 1 else None

    def _target_widget(self, key):
        window = self.window
        selector = TARGETS[key].selector
        active = window.stacks.currentWidget()
        if selector.startswith('active') and self._current_page() != TARGETS[key].page:
            return None
        if ':' in selector:
            scope, _, caption = selector.partition(':')
            if scope == 'rail':
                return next((widget for widget, _ in window.rail_icons
                             if widget.text().strip() == caption and widget.isVisible()), None)
            scope = {'active': active, 'chats': window.chats}.get(scope)
            return self._find_button(scope, caption)
        scope = window
        for part in selector.split('.'):
            if part == 'active':
                scope = active
            elif part.isdecimal() and isinstance(scope, (list, tuple)) and int(part) < len(scope):
                scope = scope[int(part)]
            elif isinstance(scope, dict):
                scope = scope.get(part)
            else:
                scope = getattr(scope, part, None)
        return scope if isinstance(scope, QWidget) and scope.isVisible() else None

    def _navigate(self, page):
        window = self.window
        if page == self._current_page():
            return True
        if page in _MAIN_PAGES:
            index, tab = _MAIN_PAGES[page]
            window.show_page(index)
            if index == 1:
                window.data_page.show_tab(tab)
            elif index == 2:
                window.calendar._show(tab)
            return self._current_page() == page
        if page in _PAGE_ACTIONS:
            return getattr(window, _PAGE_ACTIONS[page])() is not False
        if page in _NESTED_NAVIGATION:
            before, control = _NESTED_NAVIGATION[page]
            if page == 'usage' and self._current_page() == 'api':
                before, control = 'api', 'api.use_usage'
            if self._navigate(before):
                widget = self._target_widget(control)
                if widget is not None and widget.isEnabled():
                    widget.click()
                    return self._current_page() == page
                # The API page can be created asynchronously.
                if before == 'api' and self._current_page() != before:
                    return True
        return False

    def _defer(self, page, key, op, message, completed):
        self.pending = (page, key, op, message, 80, completed)
        self.retry.start()

    def _retry_point(self):
        if not self.pending:
            return
        page, key, op, message, left, completed = self.pending
        current = self._current_page()
        if self.window.closing or QApplication.activeModalWidget() is not None:
            self.clear()
            if completed and not self.window.closing:
                completed('当前有弹窗挡住这一步。关闭弹窗后可以再次定位。')
            return
        if left <= 1:
            self.clear()
            target = TARGETS[key]
            if current == page:
                result = f'页面已打开，目前找不到可操作的「{target.label}」。请检查这一步的前置条件。'
            else:
                result = f'未能打开「{TARGETS.get(page, target).label}」。可重试或查看底部提示。'
            self.window.notice(result, True)
            if completed:
                completed(result)
            return
        self.pending = (page, key, op, message, left - 1, completed)
        if page in ('backups', 'accounts') and current == 'api':
            self._navigate(page)
        if self._current_page() == page and (op == 'open' or self._target_widget(key) is not None):
            self.pending = None
            self.retry.stop()
            if op == 'open':
                result = f'已打开「{TARGETS.get(page, TARGETS[key]).label}」。'
            else:
                result = self._perform(key, op, message)
            if completed:
                completed(result)

    def _perform(self, key, op, message):
        widget = self._target_widget(key)
        target_label = TARGETS[key].label
        if widget is None:
            return f'当前找不到唯一可见的「{target_label}」。请先打开对应页面或选中一条事项。'
        if op == 'invoke':
            if not isinstance(widget, QAbstractButton) or not widget.isEnabled():
                return f'「{target_label}」目前无法触发，请先完成页面要求。'
            # Some real button handlers run a modal form; return control to the assistant first.
            if key == 'calendar.new':
                def click_visible():
                    if (self._target_widget(key) is widget and widget.isEnabled()
                            and QApplication.activeModalWidget() is None):
                        widget.click()
                QTimer.singleShot(0, widget, click_visible)
            else:
                widget.click()
            return f'已触发「{target_label}」。请在界面查看处理结果。'
        owner = widget.parentWidget()
        while owner:
            if isinstance(owner, QScrollArea):
                owner.ensureWidgetVisible(widget, 16, 16)
            owner = owner.parentWidget()
        text = (message or f'点这里打开「{target_label}」') if op == 'callout' else ''
        self.overlay.point_to(widget, text)
        if not self.overlay.isVisible():
            self.overlay.clear()
            return f'「{target_label}」目前被其他界面遮挡。'
        return f'已标出「{target_label}」。'

    def apply(self, action, *, completed=None):
        action = parse_action(action)
        if action is None:
            return '这个操作不在助手可用的界面指引中。'
        self.clear()
        op, key, message = action['operation'], action['target'], action['message']
        if op == 'clear':
            return '已关闭界面指引。'
        onboarding = self.window.onboarding
        if (onboarding is not None and onboarding.isVisible()) or QApplication.activeModalWidget() is not None:
            return '请先处理当前教程提示或弹窗。'
        target = TARGETS[key]
        page = _OPEN_TARGETS.get(key, target.page) if op == 'open' else target.page
        if op == 'open':
            if not self._navigate(page):
                return '当前无法打开这个页面，请检查页面所需的设置。'
            if self._current_page() != page:
                self._defer(page, key, op, message, completed)
            name = TARGETS.get(page, target).label
            return f'已打开「{name}」。' if self._current_page() == page else f'正在打开「{name}」。'
        if self._target_widget(key) is not None:
            return self._perform(key, op, message)
        if op == 'invoke':
            return f'「{target.label}」当前不可见。可以先请助手打开对应页面。'
        if self._current_page() != page and self._navigate(page):
            if self._current_page() == page:
                return self._perform(key, op, message)
            self._defer(page, key, op, message, completed)
            return f'正在打开页面，定位「{target.label}」。'
        return self._perform(key, op, message)
