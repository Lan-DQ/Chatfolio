from datetime import datetime
from html import escape

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QStyledItemDelegate,
    QStyle, QVBoxLayout, QWidget,
)

from gui.desktop_style import icon
from gui.desktop_appearance import MotionButton, palette, stationery_theme


def label(text="", name="", wrap=False):
    result = QLabel(str(text))
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setObjectName(name)
    result.setWordWrap(wrap)
    return result


def button(text, slot=None, name="", symbol=""):
    result = MotionButton(text)
    result.setObjectName(name)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    if symbol:
        result.setProperty("themeIcon", symbol)
        refresh_button_icon(result, symbol)
        result.setIconSize(QSize(17, 17))
    if slot:
        result.clicked.connect(slot)
    result.setAutoDefault(False)
    return result


def refresh_button_icon(button, symbol):
    name = button.objectName()
    light_icon = name == "primary" or (name == "heroButton" and not stationery_theme())
    button.setIcon(icon(symbol, "#ffffff" if light_icon else palette()["link"]))


def refresh_button_icons(root):
    for button in root.findChildren(MotionButton):
        symbol = button.property("themeIcon")
        if symbol:
            refresh_button_icon(button, symbol)


def box(parent=None, horizontal=False, margins=(0, 0, 0, 0), spacing=8):
    result = QHBoxLayout(parent) if horizontal else QVBoxLayout(parent)
    result.setContentsMargins(*margins)
    result.setSpacing(spacing)
    return result


def card(name="panel", horizontal=False, margins=(15, 12, 15, 12), spacing=8):
    frame = QFrame()
    frame.setObjectName(name)
    return frame, box(frame, horizontal, margins, spacing)


def scroll(content):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    content.setObjectName("scrollBody")
    area.setWidget(content)
    return area


def empty_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        if item.layout():
            empty_layout(item.layout())


def datetime_text(value, short=False):
    if not value:
        return "—"
    try:
        moment = datetime.fromtimestamp(float(value))
    except (ValueError, TypeError, OverflowError, OSError):
        return str(value).replace("T", " ")[:16]
    fmt = "%H:%M" if short and moment.date() == datetime.now().date() else "%m/%d" if short else "%m/%d %H:%M"
    return moment.strftime(fmt)


def avatar(painter, rect, category, image=None):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    base, mark = {
        "group": ("#dcebd3", "#517e54"), "service": ("#e9e8d9", "#7e7058"),
        "private": ("#dce9e3", "#477968"),
    }.get(category, ("#dcebd3", "#517e54"))
    painter.setBrush(QColor(base))
    painter.drawRoundedRect(rect, 11, 11)
    if image is not None and not image.isNull():
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addRoundedRect(rect, 11, 11)
        painter.setClipPath(path)
        painter.drawImage(rect, image)
    else:
        painter.translate(rect.x(), rect.y())
        painter.scale(rect.width() / 40, rect.height() / 40)
        painter.setBrush(QColor(mark))
        if category == "group":
            painter.drawEllipse(QRectF(10, 11, 8, 8))
            painter.drawEllipse(QRectF(22, 11, 8, 8))
            painter.drawRoundedRect(QRectF(7, 21, 13, 8), 4, 4)
            painter.drawRoundedRect(QRectF(20, 21, 13, 8), 4, 4)
        elif category == "service":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(mark), 1.7))
            painter.drawRoundedRect(QRectF(11, 10, 18, 20), 3, 3)
            painter.drawLine(15, 16, 25, 16)
            painter.drawLine(15, 21, 25, 21)
            painter.drawLine(15, 25, 21, 25)
        else:
            painter.drawEllipse(QRectF(15, 10, 10, 10))
            painter.drawRoundedRect(QRectF(11, 22, 18, 10), 5, 5)
    painter.restore()


class ElidedButton(MotionButton):
    def __init__(self, text, slot, name):
        super().__init__()
        self.full_text = text
        self.setObjectName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setToolTip(text)
        self.setAccessibleName(text)
        self.setAutoDefault(False)
        self.clicked.connect(slot)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideRight, max(0, self.width() - 13)))


class SessionsModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.selected = set()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return row.get("title", "")
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.CheckStateRole:
            return Qt.CheckState.Checked if row["id"] in self.selected else Qt.CheckState.Unchecked
        if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            return row.get("title", "")

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def toggle(self, session_id):
        if session_id in self.selected:
            self.selected.remove(session_id)
        else:
            self.selected.add(session_id)
        self.refresh_selection()

    def refresh_selection(self):
        if self.rows:
            self.dataChanged.emit(self.index(0), self.index(len(self.rows) - 1))


class SessionDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.images = {}

    def sizeHint(self, option, index):
        return QSize(230, 62)

    def paint(self, painter, option, index):
        row = index.data(Qt.ItemDataRole.UserRole)
        rect = option.rect.adjusted(0, 2, -1, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        theme = palette()
        if selected or hover:
            painter.setBrush(QColor(theme["wash"] if selected else theme["paper"]))
            painter.drawRoundedRect(rect, 10, 10)
        checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
        square = QRectF(rect.x() + 10, rect.center().y() - 7, 14, 14)
        painter.setBrush(QColor(theme["solid"] if checked else theme["panel"]))
        painter.setPen(QPen(QColor(theme["solid"] if checked else theme["muted"]), 1))
        painter.drawRoundedRect(square, 4, 4)
        if checked:
            painter.setPen(QPen(QColor("#ffffff"), 1.6))
            painter.drawLine(square.topLeft() + QPointF(3, 7),
                             square.topLeft() + QPointF(6, 10))
            painter.drawLine(square.topLeft() + QPointF(6, 10),
                             square.topLeft() + QPointF(11, 4))
        image = None
        source = row.get("avatar")
        if source and isinstance(source, (str, bytes, bytearray)):
            key = source if isinstance(source, str) else row["id"]
            if key not in self.images:
                if len(self.images) >= 96:
                    self.images.pop(next(iter(self.images)))
                loaded = QImage(source) if isinstance(source, str) else QImage.fromData(bytes(source))
                self.images[key] = loaded.scaled(72, 72, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                 Qt.TransformationMode.SmoothTransformation)
            image = self.images[key]
        avatar(painter, QRectF(rect.x() + 34, rect.center().y() - 18, 37, 37), row.get("category"), image)
        time = datetime_text(row.get("timestamp"), True)
        x = rect.x() + 81
        font = QFont(option.font)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(theme["text"]))
        title = str(row.get("title") or row["id"])
        limit = max(0, rect.width() - 145)
        elided = QFontMetrics(font).elidedText(title, Qt.TextElideMode.ElideRight, limit)
        painter.drawText(QRect(x, rect.y() + 8, limit, 20), Qt.AlignmentFlag.AlignVCenter, elided)
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(QColor(theme["muted"]))
        painter.drawText(QRect(rect.right() - 59, rect.y() + 7, 51, 20),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, time)
        pieces = []
        if row.get("pinned"):
            pieces.append("置顶")
        if row.get("tracked"):
            pieces.append("追踪中")
        pieces.append(str(row.get("summary") or "暂无消息预览").replace("\n", " "))
        line = " · ".join(pieces)
        limit = max(0, rect.width() - 90)
        painter.drawText(QRect(x, rect.y() + 30, limit, 19), Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(font).elidedText(line, Qt.TextElideMode.ElideRight, limit))
        painter.restore()


def html_text(value):
    return escape(str(value or "")).replace("\n", "<br>")
