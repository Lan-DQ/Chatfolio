from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


COLORS = {
    "paper": "#f5f6f0", "white": "#ffffff", "ink": "#1b2920", "muted": "#5b6b5f",
    "forest": "#193b2c", "accent": "#dbf496", "line": "#e3e9de", "wash": "#eff4e9",
    "green": "#246848", "orange": "#8e4d22", "red": "#9b3e36",
}

STYLE = """
QWidget { font-family: "Microsoft YaHei UI", "Segoe UI"; font-size: 13px; color: #1b2920; }
QMainWindow, QWidget#workspace, QDialog, QWidget#plain { background: #f5f6f0; }
QWidget#rail { background: #193b2c; }
QWidget#brandIcon { background: #dbf496; border-radius: 13px; }
QLabel#brand { color: #f4f8ed; font-size: 17px; font-weight: 700; }
QLabel#brandSub, QLabel#railMuted { color: #a9c7b6; font-size: 11px; }
QFrame#rule { background: #e3e9de; min-height: 1px; max-height: 1px; }
QFrame#railRule { background: #345745; min-height: 1px; max-height: 1px; }
QPushButton { background: #ffffff; border: 1px solid #dce5d9; border-radius: 9px;
              min-height: 34px; padding: 0 12px; font-weight: 600; }
QPushButton:hover { background: #edf3e7; border-color: #bed1b9; }
QPushButton:pressed { background: #e0edd8; }
QPushButton:focus { border: 1px solid #56876a; }
QPushButton:disabled { background: #f0f2ed; color: #899285; border-color: #e4e8e0; }
QPushButton#nav { text-align: left; padding-left: 15px; min-height: 43px; border: 1px solid transparent;
                 background: transparent; color: #c9ded1; font-weight: 600; }
QPushButton#nav:hover { background: #244936; color: #ffffff; }
QPushButton#nav:focus { border-color: #a0bd94; }
QPushButton#nav:checked { background: #dbf496; color: #193b2c; }
QPushButton#primary { background: #254e39; border-color: #254e39; color: #ffffff; }
QPushButton#primary:hover { background: #336447; }
QPushButton#primary:pressed { background: #1b3e2b; }
QPushButton#primary:disabled { background: #e8ece5; color: #849381; border-color: #e0e7dd; }
QPushButton#quiet { background: transparent; border-color: transparent; color: #3c624d; }
QPushButton#quiet:hover, QPushButton#quiet:focus { background: #edf3e7; border-color: #d4e3ce; }
QPushButton#danger { color: #9b3e36; }
QPushButton#danger:hover { background: #f9ebe6; border-color: #ecd6cf; }
QPushButton#chip { min-height: 28px; padding: 0 12px; font-weight: 500; }
QPushButton#chip:checked { background: #e1ecd9; border-color: #cfdfc5; color: #254e39; font-weight: 700; }
QLabel#kicker { color: #3f7157; font-size: 11px; font-weight: 700; }
QLabel#title { font-size: 30px; font-weight: 700; color: #1b2920; }
QLabel#section { font-size: 17px; font-weight: 700; color: #1b2920; }
QLabel#large { font-size: 21px; font-weight: 700; color: #1b2920; }
QLabel#muted { color: #5b6b5f; }
QLabel#small { font-size: 11px; color: #617263; }
QLabel#success { color: #246848; font-weight: 700; }
QLabel#error { color: #9b3e36; font-weight: 600; }
QLabel#badge, QLabel#badgeOk { border-radius: 9px; padding: 5px 9px; font-size: 11px;
              font-weight: 700; background: #ecf0e8; color: #516454; }
QLabel#badgeOk { background: #e6f2dd; color: #326543; }
QFrame#panel { background: #ffffff; border: 1px solid #e3e9de; border-radius: 15px; }
QFrame#intro { background: #eaf1e4; border: 1px solid #dbe8d4; border-radius: 15px; }
QFrame#rowCard { background: #f7f9f4; border: 1px solid #e4ebdf; border-radius: 11px; }
QFrame#urgent { background: #fdf4df; border: 1px solid #f0e4c6; border-radius: 12px; }
QFrame#overdue { background: #faece7; border: 1px solid #eddbd4; border-radius: 12px; }
QLineEdit, QDateEdit, QSpinBox, QComboBox, QTextEdit { background: #fbfcf9; color: #1b2920;
  border: 1px solid #dce5d9; border-radius: 8px; padding: 6px 9px; selection-background-color: #c9e2bd;
  selection-color: #1b2920; min-height: 24px; }
QLineEdit:focus, QDateEdit:focus, QSpinBox:focus, QComboBox:focus, QTextEdit:focus { border-color: #598769; background: white; }
QComboBox::drop-down { border: 0; width: 22px; }
QComboBox QAbstractItemView { background: white; border: 1px solid #dce5d9;
                               color: #1b2920; selection-background-color: #e1ecd9; selection-color: #1b2920; }
QToolTip { background: #254e39; color: white; border: 0; padding: 5px; }
QListView { border: 0; border-radius: 6px; background: #ffffff; outline: 0; }
QTextBrowser { background: #ffffff; border: 0; color: #1b2920; selection-background-color: #dcead5; }
QScrollArea { border: 0; background: transparent; }
QWidget#scrollBody { background: transparent; }
QScrollBar:vertical { width: 9px; background: transparent; margin: 2px 1px; }
QScrollBar:horizontal { height: 9px; background: transparent; margin: 1px 2px; }
QScrollBar::handle { background: #c5d3c2; border-radius: 3px; min-height: 25px; min-width: 25px; }
QScrollBar::handle:hover { background: #9fba9d; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QFrame#monthCell { background: #ffffff; border: 2px solid #e8ede5; border-radius: 8px; }
QFrame#monthCell[other="true"] { background: #f7f9f4; }
QFrame#monthCell[active="true"] { border-color: #a7c39a; }
QLabel#weekday { color: #566c5b; font-size: 11px; font-weight: 600; }
QPushButton#dateButton { background: transparent; border: 1px solid transparent; font-size: 12px;
                          min-height: 22px; text-align: left; padding: 0 5px; font-weight: 700; }
QPushButton#dateButton:hover, QPushButton#dateButton:focus { background: #dfead9; }
QPushButton#dateButton[today="true"] { background: #254e39; color: white; }
QPushButton#dateButton[other="true"] { color: #748577; }
QPushButton#eventChip { background: #e9f1e3; color: #1b2920; border: 1px solid transparent;
                         border-radius: 5px; min-height: 19px; padding: 0 4px; text-align: left; font-size: 11px; }
QPushButton#agendaItem { min-height: 36px; text-align: left; padding: 0 7px; }
QPushButton#eventChip[deadline="true"] { background: #fbefda; border-color: #f0e4c6; }
QPushButton#eventChip[overdue="true"], QPushButton#agendaItem[overdue="true"] {
    background: #faece7; border-color: #eddbd4; }
QPushButton#eventChip[done="true"], QPushButton#agendaItem[done="true"] {
    color: #174c43; background: #cceae0; border-color: #80baa9; }
QLabel#completedBadge { color: #174c43; background: #cceae0; border: 1px solid #80baa9;
                        border-radius: 8px; padding: 4px 8px; font-size: 11px; font-weight: 700; }
QLabel#overdueBadge { color: #9b3e36; background: #faece7; border: 1px solid #eddbd4;
                      border-radius: 8px; padding: 4px 8px; font-size: 11px; font-weight: 700; }
QPushButton#eventChip:hover, QPushButton#eventChip:focus { border-color: #9cb293; }
QPushButton#eventChip[more="true"] { background: transparent; color: #4e6d51; }
QProgressBar { border: 0; background: #e4ecdf; border-radius: 2px; max-height: 4px; }
QProgressBar::chunk { background: #648f64; border-radius: 2px; }
"""

ICON_LINES = {
    "guide": [[(4, 5), (10, 5), (12, 7), (14, 5), (20, 5), (20, 18), (14, 18), (12, 20),
               (10, 18), (4, 18), (4, 5)], [(12, 7), (12, 20)]],
    "person": [[(5, 20), (5, 17), (8, 14), (16, 14), (19, 17), (19, 20)]],
    "theme": [[(12, 3), (14, 9), (21, 12), (14, 14), (12, 21), (10, 14), (3, 12), (10, 9), (12, 3)]],
    "chat": [[(4, 4), (20, 4), (20, 15), (10, 15), (5, 19), (5, 15), (4, 15), (4, 4)],
             [(8, 9), (16, 9)]],
    "data": [[(4, 7), (20, 7), (18, 4), (6, 4), (4, 7), (4, 19), (20, 19), (20, 7)],
             [(9, 11), (15, 11)]],
    "calendar": [[(4, 6), (20, 6), (20, 20), (4, 20), (4, 6)], [(4, 10), (20, 10)],
                 [(8, 3), (8, 7)], [(16, 3), (16, 7)], [(8, 14), (11, 14)], [(13, 14), (16, 14)]],
    "settings": [[(12, 3), (16, 5), (20, 8), (20, 16), (16, 19), (12, 21), (8, 19), (4, 16), (4, 8), (8, 5), (12, 3)]],
    "search": [[(15, 15), (20, 20)]],
    "clock": [[(12, 7), (12, 12), (15, 14)], [(12, 3), (18, 6), (21, 12), (18, 18), (12, 21), (6, 18), (3, 12), (6, 6), (12, 3)]],
    "check": [[(5, 12), (10, 17), (19, 7)]],
    "pause": [[(9, 6), (9, 18)], [(15, 6), (15, 18)]],
    "refresh": [[(19, 4), (19, 9), (14, 9)], [(5, 20), (5, 15), (10, 15)]],
    "plus": [[(12, 5), (12, 19)], [(5, 12), (19, 12)]],
    "folder": [[(3, 6), (10, 6), (12, 8), (21, 8), (21, 19), (3, 19), (3, 6)]],
    "left": [[(14, 6), (8, 12), (14, 18)]],
    "right": [[(9, 6), (15, 12), (9, 18)]],
    "link": [[(10, 9), (14, 5), (18, 5), (20, 7), (20, 10), (16, 14)], [(14, 15), (10, 19), (6, 19), (4, 17), (4, 14), (8, 10)], [(9, 15), (15, 9)]],
    "plugin": [[(5, 10), (19, 10), (19, 13), (17, 16), (7, 16), (5, 13), (5, 10)],
               [(9, 10), (9, 5)], [(15, 10), (15, 5)], [(12, 16), (12, 21)]],
    "logo": [[(5, 6), (19, 6), (19, 16), (13, 16), (9, 19), (9, 16), (5, 16), (5, 6)],
             [(8, 10), (16, 10)], [(8, 13), (13, 13)]],
}


def icon(name, color="#254e39"):
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(2)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.65)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    for line in ICON_LINES.get(name, []):
        path = QPainterPath(QPointF(*line[0]))
        for point in line[1:]:
            path.lineTo(QPointF(*point))
        painter.drawPath(path)
    if name == "settings":
        painter.drawEllipse(QRectF(9, 9, 6, 6))
    if name == "search":
        painter.drawEllipse(QRectF(4, 4, 12, 12))
    if name == "person":
        painter.drawEllipse(QRectF(8, 4, 8, 8))
    if name == "refresh":
        painter.drawArc(QRectF(4, 4, 16, 16), 25 * 16, 140 * 16)
        painter.drawArc(QRectF(4, 4, 16, 16), 205 * 16, 140 * 16)
    painter.end()
    return QIcon(pixmap)
