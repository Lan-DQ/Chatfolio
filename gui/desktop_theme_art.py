"""Illustrated side rail accents shared by the workspace pages."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from gui.desktop_appearance import THEME_ASSETS, theme_key


class RailThemeArt(QWidget):
    """Place the active theme's sticker above the account and settings controls."""

    def __init__(self):
        super().__init__()
        self.theme = None
        self.art = QPixmap()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        key = theme_key()
        if self.theme != key:
            self.art = QPixmap(str(THEME_ASSETS / key / 'rail.png'))
            self.theme = key
        available = min(self.height() - 8, self.width() - 12, 92)
        if self.art.isNull() or available < 28:
            return
        scale = available / max(self.art.width(), self.art.height())
        width = self.art.width() * scale
        height = self.art.height() * scale
        x = (self.width() - width) / 2
        if key == 'peach':
            x = 8
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(QRectF(x, self.height() - height - 5, width, height), self.art, QRectF(self.art.rect()))
