"""Small illustrated controls for the desktop workspace."""
from PySide6.QtCore import QEvent, QEasingCurve, QPoint, QPointF, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QPushButton

from gui.desktop_appearance import Mascot, MotionButton, palette, reduce_motion, theme_key
from gui.desktop_motion import SlidingChoices


JOURNAL_ART_THEMES = {'cream', 'peach', 'sprout', 'rain', 'miku'}
PROP_BOUNDS = {
    'cream': (.72, .715, .245, .265),
    'peach': (.80, .67, .175, .31),
    'sprout': (.30, .74, .25, .26),
    'rain': (.61, .75, .26, .235),
    'miku': (.75, .80, .21, .19),
}


def folder_tab(rect):
    top, bottom = rect.top(), rect.bottom()
    left, right = rect.left(), rect.right()
    shape = QPainterPath()
    shape.moveTo(left, bottom)
    shape.lineTo(left, top + 11)
    shape.quadTo(left, top, left + 12, top)
    shape.lineTo(right - 12, top)
    shape.quadTo(right, top, right, top + 11)
    shape.lineTo(right, bottom)
    shape.closeSubpath()
    return shape


class PaperSelection(QFrame):
    def paintEvent(self, event):
        key = theme_key()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(1, 3 if key != 'sprout' else 8, -1, -1)
        shape = QPainterPath()
        if key in ('cream', 'sprout', 'miku'):
            shape = folder_tab(bounds)
        else:
            shape.addRoundedRect(bounds, 10, 10)
        fill = QColor({'cream': '#4b568e', 'peach': '#a55067', 'sprout': '#bccc9f'}.get(key, palette()['solid']))
        painter.fillPath(shape, fill)
        if key == 'sprout':
            x, y = bounds.center().x(), bounds.top()
            leaf = QPainterPath(QPointF(x, y + 2))
            leaf.cubicTo(x - 11, y + 1, x - 13, y - 9, x - 7, y - 7)
            leaf.quadTo(x - 2, y - 7, x, y - 2)
            leaf.quadTo(x + 2, y - 8, x + 10, y - 7)
            leaf.quadTo(x + 14, y - 2, x, y + 2)
            painter.fillPath(leaf, QColor('#647952'))

        elif key == 'miku':
            # The selected tab carries the same rose strip as Miku's hair frames.
            clip = QRectF(bounds.right() - 9, bounds.top() + 5, 3, 11)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#efb2cf'))
            painter.drawRoundedRect(clip, 1.5, 1.5)
        elif key == 'moon':
            x = bounds.right() - 13
            y = bounds.center().y()
            moon = QPainterPath()
            moon.addEllipse(QRectF(x - 5, y - 5, 10, 10))
            shade = QPainterPath()
            shade.addEllipse(QRectF(x - 2, y - 7, 9, 9))
            painter.fillPath(moon.subtracted(shade), QColor('#f1dcac'))
        elif key == 'rain':
            x = bounds.right() - 12
            y = bounds.center().y()
            drop = QPainterPath(QPointF(x, y - 6))
            drop.cubicTo(x + 7, y + 1, x + 4, y + 5, x, y + 5)
            drop.cubicTo(x - 4, y + 5, x - 7, y + 1, x, y - 6)
            painter.fillPath(drop, QColor('#d5e7f8'))


class JournalTabs(SlidingChoices):
    def __init__(self):
        super().__init__(gap=3, highlight_type=PaperSelection)
        self.setObjectName('journalTabs')
        self.highlight.setObjectName('journalSelection')

    def paintEvent(self, event):
        super().paintEvent(event)
        key = theme_key()
        if key not in JOURNAL_ART_THEMES:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(palette()['line']), 1))
        p.setBrush(QColor(palette()['panel']))
        if key == 'peach':
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 11, 11)
        else:
            p.setBrush(QColor(palette()['wash']))
            for button in self.items:
                rect = QRectF(button.geometry()).adjusted(1, 4 if key in ('cream', 'miku') else 8, -1, -.5)
                p.drawPath(folder_tab(rect))


class JournalFigure(Mascot):
    """Reserve space in the layout. The cover composites the art into its own layers."""

    def paintEvent(self, event):
        pass


class StickerButton(MotionButton):
    """A stable hit area with a theme-specific badge beside the label."""

    def __init__(self, title, action, motif, primary=True):
        super().__init__(title)
        self.motif = motif
        self.setObjectName('stickerPrimary' if primary else 'stickerOutline')
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoDefault(False)
        self.clicked.connect(action)
        self._press = 0.0
        self._ink = QVariantAnimation(self)
        self._ink.setDuration(155)
        self._ink.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._ink.valueChanged.connect(self._set_ink)
        self.pressed.connect(lambda: self._animate_ink(1.0))
        self.released.connect(lambda: self._animate_ink(0.0))

    def _set_ink(self, value):
        self._press = value
        self.update()

    def _animate_ink(self, target):
        self._ink.stop()
        if reduce_motion():
            self._set_ink(0.0)
            return
        self._ink.setStartValue(self._press)
        self._ink.setEndValue(target)
        self._ink.start()

    def paintEvent(self, event):
        key = theme_key()
        custom = key in JOURNAL_ART_THEMES and self.motif in ('new', 'evidence')
        if not custom:
            super().paintEvent(event)
        colors = palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if custom:
            self._paint_surface(p, key)
        p.setOpacity(1.0 if self.isEnabled() else 0.45)
        size = 1.42 if self.motif == 'new' and key == 'peach' else 1.27 if self.objectName() == 'stickerPrimary' else 1.0
        p.translate(10, (self.height() - size * 25) / 2 + 3 * self._press)
        p.scale(size, size)
        edge = QColor(colors['solid'])
        fill = QColor(colors['wash'])
        p.setPen(QPen(edge, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(fill)
        art = QPainterPath()
        if self.motif == 'new' and key == 'peach':
            # A rubber stamp with a small blossom carved into its handle.
            art.moveTo(5, 17)
            art.lineTo(8, 15)
            art.cubicTo(5, 3, 20, 3, 17, 15)
            art.lineTo(21, 17)
            art.lineTo(21, 21)
            art.lineTo(5, 21)
            art.closeSubpath()
            p.setBrush(QColor(colors['accent']))
            p.drawPath(art)
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(5, 17, 16, 4), 1.1, 1.1)
            flower = QColor(colors['panel'])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(flower)
            for x, y in ((12.6, 8.2), (14.2, 9.5), (13.4, 11.2), (11.6, 11.2), (10.9, 9.5)):
                p.drawEllipse(QPointF(x, y), 1.05, 1.05)
        elif self.motif == 'new' and key == 'miku':
            p.drawRoundedRect(QRectF(3, 6, 20, 16), 3, 3)
            p.setPen(QPen(QColor(colors['flare']), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(8, 3), QPointF(8, 8))
            p.drawLine(QPointF(18, 3), QPointF(18, 8))
            p.setPen(QPen(edge, 1.35))
            self._plus(p, 13, 14)
        elif self.motif == 'new' and key == 'cream':
            art.moveTo(5, 2)
            art.lineTo(21, 2)
            art.lineTo(21, 23)
            art.lineTo(13, 19)
            art.lineTo(5, 23)
            art.closeSubpath()
            p.drawPath(art)
            self._plus(p, 13, 10)
        elif self.motif == 'new':
            p.drawRoundedRect(QRectF(3, 5, 20, 17), 3, 3)
            p.drawLine(QPointF(8, 3), QPointF(8, 7))
            p.drawLine(QPointF(18, 3), QPointF(18, 7))
            self._plus(p, 13, 14)
        elif self.motif == 'evidence' and key == 'sprout':
            art.moveTo(13, 6)
            art.quadTo(8, 3, 3, 5)
            art.lineTo(3, 18)
            art.quadTo(8, 16, 13, 20)
            art.quadTo(18, 16, 23, 18)
            art.lineTo(23, 5)
            art.quadTo(18, 3, 13, 6)
            art.closeSubpath()
            p.drawPath(art)
            p.drawLine(QPointF(13, 6), QPointF(13, 20))
        elif self.motif == 'evidence':
            p.drawRoundedRect(QRectF(7, 8, 17, 13), 4, 4)
            art.addRoundedRect(QRectF(2, 4, 17, 13), 4, 4)
            p.drawPath(art)
            p.drawLine(QPointF(5, 10), QPointF(15, 10))
            p.drawLine(QPointF(5, 13), QPointF(12, 13))
        else:
            p.drawRoundedRect(QRectF(2, 5, 22, 15), 3, 3)
            p.drawLine(QPointF(3, 8), QPointF(13, 14))
            p.drawLine(QPointF(13, 14), QPointF(23, 8))
            if self.motif == 'track':
                self._plus(p, 20, 19)

    def _paint_surface(self, p, key):
        colors = palette()
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        primary = self.motif == 'new'
        if primary:
            base = QColor({'peach': '#a55067', 'sprout': '#526b45'}.get(key, colors['solid']))
            fill = base.lighter(round(100 + self._phase * 9))
            ink = QColor('#fffafa')
        else:
            fill = QColor(colors['wash'] if self._phase else colors['panel'])
            ink = QColor(colors['link'])
        if not self.isEnabled():
            fill, ink = QColor(colors['wash']), QColor(colors['muted'])
        shape = QPainterPath()
        radius = 15 if key == 'sprout' or not primary else 10
        if key == 'cream' and primary:
            body = QRectF(rect)
            body.setBottom(rect.bottom() - 5)
            shape.addRoundedRect(body, 10, 10)
            ribbon = QPainterPath(QPointF(rect.left() + 5, body.bottom() - 7))
            ribbon.lineTo(rect.left() + 45, body.bottom() - 7)
            ribbon.lineTo(rect.left() + 45, rect.bottom())
            ribbon.lineTo(rect.left() + 25, rect.bottom() - 5)
            ribbon.lineTo(rect.left() + 5, rect.bottom())
            ribbon.closeSubpath()
            shape = shape.united(ribbon)
        else:
            shape.addRoundedRect(rect, radius, radius)
        p.fillPath(shape, fill)
        p.setPen(QPen(QColor(colors['accent'] if self.hasFocus() else colors['line']), 1.1))
        if not primary or self.hasFocus():
            p.drawPath(shape)
        if primary and key == 'peach':
            p.setPen(QPen(QColor('#c87c89'), 1.2))
            p.drawLine(QPointF(52, 8), QPointF(52, self.height() - 8))
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                            max(0, self.width() - 65))
        p.setPen(ink)
        p.drawText(rect.adjusted(56 if primary else 43, 0, -10, -3 if primary and key == 'cream' else 0),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    @staticmethod
    def _plus(painter, x, y):
        painter.drawLine(QPointF(x - 2.8, y), QPointF(x + 2.8, y))
        painter.drawLine(QPointF(x, y - 2.8), QPointF(x, y + 2.8))


class EventPaper(QFrame):
    """Draw the active journal theme’s fold or margin marker."""

    def paintEvent(self, event):
        super().paintEvent(event)
        colors = palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        x = self.width() - 2
        theme = theme_key()
        if theme != 'peach':
            mark = QColor(colors['accent'])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(mark)
            p.drawRoundedRect(QRectF(1, 15, 4, 28 if theme == 'cream' else 54), 2, 2)
            return
        fold = QPainterPath()
        fold.moveTo(x - 21, 1)
        fold.lineTo(x, 22)
        fold.lineTo(x - 17, 20)
        fold.quadTo(x - 21, 19, x - 21, 15)
        fold.closeSubpath()
        p.setPen(QPen(QColor(colors['line']), 1))
        p.setBrush(QColor(colors['wash']))
        p.drawPath(fold)


class JournalHeader(QFrame):
    """An illustrated cover with the working toolbar mounted on its folded sheet."""

    def __init__(self):
        super().__init__()
        self.setObjectName('plannerDock')
        self.commands = None
        self.figure = None
        self.attachment = None
        self._prop_action = None
        self.prop_button = QPushButton(self)
        self.prop_button.setObjectName('journalProp')
        self.prop_button.setAutoDefault(False)
        self.prop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prop_button.clicked.connect(self._activate_prop)
        self.prop_button.hide()
        self._place_timer = QTimer(self)
        self._place_timer.setSingleShot(True)
        self._place_timer.timeout.connect(self._place_prop)

    def set_figure(self, figure):
        self.figure = figure
        figure.installEventFilter(self)
        figure.parentWidget().installEventFilter(self)

    def bind_attachment(self, target=None, action=None, caption=''):
        self.attachment = target
        self._prop_action = action
        self.prop_button.setAccessibleName(caption)
        self.prop_button.setToolTip(caption)
        if action is None:
            self.prop_button.hide()
        self._place_timer.start(0)
        self.update()

    def refresh_attachment(self):
        self._place_timer.start(0)

    def _activate_prop(self):
        if self._prop_action is not None:
            self._prop_action()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide):
            self._place_timer.start(0)
        return super().eventFilter(obj, event)

    def event(self, event):
        timer = getattr(self, '_place_timer', None)
        if timer is not None and event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize, QEvent.Type.Show):
            timer.start(0)
        return super().event(event)

    def _place_prop(self):
        bounds = self.figure_bounds()
        zone = PROP_BOUNDS.get(theme_key())
        target = self.attachment
        if (self._prop_action is None or zone is None or bounds.isEmpty()
                or target is None or not target.isVisibleTo(self)):
            self.prop_button.hide()
            return
        x, y, w, h = zone
        hotspot = QRectF(bounds.left() + x * bounds.width(), bounds.top() + y * bounds.height(),
                         w * bounds.width(), h * bounds.height())
        self.prop_button.setGeometry(hotspot.toAlignedRect())
        self.prop_button.show()
        self.prop_button.raise_()

    def paper_edge(self):
        return self.commands.geometry().top() + 1 if self.commands else 80

    def figure_bounds(self):
        figure = self.figure
        if figure is None or figure.isHidden():
            return QRectF()
        image = figure.pixmap()
        if image.isNull():
            return QRectF()
        size = image.deviceIndependentSize()
        pos = figure.mapTo(self, QPoint(0, 0))
        return QRectF(pos.x() + (figure.width() - size.width()) / 2,
                      pos.y() + figure.height() - size.height(), size.width(), size.height())

    def _draw_attachment(self, painter, figure, key):
        target = self.attachment
        if target is None or not target.isVisibleTo(self) or not self.isAncestorOf(target):
            return
        top_left = target.mapTo(self, QPoint(0, 0))
        target_top = top_left.y()
        if target_top <= figure.top():
            return
        prop_x, prop_y, half_width, fill, ink = {
            'sprout': (.43, .86, 25, '#fae4cf', '#edcbb0'),
            'peach': (.88, .79, 15, '#f9e7c7', '#ead1ad'),
            'cream': (.84, .84, 10, '#4b568e', '#4b568e'),
            'rain': (.73, .91, 17, '#dfebf8', '#a7bfdc'),
            'miku': (.85, .95, 14, '#bcdee3', '#73bbc3'),
        }[key]
        x = figure.left() + figure.width() * prop_x
        y = figure.top() + figure.height() * prop_y
        pad = half_width + 3
        end = min(top_left.x() + target.width() - pad, max(top_left.x() + pad, x))
        bottom = target_top + 5
        path = QPainterPath(QPointF(x - half_width, y))
        path.quadTo(x, y - half_width * .36, x + half_width, y)
        path.cubicTo(x + half_width, y + 12, end + half_width, target_top - 7, end + half_width + 4, bottom)
        path.lineTo(end - half_width - 4, bottom)
        path.cubicTo(end - half_width, target_top - 7, x - half_width, y + 12, x - half_width, y)
        path.closeSubpath()
        painter.save()
        painter.setPen(QPen(QColor(ink), 1))
        painter.setBrush(QColor(fill))
        painter.drawPath(path)
        painter.restore()

    def paintEvent(self, event):
        super().paintEvent(event)
        colors = palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        outline = QPainterPath()
        outline.moveTo(bounds.left(), bounds.bottom())
        outline.lineTo(bounds.left(), 15)
        outline.quadTo(bounds.left(), bounds.top(), 15, bounds.top())
        outline.lineTo(bounds.right() - 15, bounds.top())
        outline.quadTo(bounds.right(), bounds.top(), bounds.right(), 15)
        outline.lineTo(bounds.right(), bounds.bottom())
        p.setClipPath(outline)
        key = theme_key()
        wash = QColor(colors['wash'])
        if key in JOURNAL_ART_THEMES:
            p.fillPath(outline, QColor(colors['panel']))
            wash.setAlpha(97)
        p.fillPath(outline, wash)

        w, h = bounds.width(), bounds.height()
        y = self.paper_edge()
        figure = self.figure_bounds()
        layered = key in JOURNAL_ART_THEMES and not figure.isEmpty()
        if layered:
            y = figure.bottom() - figure.height() * .08
        if key == 'peach':
            # Large, low-contrast petal contours form the colored paper behind the character.
            tone = QColor(colors['accent'])
            tone.setAlpha(55)
            petal = QPainterPath()
            petal.moveTo(0, y)
            for index in range(6):
                x = w * index / 6
                step = w / 6
                rise = 25 + index % 3 * 8
                petal.cubicTo(x + step * .23, y - rise, x + step * .64, y - rise, x + step, y)
            petal.lineTo(w, h)
            petal.lineTo(0, h)
            petal.closeSubpath()
            p.fillPath(petal, tone)

        lip = QPainterPath()
        if key in ('cream', 'miku'):
            # A single divider rises on the right like the pocket of a desktop planner.
            lip.moveTo(0, y - 4)
            lip.lineTo(w * .53, y - 4)
            lip.cubicTo(w * .59, y - 4, w * .61, y, w * .66, y)
            lip.lineTo(w, y)
        elif key in ('sprout', 'rain'):
            lip.moveTo(0, y)
            if key == 'rain':
                lip.lineTo(w * .55, y)
                lip.cubicTo(w * .60, y, w * .60, y - 12, w * .65, y - 12)
                lip.lineTo(w * .90, y - 12)
                lip.quadTo(w * .95, y - 12, w, y)
            else:
                lip.lineTo(w, y)
        else:
            lip.moveTo(0, y)
            lip.quadTo(5, y - 9, 18, y - 9)
            lip.lineTo(257, y - 9)
            lip.cubicTo(275, y - 9, 275, y + 2, 293, y + 2)
            lip.lineTo(w, y + 2)
        edge = QPainterPath(lip)
        lip.lineTo(w, h)
        lip.lineTo(0, h)
        lip.closeSubpath()
        p.fillPath(lip, QColor(colors['panel']))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(colors['line']), 1))
        p.drawPath(edge)
        if layered:
            self._draw_attachment(p, figure, key)
        if not figure.isEmpty():
            # The art already has a shaped alpha edge. Keep the paper behind the entire figure.
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(figure.topLeft(), self.figure.pixmap())
        p.setClipping(False)
        p.drawPath(outline)


class SceneRibbon(QFrame):
    """The conversation preview and tracking setup use different paper edges."""

    def __init__(self, scene):
        super().__init__()
        self.scene = scene

    def paintEvent(self, event):
        super().paintEvent(event)
        colors = palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width() - 1.0, self.height() - 1.0
        edge = QPainterPath()
        edge.moveTo(1, 12)
        edge.quadTo(1, 1, 12, 1)
        if self.scene == 'data':
            edge.lineTo(w * .49, 1)
            edge.quadTo(w * .52, 1, w * .54, 7)
            edge.lineTo(w - 12, 7)
        else:
            edge.lineTo(w - 12, 1)
        edge.quadTo(w, 1 if self.scene == 'chat' else 7, w, 14)
        edge.lineTo(w, h - 16)
        edge.quadTo(w, h - 6, w - 11, h - 6)
        if self.scene == 'chat':
            edge.lineTo(33, h - 6)
            edge.lineTo(21, h)
            edge.lineTo(21, h - 6)
        edge.lineTo(11, h - 6)
        edge.quadTo(1, h - 6, 1, h - 17)
        edge.closeSubpath()
        p.setPen(QPen(QColor(colors['line']), 1))
        p.setBrush(QColor(colors['wash']))
        p.drawPath(edge)
        if theme_key() == 'miku':
            p.setPen(QPen(QColor(colors['accent']), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(w * .56, h - 8), QPointF(w - 16, h - 8))
