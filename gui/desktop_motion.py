"""Stable hit areas and shared motion for navigation and dropdowns."""
from PySide6.QtCore import QAbstractAnimation, QEvent, QEasingCurve, QPoint, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget

from gui.desktop_appearance import palette, reduce_motion


class SlidingChoices(QWidget):
    def __init__(self, vertical=False, gap=4, highlight_type=QFrame):
        super().__init__()
        self.items = []
        self.selected = None
        self.motion = QVariantAnimation(self)
        self.motion.setDuration(230)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.highlight = highlight_type(self)
        self.highlight.setObjectName("slidingHighlight")
        self.highlight.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.highlight.hide()
        self.motion.valueChanged.connect(self.highlight.setGeometry)
        self.flow = QVBoxLayout(self) if vertical else QHBoxLayout(self)
        self.flow.setContentsMargins(0, 0, 0, 0)
        self.flow.setSpacing(gap)

    def add(self, item):
        self.items.append(item)
        item.setProperty("sliding", True)
        item.installEventFilter(self)
        self.flow.addWidget(item)

    def select(self, index, animate=True):
        if not 0 <= index < len(self.items):
            return
        target = self.items[index]
        if target == self.selected and self.highlight.isVisible():
            return
        previous = self.highlight.geometry() if self.highlight.isVisible() else None
        self.selected = target
        self.flow.activate()
        self._position(animate, previous)

    def _position(self, animate=False, previous=None):
        if self.selected is None:
            return
        bounds = self.selected.geometry()
        self.motion.stop()
        if animate and self.highlight.isVisible() and not reduce_motion():
            self.motion.setStartValue(previous if previous is not None else self.highlight.geometry())
            self.motion.setEndValue(bounds)
            self.motion.start()
        else:
            self.highlight.setGeometry(bounds)
        self.highlight.show()
        self.highlight.lower()

    def eventFilter(self, obj, event):
        if obj == self.selected and event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            moving = self.motion.state() == QAbstractAnimation.State.Running
            if not moving or self.motion.endValue() != self.selected.geometry():
                self._position(moving)
        return super().eventFilter(obj, event)


class Dropdown(QComboBox):
    """A theme-matched, screen-aware popup with keyboard and mouse navigation."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.popup = None

    def showPopup(self):
        if not self.count():
            return
        if self.popup is not None:
            self.popup.dismiss()
            return
        self.popup = DropdownPanel(self)
        self.popup.open_at_anchor()
        self.update()

    def hidePopup(self):
        if self.popup:
            self.popup.close()
        super().hidePopup()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(palette()['link']), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        x, y = self.width() - 15, self.height() / 2
        direction = -1 if self.popup is not None and not self.popup.closing else 1
        p.drawLine(QPointF(x-4, y-2*direction), QPointF(x, y+2*direction))
        p.drawLine(QPointF(x, y+2*direction), QPointF(x+4, y-2*direction))


class DropdownPanel(QFrame):
    def __init__(self, anchor):
        super().__init__(anchor, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setObjectName("dropdownPanel")
        self.anchor = anchor
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport = QScrollArea(self)
        self.viewport.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport.setWidgetResizable(True)
        self.viewport.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.choices = SlidingChoices(vertical=True, gap=2)
        self.viewport.setWidget(self.choices)
        self.indices = []
        self.active = -1
        for row in range(anchor.count()):
            model_item = anchor.model().index(row, anchor.modelColumn(), anchor.rootModelIndex())
            if not model_item.flags() & Qt.ItemFlag.ItemIsEnabled:
                continue
            item = QPushButton(anchor.itemText(row))
            item.setObjectName("dropdownOption")
            item.setCursor(Qt.CursorShape.PointingHandCursor)
            item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            item.installEventFilter(self)
            item.clicked.connect(lambda _=False, index=row: self.commit(index))
            self.indices.append(row)
            self.choices.add(item)
        self.closing = False
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(200)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.finished.connect(self._finish_motion)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = palette()
        p.setBrush(QColor(colors['panel']))
        p.setPen(QPen(QColor(colors['accent']), 1.15))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 13, 13)

    def open_at_anchor(self):
        if not self.indices:
            self.anchor.popup = None
            self.close()
            return
        anchor = self.anchor
        origin = anchor.mapToGlobal(QPoint(0, anchor.height() + 5))
        screen = QApplication.screenAt(origin) or anchor.screen()
        area = screen.availableGeometry()
        width = min(area.width(), max(anchor.width(), self.choices.sizeHint().width() + 20))
        available_below = area.bottom() - origin.y() + 1
        top = anchor.mapToGlobal(QPoint(0, -5)).y()
        nominal = min(330, self.choices.sizeHint().height() + 14)
        upward = available_below < min(nominal, 125) and top - area.top() > available_below
        height = max(1, min(nominal, top - area.top() if upward else available_below))
        x = min(max(origin.x(), area.left()), area.right() - width + 1)
        self.viewport.setGeometry(7, 7, width - 14, max(1, height - 14))
        def resize(step):
            self.setGeometry(x, top - step if upward else origin.y(), width, step)
        resize(height if reduce_motion() else 1)
        self.show()
        self.setFocus()
        self.move_to(self.indices.index(anchor.currentIndex()) if anchor.currentIndex() in self.indices else 0, False)
        if not reduce_motion():
            self.anim.setStartValue(1)
            self.anim.setEndValue(height)
            self.anim.valueChanged.connect(resize)
            self.anim.start()

    def dismiss(self):
        if self.closing:
            return
        self.closing = True
        self.anchor.update()
        if reduce_motion() or self.height() <= 1:
            self.close()
            return
        self.anim.stop()
        self.anim.setDuration(145)
        self.anim.setStartValue(self.height())
        self.anim.setEndValue(1)
        self.anim.start()

    def _finish_motion(self):
        if self.closing:
            self.close()

    def hideEvent(self, event):
        self.anim.stop()
        if self.anchor.popup is self:
            self.anchor.popup = None
            self.anchor.update()
        super().hideEvent(event)

    def mousePressEvent(self, event):
        position = event.globalPosition().toPoint()
        if self.anchor.rect().contains(self.anchor.mapFromGlobal(position)):
            # Qt normally replays an outside press into the anchor and opens it again.
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
            event.accept()
            self.dismiss()
            return
        super().mousePressEvent(event)

    def move_to(self, position, animate=True):
        self.active = max(0, min(position, len(self.indices)-1))
        self.choices.select(self.active, animate)
        self.viewport.ensureWidgetVisible(self.choices.items[self.active], 0, 1)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Enter and obj in self.choices.items:
            self.move_to(self.choices.items.index(obj))
        return super().eventFilter(obj, event)

    def commit(self, index):
        if self.closing:
            return
        self.anchor.setCurrentIndex(index)
        self.anchor.activated.emit(index)
        self.dismiss()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.move_to(self.active + (1 if key == Qt.Key.Key_Down else -1))
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self.active >= 0:
            self.commit(self.indices[self.active])
        elif key == Qt.Key.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)
