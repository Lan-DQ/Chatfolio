"""Appearance palettes, responsive highlights, and desktop motion."""
from pathlib import Path
import re

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QVariantAnimation, Qt, QSettings
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton


DEFAULT_THEME = 'cream'
THEME_ASSETS = Path(__file__).with_name('theme_assets')
ILLUSTRATED_THEMES = {
    'cream': '白发猫耳 · 雪白底、鸢蓝按键、淡紫阴影',
    'peach': '粉发团子 · 桃粉暖色、花章细节',
    'sprout': '芽精灵 · 燕麦奶油底、鼠尾草绿',
    'moon': '紫发魔女 · 哑光蓝紫、夜间阅读',
    'miku': 'Q 版初音未来 · 青绿手账、玫红发扣',
    'rain': '雨帽观测员 · 银蓝雨披、云朵便签',
}
THEMES = {
    'cream': ('雪绒猫耳', '#f4f5fc', '#fdfdff', '#252847', '#555d79', '#eeedf9', '#a4aedc', '#d9def0', '#e7eaf9', '#4a548a', '#4b568e', '#c0c9f0'),
    'peach': ('桃花贴纸', '#fff3e9', '#fffbf5', '#402931', '#77585c', '#f9e2da', '#dd9ca0', '#eed4cc', '#fbe5df', '#963f59', '#8b3e51', '#e8b2ae'),
    'sprout': ('芽芽便笺', '#f8f2e5', '#fffbf1', '#30392a', '#586149', '#f1ead8', '#a4b185', '#e4dac5', '#e9eddb', '#49633c', '#455c39', '#bcc894'),
    'moon': ('月雾蓝紫', '#20233b', '#292d48', '#f5efff', '#c0bed7', '#23243c', '#aaa1db', '#454a6c', '#373958', '#d6c7ff', '#624c98', '#a499d9'),
    'miku': ('初音未来', '#edf6f7', '#fbfdfc', '#183445', '#4d6675', '#dceff1', '#66b8c3', '#bbd9de', '#dff0f1', '#135f72', '#11677a', '#efb2cf'),
    'rain': ('晴雨银蓝', '#eaf0f8', '#f8fbff', '#24364e', '#475e77', '#dfe8f4', '#93aecb', '#cedbea', '#e2ebf7', '#355e8a', '#365c83', '#a7bfdc'),
    'iris': ('鸢尾紫', '#f1eff9', '#ffffff', '#201733', '#615772', '#25203f', '#9876fc', '#e4def0', '#ece5ff', '#6345c4', '#5338a0', '#b188ff'),
    'ocean': ('晴海蓝', '#edf4fa', '#ffffff', '#122b43', '#4b657b', '#122c50', '#48aafb', '#d7e5f1', '#e0f1ff', '#1463a3', '#154b80', '#65d6ff'),
    'ember': ('琥珀橙', '#faf1eb', '#fffdf9', '#392317', '#765c4e', '#3b2329', '#ff995e', '#eddcd1', '#ffeadb', '#9c4524', '#843725', '#ffd192'),
    'night': ('夜航深色', '#14152a', '#21233c', '#f4efff', '#bebad2', '#15162b', '#a088ff', '#3e4160', '#333554', '#c3b3ff', '#7356d9', '#96a6ff'),
}

_ROLES = ('paper', 'panel', 'text', 'muted', 'rail', 'accent', 'line', 'wash', 'link', 'solid', 'flare')
_current = DEFAULT_THEME


def palette():
    return dict(zip(_ROLES, THEMES[_current][1:]))


def appearance():
    settings = QSettings('WeChatExportPlus', 'Appearance')
    name = settings.value('theme', DEFAULT_THEME)
    return name if name in THEMES else DEFAULT_THEME, settings.value('reduce_motion', False, type=bool)


def theme_key():
    return _current


def illustrated_theme():
    return _current in ILLUSTRATED_THEMES


def stationery_theme():
    return illustrated_theme()


def nav_ink():
    return palette()['link'] if stationery_theme() else '#e0ceff'


def app_icon(name=None):
    theme = _current if name is None else name
    path = (THEME_ASSETS / theme / 'app.ico' if theme in ILLUSTRATED_THEMES
            else Path(__file__).with_name('desktop_icon.ico'))
    return QIcon(str(path)) if path.is_file() else QIcon()


class Mascot(QLabel):
    def __init__(self, scene, height=80, max_width=116):
        super().__init__()
        self.scene = scene
        self.max_width = max_width
        self.setFixedHeight(height)
        self.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.refresh()

    def refresh(self, scene=None):
        if scene is not None:
            self.scene = scene
        path = THEME_ASSETS / _current / f'{self.scene}.png'
        if self.scene == 'calendar-overlap' and not path.is_file():
            path = path.with_name('calendar.png')
        art = QPixmap(str(path)) if path.is_file() else QPixmap()
        if art.isNull():
            self.clear()
            self.hide()
            return
        scale = self.devicePixelRatioF()
        art = art.scaled(round(self.max_width * scale), round(self.height() * scale),
                         Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        art.setDevicePixelRatio(scale)
        self.setFixedWidth(round(art.deviceIndependentSize().width()))
        self.setPixmap(art)
        self.show()


def reduce_motion():
    app = QApplication.instance()
    return bool(app.property('reduceMotion')) if app else False


def apply_theme(name, reduced=False, save=False):
    global _current
    _current = name if name in THEMES else DEFAULT_THEME
    app = QApplication.instance()
    app.setProperty('reduceMotion', bool(reduced))
    p = palette()
    colors = QPalette()
    for role, key in (('Window', 'paper'), ('Base', 'panel'), ('AlternateBase', 'paper'),
                      ('Text', 'text'), ('WindowText', 'text'), ('Button', 'panel'),
                      ('ButtonText', 'text'), ('Highlight', 'wash'), ('HighlightedText', 'text'),
                      ('PlaceholderText', 'muted'), ('Link', 'link')):
        colors.setColor(getattr(QPalette.ColorRole, role), QColor(p[key]))
    app.setPalette(colors)
    app.setStyleSheet(stylesheet())
    if save:
        settings = QSettings('WeChatExportPlus', 'Appearance')
        settings.setValue('theme', _current)
        settings.setValue('reduce_motion', bool(reduced))


def stylesheet():
    from gui.desktop_style import STYLE
    p = palette()
    roles = {'f5f6f0': 'paper', 'ffffff': 'panel', '1b2920': 'text', '5b6b5f': 'muted',
             '193b2c': 'rail', 'dbf496': 'accent', 'e3e9de': 'line', 'eff4e9': 'wash',
             'dce5d9': 'line', 'bed1b9': 'accent', 'c9ded1': 'flare', '244936': 'solid',
             '254e39': 'solid', '336447': 'link', '249548': 'link', '246848': 'link',
             '3f7157': 'link', 'a9c7b6': 'flare', '617263': 'muted', '4e6d51': 'muted',
             'eaf1e4': 'wash', 'dbe8d4': 'line', 'edf3e7': 'wash', 'e1ecd9': 'wash',
             'e6f2dd': 'wash', 'f7f9f4': 'paper', 'e4ebdf': 'line', 'e8ede5': 'line',
             'f0f6e8': 'wash', 'fbfcf9': 'paper', 'e9f1e3': 'wash', 'f1f3ef': 'paper',
             '506453': 'muted', 'c5d3c2': 'line', '9fba9d': 'link', 'e0edd8': 'wash',
             'e8ece5': 'wash', '849381': 'muted', '899285': 'muted', 'f0f2ed': 'paper',
             'e4e8e0': 'line', 'f9ebe6': 'wash', 'ecf0e8': 'wash', 'f4f8ed': 'panel',
             '516454': 'muted', '326543': 'link', '566c5b': 'muted', '748577': 'muted',
             '647064': 'muted', '345745': 'solid', 'dfead9': 'wash', '648f64': 'link'}
    roles.update({'3c624d': 'link', '4e6d51': 'muted', '9cb293': 'accent', 'a7c39a': 'accent',
                  'd4e3ce': 'line', 'cfdfc5': 'line', '56876a': 'link', '598769': 'link',
                  'a0bd94': 'accent', '9cb293': 'accent', 'c9e2bd': 'wash', 'edf3e7': 'wash'})
    replacements = {old: p[role] for old, role in roles.items()}
    dark = _current in ('night', 'moon')
    if dark:
        replacements.update({'9b3e36': '#ffa7ae', 'faece7': '#482a41', 'eddbd4': '#6d4053',
                             'fbefda': '#44354b', 'fdf4df': '#42344b', 'f0e4c6': '#695575',
                             '845123': '#f6c68e', '8e4d22': '#f6c68e',
                             '174c43': '#d6fff1', 'cceae0': '#275c55', '80baa9': '#5a9c8b'})
    base = re.sub(r'#([0-9a-fA-F]{6})', lambda m: replacements.get(m[1].lower(), m[0]), STYLE)
    primary_start = '#684acc' if _current == 'night' else p['link']
    primary_end = '#5035a2' if _current == 'night' else p['solid']
    tint = QColor(p['accent'])
    tint.setAlpha(60 if dark else 45)
    today_fill = f'rgba({tint.red()},{tint.green()},{tint.blue()},{tint.alpha()})'
    today_hover = f'rgba({tint.red()},{tint.green()},{tint.blue()},{tint.alpha() + 35})'
    light_rail = stationery_theme() and not dark
    rail_text = p['text'] if light_rail else '#f5f2ff'
    rail_hover = p['wash'] if light_rail else ('#3a3e5c' if dark else '#3d3957')
    rail_pressed = p['line'] if light_rail else '#484968'
    rail_selected = p['panel'] if light_rail else '#3d405e'
    common = base + f"""
        QMainWindow, QWidget#workspace {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,
           stop:0 {p['wash']}, stop:0.58 {p['paper']}, stop:1 {p['paper']}); }}
        QWidget#rail {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,
           stop:0 {p['rail']}, stop:1 #18182d); }}
        QLabel#brand {{ color: #fff7ff; font-size: 17px; }}
        QLabel#railCaption {{ color: #dad0f8; font-family: "Segoe UI"; font-size: 10px; }}
        QFrame#hero {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
           stop:0 {p['rail']}, stop:1 {p['solid']}); border-radius: 17px; }}
        QLabel#heroTitle {{ color: #ffffff; font-weight: 700; font-size: 30px; }}
        QLabel#heroSub {{ color: #f4efff; font-size: 13px; }}
        QLabel#heroStatus {{ color: #ffffff; font-size: 12px; font-weight: 650; }}
        QPushButton {{ border-radius: 10px; }}
        QPushButton#primary {{ color: #ffffff; border: 1px solid {primary_start};
           background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {primary_start},stop:1 {primary_end}); }}
        QPushButton#primary:hover {{ color: #ffffff; background: {primary_end}; }}
        QPushButton#primary:disabled {{ color: {p['muted']}; background: {p['wash']}; border: 1px solid {p['line']}; }}
        QPushButton#nav:checked {{ color: #18152b; }}
        QPushButton#nav:hover {{ color: #ffffff; }}
        QPushButton#heroButton {{ color: #ffffff; background: #312b59; border: 1px solid #8579b0; }}
        QPushButton#heroButton:hover {{ color: #ffffff; background: #4e427d; }}
        QFrame#panel {{ border: 1px solid {p['line']}; border-radius: 16px; }}
        QFrame#intro {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 {p['wash']},
                                  stop:1 {p['panel']}); border: 1px solid {p['line']}; }}
        QMenu {{ background: {p['panel']}; color: {p['text']};
                border: 1px solid {p['line']}; padding: 6px; }}
        QMenu::item {{ background: transparent; color: {p['text']}; padding: 7px 30px 7px 12px; }}
        QMenu::item:selected {{ background: {p['wash']}; color: {p['text']}; }}
        QMenu::item:disabled {{ color: {p['muted']}; }}
        QMenu::separator {{ height: 1px; background: {p['line']}; margin: 5px 10px; }}
        QTabWidget::pane {{ background: {p['panel']}; border: 1px solid {p['line']}; border-radius: 11px; }}
        QTabBar::tab {{ color: {p['muted']}; background: {p['paper']}; padding: 8px 16px;
                        margin: 0 4px 4px 0; border: 1px solid {p['line']}; border-radius: 9px; }}
        QTabBar::tab:selected {{ color: {p['text']}; background: {p['wash']}; border-color: {p['accent']}; }}
        QTabBar::tab:hover {{ color: {p['link']}; background: {p['wash']}; }}
        QFrame#slidingHighlight {{ background: {p['wash']}; border: 1px solid {p['accent']}; border-radius: 9px; }}
        QWidget#rail QFrame#slidingHighlight {{ background: {p['solid']}; border: 1px solid {p['accent']}; border-radius: 10px; }}
        QPushButton#nav[sliding="true"], QPushButton#nav[sliding="true"]:checked {{ background: transparent; color: #f1eafa; }}
        QPushButton#nav[sliding="true"]:hover {{ background: transparent; }}
        QPushButton#chip[sliding="true"], QPushButton#chip[sliding="true"]:checked {{ background: transparent; border-color: transparent; }}
        QPushButton#chip[sliding="true"]:hover {{ color: {p['link']}; border-color: {p['line']}; }}
        QFrame#dropdownPanel {{ background: {p['panel']}; border: 1px solid {p['accent']}; border-radius: 13px; }}
        QPushButton#dropdownOption {{ background: transparent; border: 0; text-align: left; padding: 0 13px; }}
        QPushButton#compactAction, QPushButton#compactAccent {{ min-height: 30px; min-width: 0; padding: 0 7px; font-size: 12px; }}
        QPushButton#compactAccent {{ color: {p['link']}; background: {p['wash']}; border: 1px solid {p['line']}; }}
        QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right; width: 27px; }}
        QComboBox::down-arrow {{ image: none; width: 0; height: 0; }}
        QFrame#monthCell:hover {{ background: {p['wash']}; border-color: {p['accent']}; }}
        QFrame#monthCell[today="true"] {{ background: {today_fill}; }}
        QFrame#monthCell[today="true"]:hover {{ background: {today_hover}; }}
        QFrame#monthCell[active="true"], QFrame#monthCell[active="true"]:hover {{ border-color: {p['link']}; }}
        QPushButton#dateButton, QPushButton#dateButton:hover, QPushButton#dateButton:focus,
        QPushButton#dateButton[today="true"] {{ background: transparent; border: 0; color: {p['text']}; }}
        QPushButton#dateButton[today="true"], QPushButton#dateButton[today="true"]:hover {{ color: {p['link']}; font-weight: 800; }}
        QPushButton#dateButton[other="true"] {{ color: {p['muted']}; }}
        QToolTip {{ color: #ffffff; background: {p['rail']}; border: 1px solid {p['line']}; }}
        QLineEdit, QDateEdit, QSpinBox, QComboBox, QTextEdit {{ selection-background-color: {p['wash']}; selection-color: {p['text']}; }}
        QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QTextEdit:focus {{ background: {p['panel']}; }}
        """

    common += f"""
        QFrame#laneCard {{ background: {p['wash']}; border: 1px solid {p['line']}; border-radius: 10px; }}
        QFrame#pageBar {{ background: {p['panel']}; border: 1px solid {p['line']}; border-radius: 12px; }}
        QLabel#monthName {{ font-size: 21px; font-weight: 750; }}
        QLabel#eventWhen {{ font-size: 14px; color: {p['link']}; font-weight: 650; }}
        QLabel#pageTitle {{ color: {p['text']}; font-size: 24px; font-weight: 750; }}
        QStackedWidget#journalSheet {{ background: {p['panel']}; border: 1px solid {p['line']};
                                      border-top: 0; border-bottom-left-radius: 15px; border-bottom-right-radius: 15px; }}
        QLabel#journalTitle {{ font-size: 30px; font-weight: 800; color: {p['text']}; }}
        QPushButton#journalProp, QPushButton#journalProp:hover, QPushButton#journalProp:pressed {{
            padding: 0; min-height: 0; min-width: 0; border: 1px solid transparent;
            border-radius: 9px; background: transparent;
        }}
        QPushButton#journalProp:focus {{ border: 1px solid {p['link']}; }}
        QFrame#plannerDock QPushButton#journalTab {{
            background: transparent; color: {p['text']}; font-size: 14px; font-weight: 650;
            min-height: 36px; min-width: 64px; padding: 4px 12px 1px; border: 1px solid transparent;
        }}
        QFrame#plannerDock QPushButton#journalTab:hover {{
            color: {p['link']}; border-color: {p['accent']}; }}
        QFrame#plannerDock QPushButton#journalTab:focus {{ border-color: {p['accent']}; }}
        QPushButton#monthArrow {{ min-width: 27px; min-height: 29px; padding: 0 5px;
                                  background: transparent; border-color: transparent; }}
        QPushButton#monthArrow:hover, QPushButton#monthArrow:focus {{
            background: {p['wash']}; border-color: {p['line']}; }}
        QFrame#deadlineTicket {{ background: {p['wash']}; border: 1px solid {p['line']}; border-radius: 11px; }}
        QFrame#deadlineTicket[level="soon"], QFrame#deadlineTicket[level="overdue"] {{
            border-color: {p['accent']}; }}
        QFrame#deadlineTicket QPushButton#deadlineLink {{ min-height: 24px; }}
        QFrame#dateSlip {{ background: {p['wash']}; border-radius: 8px; }}
        QFrame#foldedCard {{ background: {p['panel']}; border: 1px solid {p['line']}; border-radius: 10px; }}
        QPushButton#completeAction {{ text-align: left; background: {p['wash']}; border-color: {p['line']}; }}
        QPushButton#completeAction:hover, QPushButton#completeAction:focus {{ border-color: {p['accent']}; }}
        QPushButton#completeAction[done="true"] {{ color: {p['link']}; background: {p['panel']}; }}
        QLabel#weekday {{ min-height: 29px; color: {p['text']}; background: {p['wash']}; }}
        QLabel#weekday[leading="true"] {{ border-top-left-radius: 7px; }}
        QLabel#weekday[trailing="true"] {{ border-top-right-radius: 7px; }}
        QLabel#weekday[weekend="true"] {{ color: {p['link']}; }}
        QPushButton#secondaryDeadline {{ color: {p['link']}; background: {p['wash']}; border-color: {p['line']};
                                          min-height: 24px; padding: 0 7px; font-size: 11px; }}
        QPushButton#secondaryDeadline:hover, QPushButton#secondaryDeadline:focus {{ border-color: {p['accent']}; }}
        QPushButton#deadlineLink {{ text-align: left; min-height: 25px; padding: 0 4px;
                                    border: 1px solid transparent; color: {p['link']}; background: transparent; }}
        QPushButton#deadlineLink:hover, QPushButton#deadlineLink:focus {{ border-color: {p['accent']}; }}
        QLabel#reminderClear {{ color: {p['muted']}; padding: 4px 2px; }}
        QFrame#monthCell {{ border-radius: 0; border-width: 0 1px 1px 0; border-color: {p['line']}; }}
        QFrame#monthCell[leading="true"] {{ border-left-width: 1px; }}
        QFrame#monthCell[firstWeek="true"] {{ border-top-width: 1px; }}
        QFrame#monthCell:hover {{ background: {p['wash']}; border-color: {p['line']}; }}
        QFrame#monthCell[today="true"] {{ background: {today_hover}; }}
        QFrame#monthCell[active="true"], QFrame#monthCell[active="true"]:hover {{
            border: 2px solid {p['link']}; border-radius: 5px; }}
        QPushButton#dateButton[weekend="true"][other="false"] {{ color: {p['link']}; }}
        QPushButton#dateButton:focus {{ color: {p['link']}; text-decoration: underline; }}
        QPushButton#eventChip {{ border-radius: 7px; }}
        QPushButton#stickerPrimary, QPushButton#stickerOutline {{
            text-align: left; padding: 0 13px 0 42px; min-height: 41px;
            border-radius: 9px; font-weight: 700; }}
        QPushButton#stickerPrimary {{ padding-left: 49px; color: white; background: {p['solid']}; border: 1px solid {p['solid']}; }}
        QPushButton#stickerPrimary:hover, QPushButton#stickerPrimary:focus {{ border: 1px solid {p['accent']}; }}
        QPushButton#stickerPrimary:pressed {{ background: {p['rail']}; color: {p['text']}; }}
        QPushButton#stickerPrimary:disabled {{ color: {p['muted']}; background: {p['wash']}; border: 1px solid {p['line']}; }}
        QPushButton#stickerOutline {{ color: {p['link']}; background: {p['panel']}; border-color: {p['line']}; }}
        QPushButton#stickerOutline:hover, QPushButton#stickerOutline:focus {{ background: {p['wash']}; border-color: {p['accent']}; }}
        QFrame#plannerDock QPushButton#journalTab[sliding="true"]:checked {{ color: white; font-weight: 750; }}
        QFrame#plannerDock QPushButton#journalTab[sliding="true"]:checked:hover {{ color: white; }}
        """
    rail_states = f'''
        QWidget#rail QPushButton#nav, QWidget#rail QPushButton#nav:checked {{
            color: {rail_text}; background: transparent; font-size: 14px; }}
        QWidget#rail QPushButton#nav:hover, QWidget#rail QPushButton#nav:checked:hover {{
            color: {rail_text}; background: {rail_hover}; }}
        QWidget#rail QPushButton#nav:pressed, QWidget#rail QPushButton#nav:checked:pressed {{
            color: {rail_text}; background: {rail_pressed}; }}
        QWidget#rail QPushButton#nav:focus, QWidget#rail QPushButton#nav:checked:focus {{
            border-color: {p['accent']}; }}
        QWidget#rail QFrame#slidingHighlight {{ background: {rail_selected}; }}
        QLabel#small, QLabel#kicker, QLabel#weekday {{ font-size: 12px; }}
        QLabel#badge, QLabel#badgeOk, QLabel#completedBadge, QLabel#overdueBadge {{ font-size: 12px; }}
        QPushButton#eventChip {{ font-size: 12px; }}
        QLineEdit {{ placeholder-text-color: {p['muted']}; }}
        '''
    if not stationery_theme():
        return common + rail_states
    stationery = common + f"""
        QMainWindow, QWidget#workspace {{ background: {p['paper']}; }}
        QWidget#rail {{ background: {p['rail']}; }}
        QWidget#brandIcon, QLabel#heroTitle, QLabel#heroSub {{ background: transparent; }}
        QLabel#brand, QLabel#heroTitle {{ color: {p['text']}; }}
        QLabel#railCaption, QLabel#railMuted, QLabel#heroSub {{ color: {p['muted']}; }}
        QFrame#railRule {{ background: {p['line']}; }}
        QFrame#hero {{ background: {p['wash']}; border: 1px solid {p['line']}; }}
        QPushButton#heroButton {{ color: {p['link']}; background: {p['panel']}; border-color: {p['line']}; }}
        QPushButton#heroButton:hover {{ color: {p['link']}; background: {p['wash']}; border-color: {p['accent']}; }}
        QPushButton#primary {{ color: white; background: {p['solid']}; border-color: {p['solid']}; }}
        QPushButton#primary:hover {{ background: {p['solid']}; border-color: {p['accent']}; }}
        QPushButton#primary:disabled {{ color: {p['muted']}; background: {p['wash']}; border-color: {p['line']}; }}
        QPushButton#nav, QPushButton#nav[sliding="true"], QPushButton#nav[sliding="true"]:checked {{ color: {p['text']}; }}
        QPushButton#chip:checked, QPushButton#chip[sliding="true"]:checked {{ color: {p['link']}; }}
        QPushButton#nav:hover, QPushButton#nav[sliding="true"]:hover {{ color: {p['link']}; }}
        QWidget#rail QFrame#slidingHighlight {{ background: {p['panel']}; border-color: {p['accent']}; }}
        QFrame#intro {{ background: {p['panel']}; }}
        QToolTip {{ background: {p['panel']}; color: {p['text']}; }}
        """ + rail_states

    if _current == 'cream':
        return stationery + """
            QWidget#rail QFrame#slidingHighlight { background: #dbe0f5; border-color: #c2cbec; }
            QLabel#journalTitle { font-size: 38px; }
            QFrame#plannerDock QPushButton#journalTab { min-width: 78px; }
            QFrame#deadlineTicket[level="overdue"] { background: #f0e2ec; }
            QFrame#plannerDock QPushButton#stickerPrimary {
                min-height: 47px; padding-left: 64px; padding-right: 19px;
                background: #4b568e; border-color: #4b568e; font-size: 15px;
            }
            QFrame#plannerDock QPushButton#stickerPrimary:pressed { background: #364170; color: white; }
            QFrame#foldedCard { background: #f2f3fc; border-color: #d9def0; }
            QPushButton#eventChip[deadline="true"][overdue="false"][done="false"] { background: #dce4fb; }
        """
    if _current == 'peach':
        return stationery + """
            QWidget#rail QFrame#slidingHighlight { background: #f4cbd1; border-color: #f4cbd1; }
            QFrame#plannerDock QPushButton#stickerPrimary {
                min-height: 44px; padding-left: 56px; padding-right: 16px;
                background: #a64f65; border-color: #a64f65; font-size: 15px;
            }
            QFrame#plannerDock QPushButton#stickerPrimary:pressed { background: #833d52; color: white; }
            QFrame#deadlineTicket[level="upcoming"], QFrame#deadlineTicket[attached="true"] {
                background: #f9e7c7; border-color: #ead1ad;
            }
            QFrame#deadlineTicket[attached="true"] { border-top: 0; }
            QFrame#foldedCard { border-color: #dfb8a7; border-radius: 13px; }
            QPushButton#eventChip[deadline="true"][overdue="false"][done="false"] { background: #f1cbd0; }
        """
    if _current == 'sprout':
        return stationery + """
            QFrame#plannerDock QPushButton#journalTab[sliding="true"]:checked,
            QFrame#plannerDock QPushButton#journalTab[sliding="true"]:checked:hover { color: #33452d; }
            QPushButton#eventChip[deadline="true"][overdue="false"][done="false"] { background: #f6dac1; }
            QFrame#deadlineTicket { background: #fae4cf; border-color: #edcbb0; }
            QFrame#deadlineTicket[attached="true"] { border-top: 0; }
            QPushButton#eventCheck { min-width: 0; min-height: 0; padding: 0; border-radius: 6px;
                                     background: #fffbf1; border: 2px solid #889e73; font-size: 15px; }
            QPushButton#eventCheck:hover, QPushButton#eventCheck:focus { background: #dbe6c6; border-color: #4d6841; }
            QPushButton#eventCheck[done="true"] { background: #536f47; border-color: #536f47; color: white; }
            QFrame#dateSlip { background: transparent; }
            QFrame#foldedCard { background: #fcf4e6; border-color: #e8dac2; }
        """
    if _current == 'moon':
        return stationery + """
            QFrame#moonConsole { background: #292d48; border: 1px solid #454a6c; border-radius: 14px; }
            QLabel#consoleTitle { font-size: 31px; font-weight: 800; color: #f6efff; }
            QFrame#moonConsole QLabel#section { font-size: 16px; }
            QProgressBar#analysisMeter { min-height: 10px; max-height: 12px; border: 1px solid #55577d;
                                              background: #353b61; border-radius: 6px; }
            QProgressBar#analysisMeter::chunk { background: #afa1e6; border-radius: 5px; }
            QFrame#moonConsole QPushButton#quiet { background: #36395c; border-color: #555b86; color: #e8dfff; }
            QFrame#moonConsole QPushButton#quiet:hover { background: #484875; }
            QFrame#moonConsole QPushButton#quiet:disabled { background: transparent; color: #9a99b3; border-color: #484d6c; }
            QFrame#moonTrackTable { background: #292d48; border: 1px solid #454a6c; border-radius: 11px; }
            QLabel#lanePhase { font-size: 15px; font-weight: 750; }
            QLabel#trackGlyph { background: #41456e; border-radius: 14px; }
            QLabel#tableHeading { color: #c9c3e3; font-weight: 700; padding: 8px 0; }
            QFrame#laneCard { background: #343c62; border: 1px solid #6672a5; border-radius: 11px; }
            QFrame#laneCard[phase="review"] { background: #41395c; border-color: #8172a7; }
            QFrame#laneCard[phase="waiting"] { background: #413b51; border-color: #8c775f; }
        """
    return stationery


class MotionButton(QPushButton):
    """Paint motion inside a stable keyboard-accessible button hitbox."""
    def __init__(self, text=''):
        super().__init__(text)
        self._phase = 0.0
        self._point = QPointF()
        self._sweep = False
        self.setMouseTracking(True)
        self._animation = None

    def _animate(self, target, duration):
        if reduce_motion():
            self._phase = target
            self.update()
            return
        if self._animation is None:
            self._animation = QVariantAnimation(self)
            self._animation.valueChanged.connect(self._set_phase)
        self._animation.stop()
        self._animation.setDuration(duration)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.setStartValue(self._phase)
        self._animation.setEndValue(target)
        self._animation.start()

    def _set_phase(self, value):
        self._phase = value
        self.update()

    def enterEvent(self, event):
        self._point = event.position()
        self._sweep = not reduce_motion()
        self._animate(1.0, 270 if self.objectName() in ('primary', 'heroButton') else 155)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._sweep = False
        self._animate(0.0, 140)
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        self._point = event.position()
        if not reduce_motion() and self.underMouse():
            self.update()
        super().mouseMoveEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._phase or not self.isEnabled() or reduce_motion() or self.objectName() in ('dateButton', 'nav'):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if stationery_theme():
            shade = QColor(palette()['accent'])
            shade.setAlpha(int(24 * self._phase))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shade)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 8, 8)
            return
        aim = self._point
        amount = self._phase
        bounds = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        shape = QPainterPath()
        shape.addRoundedRect(bounds, 8.5, 8.5)
        p.save()
        p.setClipPath(shape)
        shade = QColor(palette()['solid'])
        shade.setAlpha(int(15 * amount))
        p.fillPath(shape, shade)
        color = QColor(palette()['flare'])
        color.setAlpha(int(48 * amount))
        glow = QRadialGradient(aim, max(24., self.width() * .7))
        glow.setColorAt(0, color)
        glow.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillPath(shape, glow)
        if self._sweep and 0 < self._phase < .99 and self.objectName() in ('primary', 'heroButton', 'nav'):
            x = self.width() * self._phase
            beam = QLinearGradient(x - 32, 0, x + 28, self.height())
            beam.setColorAt(0, QColor(255, 255, 255, 0))
            beam.setColorAt(.5, QColor(255, 255, 255, 90))
            beam.setColorAt(1, QColor(255, 255, 255, 0))
            p.fillPath(shape, beam)
        p.restore()
        stroke = QColor(palette()['flare'])
        stroke.setAlpha(int(155 * amount))
        p.setPen(QPen(stroke, 1))
        if self.objectName() != 'dateButton' and not self.property('sliding'):
            p.drawPath(shape)


class Hero(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName('hero')
        self.setMouseTracking(True)
        self.offset = QPointF()

    def mouseMoveEvent(self, event):
        if not reduce_motion():
            self.offset = QPointF((event.position().x() - self.width() / 2) * .018,
                                  (event.position().y() - self.height() / 2) * .09)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.offset = QPointF()
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if stationery_theme():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 17, 17)
        p.setClipPath(clip)
        p.translate(self.width() * .69 + self.offset.x(), -20 + self.offset.y())
        p.rotate(-13)
        for n in range(8):
            tint = QColor(palette()['flare'])
            tint.setAlpha(105 - n * 9)
            p.setPen(QPen(tint, 1.2))
            p.drawEllipse(QRectF(-92 + n * 12, -55 + n * 10, 390 - n * 24, 205 - n * 10))
        flare = QColor(palette()['accent'])
        flare.setAlpha(95)
        haze = QRadialGradient(QPointF(183, 68), 122)
        haze.setColorAt(0, flare)
        haze.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(QRectF(61, -54, 244, 244), haze)
