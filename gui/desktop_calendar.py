import calendar
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from unicodedata import normalize

from PySide6.QtCore import QDate, QEvent, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QDateEdit, QDialog, QFormLayout, QFrame, QGridLayout, QLineEdit,
    QScrollArea, QSplitter, QStackedWidget, QTextEdit, QWidget,
)

from gui.desktop_appearance import illustrated_theme, palette, theme_key
from gui.desktop_ai_guidance import GuideOverlay
from gui.desktop_stationery import EventPaper, JOURNAL_ART_THEMES, JournalFigure, JournalHeader, JournalTabs, StickerButton
from gui.desktop_style import icon
from gui.desktop_motion import Dropdown
from gui.desktop_widgets import ElidedButton, box, button, card, datetime_text, empty_layout, label, scroll
from workspace_calendar import ELIGIBILITY_QUESTIONS, validate_schedule_fields
from workspace_dates import schedule_moment


KIND = {"deadline": "截止任务", "event": "日程"}
STATUS = {"active": "进行中", "completed": "已完成", "deleted": "已删除", "cancelled": "已取消"}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_DATE_QUESTION = re.compile(r'哪(?:一|个)?[天日]|几号|日期|哪个?(?:时间|时段)|[日号].{0,12}(?:还是|或).{0,12}[日号]')
_OTHER_QUESTION_INFO = re.compile(r'姓名|学号|序号|名单|班级|报名|资格|地点|教室|身份|学院|专业|座位|联系人|哪位|谁')


def form_date(value, fallback=None):
    value = str(value or "")[:10]
    parsed = QDate.fromString(value, "yyyy-MM-dd")
    return parsed if parsed.isValid() else fallback or QDate.currentDate()


def deadline_endpoint(event):
    day = event.get("end_date") or event.get("date")
    clock = event.get("end_time") or ("" if event.get("end_date") else event.get("time"))
    return day, clock


def event_time_text(event):
    start = " ".join(filter(None, (event.get("date"), event.get("time"))))
    end = " ".join(filter(None, (event.get("end_date"), event.get("end_time"))))
    return " 至 ".join(filter(None, (start, end)))


def deadline_marker(event, day):
    if event.get("kind") != "deadline":
        return ""
    start, end = event.get("date"), event.get("end_date")
    return "开始" if end and end != start and start == day.isoformat() else "截止"


def schedule_fields_valid(fields):
    try:
        validate_schedule_fields(fields)
    except ValueError:
        return False
    return True


def pending_default_ready(row, fields):
    if row.get("default_ready") is False or row.get("eligibility") is False:
        return False
    if any(not item.get("answer") for item in row.get("profile_questions") or ()):
        return False
    if row.get("profile_key") in ELIGIBILITY_QUESTIONS and row.get("eligibility") is not True:
        return False
    if row.get("question") and row.get("default_ready") is not True and row.get("eligibility") is not True:
        return False
    if row.get("operation") == "cancel":
        return bool(row.get("event_id") and row.get("default_ready") is True)
    return schedule_fields_valid({"title": row.get("title") or "", **fields})


def due_group(event):
    if event.get("kind") != "deadline" or event.get("status", "active") != "active":
        return ""
    try:
        moment = schedule_moment(*deadline_endpoint(event))
    except (ValueError, TypeError, OverflowError):
        return ""
    delta = moment - datetime.now()
    if delta.total_seconds() < 0:
        return "overdue"
    if delta <= timedelta(hours=24):
        return "soon"
    if delta <= timedelta(days=3):
        return "upcoming"
    return ""


class ClockInput(QLineEdit):
    def __init__(self, value, accessible_name):
        super().__init__()
        self.setAccessibleName(accessible_name)
        self.setInputMask("99:99;_")
        self.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        self.setToolTip("直接输入 4 位数字，例如 0930。没有具体时间可留空。")
        self.setText(str(value or "")[:5])
        self.setCursorPosition(0)

    def value(self):
        time_text = self.text()
        return normalize("NFKC", time_text) if time_text != ":" else ""


class EventDialog(QDialog):
    def __init__(self, parent, fields, day, *, guide=None):
        super().__init__(parent)
        self.setWindowTitle("编辑日程" if fields else "新建事项")
        gutter = 225 if guide is not None else 0
        self.resize(455 + gutter, 420)
        self.fields = fields or {}
        layout = box(self, margins=(23, 20, 23 + gutter, 20), spacing=13)
        layout.addWidget(label(self.windowTitle(), "large"))
        form = QFormLayout()
        form.setSpacing(12)
        self.name = QLineEdit(str(self.fields.get("title") or ""))
        self.name.setPlaceholderText("例如：提交课程项目")
        self.kind = Dropdown()
        self.kind.addItem("普通日程", "event")
        self.kind.addItem("截止任务", "deadline")
        self.kind.setCurrentIndex(max(0, self.kind.findData(self.fields.get("kind"))))
        self.day = QDateEdit(form_date(self.fields.get("date"), QDate(day.year, day.month, day.day)))
        self.day.setDisplayFormat("yyyy-MM-dd")
        self.day.setCalendarPopup(True)
        self.hour = ClockInput(self.fields.get("time"), "开始时间")
        self.end = QLineEdit(str(self.fields.get("end_date") or ""))
        self.end.setPlaceholderText("可留空，YYYY-MM-DD")
        self.end_hour = ClockInput(self.fields.get("end_time"), "结束时间")
        self.location = QLineEdit(str(self.fields.get("location") or ""))
        self.notes = QTextEdit()
        self.notes.setPlainText(str(self.fields.get("details") or ""))
        self.notes.setFixedHeight(88)
        for caption, control in (
            ("标题", self.name), ("类型", self.kind), ("日期", self.day),
            ("时间（选填）", self.hour), ("结束日期", self.end), ("结束时间（选填）", self.end_hour),
            ("地点 / 提交方式", self.location), ("备注", self.notes),
        ):
            form.addRow(caption, control)
        layout.addLayout(form)
        self.problem = label("", "error", True)
        layout.addWidget(self.problem)
        row = box(horizontal=True)
        row.addStretch()
        row.addWidget(button("取消", self.reject, "quiet"))
        self.save_button = button("保存", self._save, "primary")
        row.addWidget(self.save_button)
        layout.addLayout(row)
        if guide is not None:
            self.event_guide = EventFormGuide(self, guide, gutter)
            layout.insertWidget(1, self.event_guide)
            QTimer.singleShot(0, self, self.event_guide.show_step)

    def _save(self):
        try:
            validate_schedule_fields(self.values())
        except ValueError as exc:
            self.problem.setText(str(exc))
            return
        self.accept()

    def values(self):
        return {
            "title": self.name.text().strip(), "kind": self.kind.currentData(),
            "date": self.day.date().toString("yyyy-MM-dd"), "time": self.hour.value(),
            "end_date": self.end.text().strip(), "end_time": self.end_hour.value(),
            "location": self.location.text().strip(), "details": self.notes.toPlainText().strip(),
        }


class EventFormGuide(QFrame):
    def __init__(self, dialog, report, gutter):
        super().__init__(dialog)
        self.dialog = dialog
        self.report = report
        self.index = 0
        self._shown_step = 0
        self.steps = (
            (dialog.name, '填好标题后按回车或离开标题框。作业、报名到期等可以选择「截止任务」。'),
            (dialog.day, '选择一个日期会自动继续。沿用当前日期时，可以按回车。'),
            (dialog.hour, '输入四位数字，例如 0930。没有具体时间时，留空按 Tab 或回车即可。'),
            (dialog.save_button, '可以补充地点和备注。核对无误后，点「保存」写入月历。'),
        )
        self.overlay = GuideOverlay(dialog, keep_during_input=True, right_gutter=gutter)
        layout = box(self, margins=(0, 0, 0, 3), spacing=4)
        self.instruction = label('', 'heroSub', True)
        self.instruction.setAccessibleName('新建事项当前引导步骤')
        layout.addWidget(self.instruction)
        controls = box(horizontal=True, spacing=4)
        self.back = button('上一步', lambda: self.move(-1), 'quiet')
        self.next = button('下一步', lambda: self.move(1), 'chip')
        controls.addWidget(self.back)
        controls.addWidget(self.next)
        controls.addStretch()
        controls.addWidget(button('收起指引', self.dismiss, 'quiet'))
        layout.addLayout(controls)

        dialog.name.editingFinished.connect(self._title_committed)
        dialog.day.setKeyboardTracking(False)
        calendar = dialog.day.calendarWidget()
        dialog.day.dateChanged.connect(lambda _: self._date_committed() if not calendar.isVisible() else None)
        calendar.clicked.connect(self._date_committed)
        calendar.activated.connect(self._date_committed)
        dialog.hour.textEdited.connect(self._time_edited)
        self._date_editor = dialog.day.lineEdit()
        for widget in (dialog.name, dialog.day, self._date_editor, dialog.hour):
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if self.isVisible() and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if watched is self.dialog.name:
                    if self.dialog.name.text().strip():
                        self._title_committed()
                    elif self.index == 0:
                        self._invalid_step('请先填一个标题。')
                elif watched in (self.dialog.day, self._date_editor):
                    if self._valid_date_input():
                        self.dialog.day.interpretText()
                        self._date_committed()
                    elif self.index == 1:
                        self._invalid_step('日期无效。请从日历选一天，或输入有效日期。')
                elif watched is self.dialog.hour:
                    if self.dialog.hour.value():
                        self._time_edited()
                        if self.index == 2 and not self._valid_time():
                            self._invalid_step('时间不完整或无效。请输入四位数字，例如 0930，或清空后跳过。')
                    else:
                        self._complete_step(2)
                # Enter in a form field must not activate the default Save button.
                return True
            if watched is self.dialog.hour and key == Qt.Key.Key_Tab and not self.dialog.hour.value():
                self._complete_step(2)
        return super().eventFilter(watched, event)

    def _title_committed(self):
        if self.dialog.name.text().strip():
            self._complete_step(0)

    def _date_committed(self, *_):
        if self.dialog.day.date().isValid():
            self._complete_step(1)

    def _valid_date_input(self):
        # QDateEdit may keep the previous valid value while the editor holds an incomplete date.
        day = QDate.fromString(self._date_editor.text(), 'yyyy-MM-dd')
        return day.isValid() and self.dialog.day.minimumDate() <= day <= self.dialog.day.maximumDate()

    def _time_edited(self, *_):
        if self._valid_time():
            self._complete_step(2)

    def _valid_time(self):
        return bool(re.fullmatch(r'(?:(?:[01]\d|2[0-3]):[0-5]\d|24:00)', self.dialog.hour.value()))

    def _complete_step(self, index):
        if self.index != index or not self.isVisible():
            return
        shown_step = self._shown_step

        def advance():
            if not self.isVisible() or shown_step != self._shown_step:
                return
            field = self.steps[index][0]
            focus = self.dialog.focusWidget()
            focus_next = index < 2 and (focus is field or focus is None or field.isAncestorOf(focus))
            self.index += 1
            self.show_step(focus=focus_next)

        QTimer.singleShot(0, self, advance)

    def move(self, change):
        if change > 0:
            if self.index == 0 and not self.dialog.name.text().strip():
                self._invalid_step('请先填一个标题。')
                return
            if self.index == 1 and not self._valid_date_input():
                self._invalid_step('日期无效。请从日历选一天，或输入有效日期。')
                return
            if self.index == 2 and self.dialog.hour.value() and not self._valid_time():
                self._invalid_step('时间不完整或无效。请输入四位数字，例如 0930，或清空后跳过。')
                return
        self.index = max(0, min(self.index + change, len(self.steps) - 1))
        self.show_step()

    def _invalid_step(self, message):
        self._shown_step += 1
        target = self.steps[self.index][0]
        caption = f'第 {self.index + 2} / 5 步 · {message}'
        self.instruction.setText(caption)
        self.overlay.point_to(target, caption)
        target.setFocus()
        self.report('form', caption)

    def show_step(self, *, focus=True):
        self._shown_step += 1
        target, instruction = self.steps[self.index]
        prefix = f'第 {self.index + 2} / 5 步'
        self.instruction.setText(f'{prefix} · {instruction}')
        self.back.setEnabled(self.index > 0)
        self.next.setVisible(self.index + 1 < len(self.steps))
        self.overlay.point_to(target, f'{prefix} · {instruction}')
        if focus:
            target.setFocus()
        self.report('form', self.instruction.text())

    def dismiss(self):
        self.overlay.clear()
        self.hide()
        self.report('form', '已收起表单指引，可继续填写。保存前不会写入月历。')


@dataclass(slots=True)
class PendingGuide:
    report: Callable[[str, str], None]
    hint: str
    item_id: str = ''
    stage: str = 'waiting'
    message: str = ''


class CalendarPage(QWidget):
    day_picked = Signal()
    event_saved = Signal()

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.create_event_guide = None
        self.service = app.service
        self.day = date.today()
        self.month = self.day.replace(day=1)
        self.events = []
        self.pending_rows = []
        self.pending_cards = {}
        self.pending_controls = {}
        self.pending_guide = None
        self.pending_busy = set()
        self.pending_inflight = set()
        self.selected_id = None
        self.day_cells = {}
        self.event_writes = set()
        self._write_revision = 0
        self._calendar_error = None
        self.setObjectName("plain")
        root = box(self, spacing=0)
        self.dock = JournalHeader()
        cover = self.cover = QGridLayout(self.dock)
        cover.setContentsMargins(16, 8, 13, 8)
        cover.setHorizontalSpacing(10)
        cover.setVerticalSpacing(5)
        title = self.cover_title = QWidget()
        title_row = box(title, horizontal=True, spacing=9)
        self.title_mark = label()
        title_row.addWidget(self.title_mark)
        title_row.addWidget(label("日程", "journalTitle"))
        self.connection_badge = button("连接微信", self.app.show_connection, "quiet", "link")
        self.tabs = []
        self.tab_track = JournalTabs()
        self.body = QStackedWidget()
        self.body.setObjectName("journalSheet")
        for index, title in enumerate(("月历", "待定", "变更记录")):
            item = button(title, lambda _, n=index: self._show(n), "journalTab")
            item.setCheckable(True)
            self.tabs.append(item)
            self.tab_track.add(item)
        self.dock.commands = self.tab_track
        self.mascot_host = QWidget()
        self.art_space = box(self.mascot_host)
        self.art_space.addStretch()
        self.mascot = JournalFigure("calendar-overlap", height=190, max_width=246)
        self.art_space.addWidget(self.mascot, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.dock.set_figure(self.mascot)
        self.new_event = StickerButton("新建事项", lambda: self.edit(), "new")
        self.new_event.setMinimumWidth(139)
        self.reminder_strip = QWidget()
        self.reminders = box(self.reminder_strip, horizontal=True, spacing=6)
        self.secondary_strip = QWidget()
        self.secondary_reminders = box(self.secondary_strip, horizontal=True, spacing=4)
        self.progress = label("等待首次分析", "small", True)
        root.addWidget(self.dock)
        root.addWidget(self.body, 1)
        self._create_month()
        self.refresh_illustration()
        for _ in range(2):
            content = QWidget()
            content_layout = box(content, margins=(12, 9, 12, 10), spacing=9)
            self.body.addWidget(scroll(content))
            if _ == 0:
                self.pending_list = content_layout
            else:
                self.history_list = content_layout
        self._show(0, False)
        self._paint_month()

    def _size_illustration(self):
        mode = theme_key()
        height = (min(200, max(177, round(self.width() * .20)),
                      max(177, round(self.height() * .31)))
                  if mode in JOURNAL_ART_THEMES else 136)
        if height != self.mascot.height():
            self.mascot.setFixedHeight(height)
            self.mascot.refresh("calendar-overlap")
            self.dock.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "mascot"):
            self._size_illustration()

    def refresh_illustration(self):
        mode = theme_key()
        art = illustrated_theme()
        featured = mode in JOURNAL_ART_THEMES
        self.mascot_host.setVisible(art)
        self._size_illustration()
        self.mascot.refresh("calendar-overlap")
        peach = mode == "peach"
        self.title_mark.setFixedSize(8 if peach else 34, 34)
        self.title_mark.setStyleSheet("background: #ca7c99; border-radius: 4px;" if peach else "")
        self.title_mark.setPixmap(QPixmap() if peach else icon("calendar", palette()["link"]).pixmap(34, 34))
        on_month = self.body.currentIndex() in (-1, 0)
        composition = (mode, on_month if featured else None)
        if getattr(self, "_cover_theme", None) == composition:
            self.dock.update()
            return
        self._cover_theme = composition
        cover = self.cover
        for control in (self.cover_title, self.connection_badge, self.tab_track, self.mascot_host,
                        self.new_event, self.reminder_strip, self.progress, self.month_tools):
            cover.removeWidget(control)
        self.month_left.removeWidget(self.month_tools)
        cover.setVerticalSpacing(3 if featured else 5)
        cover.setColumnStretch(0, 5 if featured else 1)
        cover.setColumnStretch(1, 0)
        cover.setColumnStretch(2, 2 if featured else 0)
        cover.setRowMinimumHeight(0, 81 if art else 48)
        right = Qt.AlignmentFlag.AlignRight
        center = Qt.AlignmentFlag.AlignCenter
        vcenter = Qt.AlignmentFlag.AlignVCenter
        left = Qt.AlignmentFlag.AlignLeft
        top = Qt.AlignmentFlag.AlignTop

        cover.addWidget(self.cover_title, 0, 0, left | vcenter)
        cover.addWidget(self.tab_track, 1, 0, left | Qt.AlignmentFlag.AlignBottom)
        cover.addWidget(self.connection_badge, 0, 2, right | top)
        if featured:
            # The character occupies the middle-right panel; work controls sit on the paper below.
            self.art_space.setContentsMargins(0, 0, 0, 0)
            cover.addWidget(self.mascot_host, 0, 1, 2, 1, center)
            cover.addWidget(self.progress, 1, 2, right | vcenter)
            cover.addWidget(self.new_event, 2, 1 if mode in ("cream", "miku") else 2, right | vcenter)
            if on_month:
                cover.addWidget(self.month_tools, 2, 0)
                cover.addWidget(self.reminder_strip, 2, 2 if mode in ("cream", "miku") else 1)
        else:
            self.art_space.setContentsMargins(0, 0, 8, 9)
            cover.addWidget(self.mascot_host, 0, 1, 2, 1, right | top)
            cover.addWidget(self.new_event, 1, 2, right)
            cover.addWidget(self.reminder_strip, 2, 0, 1, 2)
            cover.addWidget(self.progress, 2, 2, right)
            self.month_left.insertWidget(0, self.month_tools)
        self.month_tools.setVisible(not featured or on_month)
        self.dock.update()
        self.tab_track._position()
        if hasattr(self, "month_rows"):
            self._paint_reminders(self._active())
            self._paint_detail()

    def _create_month(self):
        pane = QWidget()
        layout = box(pane, margins=(12, 6, 12, 11), spacing=8)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        left, self.month_left = card(margins=(12, 9, 12, 10), spacing=5)
        left_layout = self.month_left
        self.month_tools = QWidget()
        self.month_tools.setObjectName("monthTools")
        header = box(self.month_tools, horizontal=True, margins=(0, 0, 0, 2), spacing=5)
        self.month_name = label("", "monthName")
        previous = button("", lambda: self._move(-1), "monthArrow", "left")
        previous.setAccessibleName("上个月")
        previous.setToolTip("上个月")
        header.addWidget(previous)
        header.addWidget(self.month_name)
        following = button("", lambda: self._move(1), "monthArrow", "right")
        following.setAccessibleName("下个月")
        following.setToolTip("下个月")
        header.addWidget(following)
        header.addWidget(self.secondary_strip)
        header.addStretch()
        header.addWidget(button("今天", self._today, "chip"))
        left_layout.addWidget(self.month_tools)
        sheet = QWidget()
        self.month_grid = QGridLayout(sheet)
        week = self.month_grid
        week.setContentsMargins(0, 0, 0, 0)
        week.setSpacing(0)
        for n, name in enumerate(WEEKDAYS):
            weekday = label(name, "weekday")
            weekday.setProperty("leading", n == 0)
            weekday.setProperty("trailing", n == 6)
            weekday.setProperty("weekend", n >= 5)
            weekday.setAlignment(Qt.AlignmentFlag.AlignCenter)
            week.addWidget(weekday, 0, n)
            week.setColumnStretch(n, 1)
        left_layout.addWidget(sheet, 1)
        detail, detail_outer = card(margins=(13, 12, 10, 10))
        detail_content = QWidget()
        self.detail = box(detail_content, margins=(1, 1, 4, 1), spacing=10)
        self.detail_problem = label("", "error", True)
        self.detail_problem.hide()
        detail_outer.addWidget(self.detail_problem)
        detail_outer.addWidget(scroll(detail_content))
        detail.setMinimumWidth(235)
        split.addWidget(left)
        split.addWidget(detail)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        split.setSizes([690, 260])
        layout.addWidget(split, 1)
        self.body.addWidget(pane)

    def _show(self, index, load=True):
        self.body.setCurrentIndex(index)
        self.refresh_illustration()
        self.reminder_strip.setVisible(index == 0)
        self.dock.refresh_attachment()
        for n, tab in enumerate(self.tabs):
            tab.setChecked(n == index)
        self.tab_track.select(index)
        if load:
            self.reload()

    def reload(self):
        index = self.body.currentIndex()
        month = self.month
        account = self.app.account_id()
        revision = self._write_revision

        def read():
            tracks = self.service.tracks()
            latest = max((item.get("analyzed_at") or item.get("last_analyzed") or 0 for item in tracks), default=0)
            next_run = min((item.get("next_run") for item in tracks if item.get("next_run") and not item.get("paused")), default=0)
            newest = max((item.get("last_sync") or 0 for item in tracks), default=0)
            covered = max((item.get("analyzed_through") or item.get("last_message") or 0 for item in tracks), default=0)
            pending = self.service.pending()
            if index == 1:
                records = pending
            elif index == 2:
                records = self.service.history()
            else:
                end = month + timedelta(days=45)
                near_end = date.today() + timedelta(days=4)
                records = self.service.schedule("", max(end, near_end).isoformat())
                return index, month, records, pending, latest, next_run, newest, covered
            return index, month, records, pending, latest, next_run, newest, covered

        def loaded(value):
            if account == self.app.account_id() and revision == self._write_revision:
                self._loaded(value)

        self.app.run("", read, loaded, "calendar")

    def _loaded(self, value):
        index, month, rows, pending, latest, next_run, newest, covered = value
        self.pending_rows = pending
        self._update_pending_count()
        parts = []
        if covered:
            parts.append(f"消息至 {datetime_text(covered)}")
        if latest:
            parts.append(f"已分析 {datetime_text(latest)}")
        elif newest:
            parts.append(f"已同步 {datetime_text(newest)}")
        if next_run:
            parts.append(f"下次 {datetime_text(next_run)}")
        self.progress.setText("    ·    ".join(parts) if parts else "等待首次分析")
        if index != self.body.currentIndex() or month != self.month:
            return
        if index == 0:
            self.events = rows
            self._paint_month()
        elif index == 1:
            self._paint_pending(rows)
        else:
            self._paint_history(rows)

    def _move(self, delta):
        ordinal = self.month.year * 12 + self.month.month - 1 + delta
        self.month = date(ordinal // 12, ordinal % 12 + 1, 1)
        self.day = self.month
        self.selected_id = None
        self._paint_month()
        self.reload()

    def _today(self):
        self.day = date.today()
        self.month = self.day.replace(day=1)
        self.selected_id = None
        self._paint_month()
        self.reload()

    def select_day(self, day, event=None):
        previous = self.day
        self.day = day
        self.selected_id = event.get("id") if event else None
        changed = day.year != self.month.year or day.month != self.month.month
        if changed:
            self.month = day.replace(day=1)
            self._paint_month()
            self.reload()
        else:
            for visible in {previous, day}:
                frame = self.day_cells.get(visible)
                if frame:
                    frame.setProperty("active", visible == day)
                    frame.style().unpolish(frame)
                    frame.style().polish(frame)
            self._paint_detail()

    def _pick_day(self, day, event=None):
        self.select_day(day, event)
        self.day_picked.emit()

    def reset(self):
        self.stop_pending_guide()
        self.events = []
        self.pending_rows = []
        self.selected_id = None
        self._calendar_error = None
        self._write_revision += 1
        self.tabs[1].setText("待定")
        self.progress.setText("等待首次分析")
        self._paint_month()
        self._paint_pending([])
        self._paint_history([])

    def _active(self):
        return [row for row in self.events if row.get("status", "active") in {"active", "completed"}]

    def _dated(self, row):
        try:
            return date.fromisoformat(row.get("date", ""))
        except (TypeError, ValueError):
            return self.day

    def _paint_reminders(self, events):
        mode = theme_key()
        if mode in ("cream", "miku"):
            self.dock.bind_attachment(self.new_event, self.new_event.click, "点日历新建事项")
        else:
            self.dock.bind_attachment()
        empty_layout(self.reminders)
        empty_layout(self.secondary_reminders)
        categories = [
            ("soon", "24 小时内"),
            ("upcoming", "3 天内截止"),
            ("overdue", "逾期"),
        ]
        populated = []
        for category, title in categories:
            items = sorted((event for event in events if due_group(event) == category),
                           key=lambda item: tuple(value or "" for value in deadline_endpoint(item)))
            if items:
                populated.append((category, title, items))
        featured = mode in JOURNAL_ART_THEMES
        self.secondary_strip.setVisible(featured and len(populated) > 1)
        if featured:
            for _, title, items in populated[1:]:
                alert = button(f"{title} · {len(items)}", lambda _, rows=items: self._show_reminders(rows),
                               "secondaryDeadline")
                alert.setToolTip("\n".join(item["title"] for item in items))
                self.secondary_reminders.addWidget(alert)
            populated = populated[:1] or [("clear", "未来 3 天无截止事项", [])]
        for category, title, items in populated:
            attached = mode in ("sprout", "peach", "rain")
            frame, inner = card("deadlineTicket", horizontal=True, margins=(10, 1, 8, 1), spacing=5)
            frame.setProperty("level", category)
            frame.setProperty("attached", attached)
            if attached:
                if items:
                    rows = items[:1] if mode == "peach" else items
                    caption = "点花签打开最近事项" if mode == "peach" else "点小钟查看截止提醒"
                    self.dock.bind_attachment(frame, lambda rows=rows: self._show_reminders(rows), caption)
                else:
                    self.dock.bind_attachment(frame)
            else:
                clock = label()
                clock.setPixmap(icon("clock", palette()["link"]).pixmap(16, 16))
                inner.addWidget(clock)
            if items:
                content = box(spacing=0) if featured else inner
                if featured:
                    inner.addLayout(content, 1)
                content.addWidget(label(f"{title} · {len(items)}", "small"))
                reminder = ElidedButton(items[0]["title"], lambda _, i=items: self._show_reminders(i), "deadlineLink")
                reminder.setToolTip("\n".join(item["title"] for item in items))
                content.addWidget(reminder)
            else:
                inner.addWidget(label(title, "reminderClear"), 1)
            self.reminders.addWidget(frame, 1)
        if not populated:
            self.reminders.addWidget(label("未来 3 天无截止事项", "reminderClear"))
        self.dock.update()

    def _paint_month(self):
        self.month_name.setText(f"{self.month.year} 年 {self.month.month} 月")
        active = self._active()
        self._paint_reminders(active)
        for frame in self.day_cells.values():
            self.month_grid.removeWidget(frame)
            frame.hide()
            frame.deleteLater()
        self.day_cells.clear()
        days = list(calendar.Calendar().itermonthdates(self.month.year, self.month.month))
        rows = len(days) // 7
        for n in range(6):
            self.month_grid.setRowStretch(n + 1, int(n < rows))
        by_day = defaultdict(list)
        for event in active:
            start = self._dated(event)
            try:
                end = date.fromisoformat(event.get("end_date") or str(start))
            except ValueError:
                end = start
            if event.get("kind") == "deadline":
                for endpoint in (start,) if start == end else (start, end):
                    if days[0] <= endpoint <= days[-1]:
                        by_day[endpoint].append(event)
            else:
                current = max(days[0], start)
                until = min(days[-1], end)
                while current <= until:
                    by_day[current].append(event)
                    current += timedelta(days=1)
        self.month_rows = by_day
        for n, day in enumerate(days):
            items = sorted(by_day.get(day, []), key=lambda item: (item.get("status") == "completed",
                           (deadline_endpoint(item)[1] if deadline_marker(item, day) == "截止"
                            else item.get("time")) or "24:00"))
            frame, inside = card("monthCell", margins=(3, 3, 3, 2), spacing=2)
            frame.setMinimumWidth(61)
            frame.setProperty("leading", n % 7 == 0)
            frame.setProperty("firstWeek", n < 7)
            frame.setProperty("active", day == self.day)
            frame.setProperty("other", day.month != self.month.month)
            frame.setProperty("today", day == date.today())
            frame.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
            frame.mouseReleaseEvent = lambda event, picked=day: self._pick_day(picked) if event.button() == Qt.MouseButton.LeftButton else None
            self.day_cells[day] = frame
            date_button = button(str(day.day), lambda _, picked=day: self._pick_day(picked), "dateButton")
            date_button.setProperty("today", day == date.today())
            date_button.setProperty("weekend", day.weekday() >= 5)
            date_button.setProperty("other", day.month != self.month.month)
            date_button.setToolTip(day.isoformat())
            date_button.setAccessibleName(day.isoformat() + (" 今天" if day == date.today() else ""))
            inside.addWidget(date_button)
            for item in items[:2]:
                title = self._calendar_title(item, day)
                display = str(item.get("title") or "")
                if item.get("status") == "completed":
                    display = f"✓ {display}"
                elif item.get("kind") == "deadline":
                    display = f"• {display}"
                chip = ElidedButton(display, lambda _, d=day, e=item: self._pick_day(d, e), "eventChip")
                chip.setAccessibleName(title)
                chip.setToolTip(" · ".join(filter(None, (title, event_time_text(item)))))
                chip.setProperty("deadline", item.get("kind") == "deadline")
                chip.setProperty("done", item.get("status") == "completed")
                chip.setProperty("overdue", deadline_marker(item, day) == "截止" and due_group(item) == "overdue")
                inside.addWidget(chip)
            if len(items) > 2:
                chip = button(f"还有 {len(items)-2} 项", lambda _, d=day: self._pick_day(d), "eventChip")
                chip.setProperty("more", True)
                inside.addWidget(chip)
            inside.addStretch()
            self.month_grid.addWidget(frame, 1 + n // 7, n % 7)
        self._paint_detail()

    @staticmethod
    def _calendar_title(event, day):
        marker = deadline_marker(event, day)
        done = "✓ " if event.get("status") == "completed" else ""
        if marker == "截止" and due_group(event) == "overdue":
            marker = "逾期"
        return done + (f"{marker} · " if marker else "") + str(event.get("title") or "")

    def _show_reminders(self, rows):
        if len(rows) == 1:
            day, _ = deadline_endpoint(rows[0])
            self.select_day(date.fromisoformat(day), rows[0])
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("截止任务")
        dialog.resize(410, 370)
        outer = box(dialog, margins=(18, 15, 18, 15))
        outer.addWidget(label("截止任务", "large"))
        content = QWidget()
        inside = box(content)
        for item in rows:
            def on_click(_, event=item):
                dialog.accept()
                day, _ = deadline_endpoint(event)
                self.select_day(date.fromisoformat(day), event)
            day, clock = deadline_endpoint(item)
            when = " ".join(filter(None, (day, clock)))
            inside.addWidget(button(f"{when}   {item['title']}", on_click))
        inside.addStretch()
        outer.addWidget(scroll(content), 1)
        dialog.exec()

    def _paint_detail(self):
        empty_layout(self.detail)
        day_label = f"{self.day.month} 月 {self.day.day} 日  ·  {WEEKDAYS[self.day.weekday()]}"
        date_slip, heading = card("dateSlip", horizontal=True, margins=(9, 7, 9, 7))
        heading.addWidget(label(day_label, "section"), 1)
        if self.day == date.today():
            heading.addWidget(label("今天", "badge"))
        self.detail.addWidget(date_slip)
        selected = next((row for row in self._active() if row["id"] == self.selected_id), None)
        error = self._calendar_error
        self.detail_problem.setText(error[1] if error and error[0] == self.selected_id else '')
        self.detail_problem.setVisible(bool(self.detail_problem.text()))
        if selected is None:
            records = self.month_rows.get(self.day, [])
            self.detail.addWidget(label(f"{len(records)} 个事项" if records else "这天没有安排", "muted"))
            for event in records:
                action = ElidedButton(self._calendar_title(event, self.day),
                                      lambda _, row=event: self.select_day(self.day, row), "agendaItem")
                action.setProperty("done", event.get("status") == "completed")
                action.setProperty("overdue", due_group(event) == "overdue")
                self.detail.addWidget(action)
            self.detail.addWidget(button("在这天新建", lambda: self.edit(), "quiet", "plus"))
            self.detail.addStretch()
            return
        row = selected
        done = row.get("status") == "completed"
        mode = theme_key()
        locked = (self.app.account_id(), row['id']) in self.event_writes
        complete_text = "恢复未完成" if done else "标记完成"
        complete = button(
            ("✓" if done else "") if mode == "sprout" else f"{'✓' if done else '□'}  {complete_text}",
            lambda: self._action(row, "reopen" if done else "complete"),
            "eventCheck" if mode == "sprout" else "completeAction",
        )
        complete.setProperty("done", done)
        complete.setEnabled(not locked)
        complete.setAccessibleName(complete_text)
        complete.setToolTip(complete_text)
        event_card = EventPaper()
        event_card.setObjectName("foldedCard")
        note = box(event_card, margins=(12, 14, 17, 12), spacing=8)
        self.detail.addWidget(event_card)
        heading = box(horizontal=True, spacing=7)
        if mode == "sprout":
            complete.setFixedSize(25, 25)
            heading.addWidget(complete, alignment=Qt.AlignmentFlag.AlignVCenter)
        elif mode == "cream":
            mark = label()
            mark.setPixmap(icon("calendar", palette()["link"]).pixmap(23, 23))
            heading.addWidget(mark, alignment=Qt.AlignmentFlag.AlignTop)
        heading.addWidget(label(row["title"], "large", True), 1)
        note.addLayout(heading)
        description = STATUS.get(row.get("status"), "进行中")
        if due_group(row) == "overdue":
            description = "逾期"
        badges = box(horizontal=True, spacing=6)
        badges.addWidget(label(KIND.get(row.get('kind'), '日程'), "badge"))
        badges.addWidget(label("✓ 已完成" if done else description,
                               "completedBadge" if done else "overdueBadge" if description == "逾期" else "badgeOk"))
        badges.addStretch()
        if mode != "sprout" or done or description == "逾期":
            note.addLayout(badges)
        note.addWidget(label(event_time_text(row), "eventWhen", True))
        if location := row.get('location'):
            note.addWidget(label('地点待确认' if location == '待确认' else location, "muted", True))
        if row.get('details'):
            note.addWidget(label(row['details'], "", True))
        if row.get("evidence"):
            note.addWidget(StickerButton("查看依据", lambda: self.open_evidence(row["id"], row["title"]),
                                         "evidence", primary=False))
        else:
            note.addWidget(label("这条事项暂无关联依据", "small"))
        divider = QFrame()
        divider.setObjectName("rule")
        note.addWidget(divider)
        if mode != "sprout":
            note.addWidget(complete)
        other_actions = box(horizontal=True, spacing=4)
        for caption, on_click, style in (
            ("编辑事项", lambda: self.edit(row), "quiet"),
            ("删除事项", lambda: self._action(row, "delete"), "danger"),
        ):
            control = button(caption, on_click, style)
            control.setEnabled(not locked)
            other_actions.addWidget(control, 1)
        note.addLayout(other_actions)
        if locked:
            note.addWidget(label("正在保存更改…", "small"))
        self.detail.addStretch()

    def _action(self, row, action):
        caption = {'complete': '标记完成', 'reopen': '恢复为未完成', 'delete': '删除事项'}[action]
        self._write_calendar(caption, row['id'], lambda account: self.service.event_action(
            row['id'], action, expected_account=account))

    def edit(self, row=None):
        guide = self.create_event_guide if row is None else None
        if guide is not None:
            self.create_event_guide = None
        dialog = EventDialog(self, row, self.day, guide=guide)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            dialog.deleteLater()
            if guide is not None:
                guide('cancelled', '已关闭表单，本次没有创建事项。')
            return
        fields = dialog.values()
        dialog.deleteLater()
        event_id = row.get("id") if row else None
        if row and row.get("version"):
            fields["version"] = row["version"]
        if guide is not None:
            guide('saving', '正在保存到月历…')
        self._write_calendar('保存事项', event_id, lambda account: self.service.save_event(
            fields, event_id, expected_account=account), select=True, guide=guide)

    def _write_calendar(self, caption, event_id, write, *, select=False, guide=None):
        account = self.app.account_id()
        key = (account, event_id)
        if key in self.event_writes:
            if guide is not None:
                guide('failed', '已有事项正在保存。稍后可以重新打开表单重试。')
            return
        previous_day, previous_selection = self.day, self.selected_id
        self.event_writes.add(key)
        self._calendar_error = None
        self._paint_detail()

        def changed(updated):
            self.event_writes.discard(key)
            if account != self.app.account_id():
                return
            if guide is not None and (not isinstance(updated, dict) or not updated.get('id')):
                failed('没有收到日程保存结果。请在月历核对后再试。')
                return
            self._write_revision += 1
            if isinstance(updated, dict):
                identifier = updated['id']
                self.events = [item for item in self.events if item['id'] != identifier]
                if updated['status'] in {'active', 'completed'}:
                    self.events.append(updated)
                    if select and (self.day, self.selected_id) == (previous_day, previous_selection):
                        self.day = self._dated(updated)
                        self.month = self.day.replace(day=1)
                        self.selected_id = identifier
                elif self.selected_id == identifier:
                    self.selected_id = None
                self._paint_month()
                if guide is not None:
                    time = f" {updated['time']}" if updated.get('time') else ''
                    guide('saved', f"已保存「{updated['title']}」到 {updated['date']}{time} 的月历。")
                if select and updated['status'] in {'active', 'completed'}:
                    self.event_saved.emit()
            self.reload()

        def failed(error):
            self.event_writes.discard(key)
            if account == self.app.account_id():
                self._calendar_error = (event_id, f"{caption}失败 · {error}")
                self._paint_detail()
                self.reload()
                if guide is not None:
                    guide('failed', f'保存失败 · {error}')

        if not self.app.run(caption, lambda: write(account), changed,
                            f'calendar-write:{account}:{event_id or "new"}', failed):
            self.event_writes.discard(key)
            self._paint_detail()
            if guide is not None:
                guide('failed', '当前无法开始保存，请稍后重试。')

    def _paint_pending(self, rows):
        empty_layout(self.pending_list)
        self.pending_cards.clear()
        self.pending_controls.clear()
        present = [row for row in rows if row.get("status", "pending") in {"open", "pending", "new"}]
        intro, lead = card("intro")
        lead.addWidget(label("待你确认的事项", "large"))
        lead.addWidget(label("报名资格、冲突通知和缺少时间的事项会留在这里。确认后写入月历。", "muted", True))
        grouped = {}
        for row in present:
            for item in row.get("profile_questions") or ():
                if not item.get("answer"):
                    grouped.setdefault(item["key"], (row, item))
        if len(grouped) > 1:
            pairs = list(grouped.values())
            lead.addWidget(button(f"一次回答 {len(pairs)} 个画像问题",
                                  lambda: self._answer_pending(pairs[0][0], [item for _, item in pairs]),
                                  "quiet"), alignment=Qt.AlignmentFlag.AlignLeft)
        self.pending_list.addWidget(intro)
        if not present:
            self.pending_list.addWidget(label("目前没有待定事项", "muted"))
        for row in present:
            frame, layout = card()
            self.pending_cards[row["id"]] = frame
            controls = self.pending_controls[row["id"]] = {}
            needs_eligibility = row.get("profile_key") in ELIGIBILITY_QUESTIONS and row.get("eligibility") is not True
            questions = row.get("profile_questions") or []
            unanswered = [item for item in questions if not item.get("answer")]
            primary = row.get("profile_question_primary", True)
            fields = {**(row.get("existing_fields") or {}), **(row.get("fields") or {})}
            cancellation = row.get("operation") == "cancel" and bool(row.get("event_id"))
            ready = pending_default_ready(row, fields)
            choices = []
            needs_profile = row.get("profile_key") and row.get("question") and not row.get("profile_answer")
            if not (cancellation or unanswered or needs_eligibility or needs_profile):
                for candidate in row.get("candidates") or ():
                    if not isinstance(candidate, dict) or not isinstance(choice := candidate.get("fields", candidate), dict):
                        continue
                    try:
                        full = validate_schedule_fields({"title": row.get("title") or "", **fields, **choice})
                    except ValueError:
                        continue
                    time_place = " · ".join(filter(None, (event_time_text(full), full.get("location"))))
                    name = str(candidate.get("label") or "").strip()
                    text = f"{name} · {time_place}" if name and name not in time_place else time_place
                    choices.append((full["date"], text, choice))
            question = row.get('question') or ''
            date_only = choices and _DATE_QUESTION.search(question) and not _OTHER_QUESTION_INFO.search(question)
            generic_question = bool(question and not row.get('profile_key') and not date_only)
            generic_answer_saved = generic_question and bool(row.get('answer'))
            heading = box(horizontal=True)
            heading.addWidget(label(row.get("title") or "未命名事项", "section", True), 1)
            state = ("待确认取消" if cancellation else "有可选方案" if choices else "有默认方案" if ready else
                     "待补充画像" if unanswered else "安排待核对")
            heading.addWidget(label(state, "badgeOk" if ready or choices else "badge"),
                              alignment=Qt.AlignmentFlag.AlignTop)
            layout.addLayout(heading)
            if row.get("reason"):
                layout.addWidget(label(row["reason"], "muted", True))
            if questions:
                for question in questions:
                    answer = question.get("answer")
                    if answer:
                        caption = f"{question['question']}  已回答 · {answer}"
                    elif question.get("primary", primary):
                        caption = question["question"]
                    else:
                        caption = "等待另一张卡片中的同一项画像答复"
                    layout.addWidget(label(caption, "muted", True))
            elif question and (generic_question or row.get('profile_key')):
                if not primary:
                    caption = "等待同一项画像答复"
                elif generic_answer_saved:
                    caption = "已保存答复"
                elif row.get("profile_answer"):
                    caption = "已有画像回答 · " + row["profile_answer"]
                else:
                    caption = question
                layout.addWidget(label(caption, "muted", True))
            time_place = "  ·  ".join(filter(None, (event_time_text(fields), fields.get("location"))))
            if cancellation:
                caption = "确认后取消原日程，可在变更记录中撤销"
            elif choices:
                date_choice = not fields.get("date") or len({day for day, _, _ in choices}) > 1
                if generic_question:
                    caption = "可以回答后核对，也可直接选择与你相符的安排。"
                else:
                    caption = "请选择日期，选定后会加入月历。" if date_choice else "请选择安排，选定后会写入月历。"
            elif ready:
                caption = "默认方案 · " + time_place
            elif time_place:
                caption = '已知安排 · ' + time_place
            else:
                caption = "待核实日期，可编辑后加入"
            layout.addWidget(label(caption, "small", True))
            if not ready and not cancellation and not choices:
                layout.addWidget(label(row.get('default_reason') or '核对到足够依据后可采用默认方案。', 'small', True))
            if choices:
                choice_list = controls['choices'] = QWidget()
                choices_layout = box(choice_list, spacing=4)
                for _, text, choice in choices:
                    option = button(text, lambda _, r=row, c=choice: self._resolve(r, "accept", c), "chip")
                    choices_layout.addWidget(option, alignment=Qt.AlignmentFlag.AlignLeft)
                layout.addWidget(choice_list)
            actions = box(horizontal=True)
            controls['evidence'] = button("查看依据", lambda _, r=row: self.open_pending_evidence(r), "quiet", "link")
            actions.addWidget(controls['evidence'])
            if hasattr(self.service, "review_pending"):
                if row.get("image_review"):
                    actions.addWidget(button("重读图片", lambda _, r=row: self._review_pending(r, True), "quiet"))
                elif generic_answer_saved or (questions and not unanswered and not ready and not choices):
                    actions.addWidget(button("重新核对", lambda _, r=row: self._review_pending(r), "quiet"))
            actions.addStretch()
            controls['ignore'] = button("保留原日程" if cancellation else "不加入日程",
                                        lambda _, r=row: self._resolve(r, "ignore"), "quiet")
            actions.addWidget(controls['ignore'])
            if not cancellation:
                controls['edit'] = button("编辑后修改" if row.get("event_id") else "编辑后加入",
                                          lambda _, r=row: self._edit_pending(r))
                actions.addWidget(controls['edit'])
            visible_questions = [item for item in unanswered if item.get("primary", primary)]
            if visible_questions:
                title = f"回答 {len(visible_questions)} 个问题" if len(visible_questions) > 1 else "回答并保存画像"
                controls['answer'] = button(title, lambda _, r=row, q=visible_questions: self._answer_pending(r, q),
                                            "primary" if not ready else "")
                actions.addWidget(controls['answer'])
            elif not questions and needs_eligibility and primary:
                controls['eligibility'] = frame
                for answer in ("是", "不是"):
                    actions.addWidget(button(answer, lambda _, r=row, a=answer: self._resolve(r, "answer", {"answer": a})))
            elif not questions and primary and (generic_question or (question and needs_profile)):
                answer_caption = ("回答并保存画像" if row.get("profile_key") else
                                  "修改答复" if generic_answer_saved else "回答问题")
                controls['answer'] = button(answer_caption, lambda _, r=row: self._answer_pending(r))
                actions.addWidget(controls['answer'])
            if cancellation:
                confirm = button("确认取消原日程", lambda _, r=row: self._resolve(r, "confirm"), "danger")
                confirm.setEnabled(not unanswered and not needs_eligibility)
                controls['cancellation'] = frame
                actions.addWidget(confirm)
            elif ready:
                controls['default'] = button("采用默认方案", lambda _, r=row: self._resolve(r, "accept"), "primary")
                actions.addWidget(controls['default'])
            layout.addLayout(actions)
            self.pending_list.addWidget(frame)
            if row['id'] in self.pending_busy:
                frame.hide()
        self.pending_list.addStretch()
        self._show_pending_guide(present)

    def start_pending_guide(self, report, hint=''):
        self.stop_pending_guide()
        self.pending_guide = PendingGuide(report, hint.strip())
        self._pending_feedback('waiting', '正在打开待定并读取当前事项。')
        self._show(1, load=False)
        self.app.show_page(2)

    def stop_pending_guide(self):
        if self.pending_guide is not None:
            self.pending_guide = None
            self.app.ui_guidance.clear()

    def _pending_feedback(self, stage, message):
        guide = self.pending_guide
        if guide and (guide.stage, guide.message) != (stage, message):
            guide.stage, guide.message = stage, message
            guide.report(stage, message)

    def _pending_pointer(self, target, caption):
        if target is None:
            return
        guide = self.pending_guide
        stage = guide.stage

        def point():
            if self.pending_guide is not guide or guide.stage != stage or not target.isVisible():
                return
            owner = target.parentWidget()
            while owner:
                if isinstance(owner, QScrollArea):
                    owner.ensureWidgetVisible(target, 16, 16)
                owner = owner.parentWidget()
            guidance = self.app.ui_guidance
            guidance.clear()
            guidance.overlay.point_to(target, caption)

        # Pending cards are rebuilt from a fresh result and Qt lays them out after the callback.
        QTimer.singleShot(0, target, point)

    def _show_pending_guide(self, present):
        guide = self.pending_guide
        if not guide or not self.isVisible() or self.body.currentIndex() != 1:
            return
        if guide.stage in ('answering', 'saving', 'closed', 'reviewing'):
            return
        if guide.item_id:
            target = next((row for row in present if row['id'] == guide.item_id), None)
            if target is None:
                self.app.ui_guidance.clear()
                self._pending_feedback('closed', '这条事项已不在待定列表。可以在月历或变更记录核对结果。')
                return
        elif guide.hint:
            matches = [row for row in present if guide.hint.casefold() in (row.get('title') or '').casefold()]
            if len(matches) != 1:
                self._pending_feedback('waiting', '有多条待定符合这个名称，请在要处理的卡片点「查看依据」。' if matches
                                       else '未找到这个待定事项，请检查标题。原有日程不会改变。')
                return
            target = matches[0]
        elif present:
            target = present[0]
        else:
            self._pending_feedback('waiting', '目前没有待定事项。将来有缺少日期或资格的通知时，可在这里核对。')
            return
        controls = self.pending_controls[target['id']]
        if guide.stage in ('waiting', 'evidence'):
            caption = '第 1 / 3 步 · 点击「查看依据」核对通知原文。你也可以点另一张待定卡的「查看依据」。'
            self._pending_feedback('evidence', caption)
            self._pending_pointer(controls['evidence'], caption)
        elif guide.stage == 'missing':
            self._pending_pointer(controls['evidence'], guide.message)
        elif guide.stage in ('error', 'answer_saved'):
            self._pending_retry_pointer(controls, guide.message)
        elif guide.stage == 'decision':
            self._guide_pending_decision(controls)

    def _pending_retry_pointer(self, controls, message):
        target = next(controls[kind] for kind in ('answer', 'choices', 'default', 'edit', 'evidence') if kind in controls)
        self._pending_pointer(target, message)

    def _guide_pending_decision(self, controls):
        for kind, detail in (
                ('answer', '通知还取决于你的回答。点击这里输入你确认知道的信息。不确定时可以先保留待定。'),
                ('eligibility', '通知还取决于你的资格。请按实际情况选择「是」或「不是」，不确定时可以先保留待定。'),
                ('choices', '这里有多个方案。核对日期和地点后，由你选择符合原通知的一项。'),
                ('cancellation', '核对是否确实取消。只有确定后才点「确认取消原日程」，也可以保留原日程。'),
                ('default', '请核对默认日期、时间和地点。确认匹配时，点「采用默认方案」。'),
                ('edit', '目前没有可直接采用的方案。仅在你确定日期或时间时手动编辑；不确定时可以先保留待定。')):
            if target := controls.get(kind):
                caption = f'第 2 / 3 步 · {detail}'
                self._pending_feedback('decision', caption)
                self._pending_pointer(target, caption)
                return

    def _update_pending_count(self):
        count = sum(row.get("status", "pending") in {"open", "pending", "new"}
                    and row["id"] not in self.pending_busy for row in self.pending_rows)
        self.tabs[1].setText(f"待定  ·  {count}" if count else "待定")

    def _edit_pending(self, row):
        existing = row.get("existing_fields") or next(
            (event for event in self.events if event["id"] == row.get("event_id")), {})
        fields = {"title": row.get("title", ""), **existing, **(row.get("fields") or {})}
        dialog = EventDialog(self, fields, self.day)
        guide = self._pending_observer(row['id'])
        if guide:
            self._pending_feedback('answering', '请按你掌握的通知填写并核对日期和时间，点击保存后才会提交。')
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._resolve(row, "edit", dialog.values())
        elif guide is self.pending_guide and guide:
            self._pending_cancelled(row['id'], '已关闭编辑，原待定保留。可以回来看依据或选择方案。')
        dialog.deleteLater()

    def _answer_pending(self, row, questions=()):
        dialog = QDialog(self)
        dialog.setWindowTitle("回答待定问题")
        dialog.resize(560, 300)
        outer = box(dialog, margins=(22, 20, 22, 20), spacing=12)
        header, heading = card("intro")
        heading.addWidget(label("回答并保存画像" if questions or row.get("profile_key") else "回答待定问题", "large"))
        if questions or row.get("profile_key"):
            copy = "选择通知里的选项，也可直接填写。答复会供关联事项复核。"
            if len(questions) > 1:
                copy += "可以先回答你知道的问题。"
            heading.addWidget(label(copy, "muted", True))
        outer.addWidget(header)
        content = QWidget()
        prompts = box(content, margins=(0, 0, 4, 2), spacing=12)
        inputs = {}
        for item in questions or ({"question": row.get("question")},):
            prompt, inner = card()
            inner.addWidget(label(item["question"], "section", True))
            reply = QLineEdit()
            reply.setPlaceholderText('选上面的建议，也可以自行填写' if item.get('options') else '输入你的答复')
            saved = item.get("answer") if questions else row.get("profile_answer") or row.get("answer")
            reply.setText(saved or "")
            if options := item.get("options"):
                choices = QGridLayout()
                choices.setSpacing(6)
                group = QButtonGroup(prompt)
                for index, value in enumerate(options[:8]):
                    choice = button(str(value), lambda _, text=str(value), target=reply: target.setText(text), "chip")
                    choice.setCheckable(True)
                    group.addButton(choice)
                    choices.addWidget(choice, index // 4, index % 4)
                def sync_choices(text, group=group):
                    group.setExclusive(False)
                    for choice in group.buttons():
                        choice.setChecked(choice.text().casefold() == text.strip().casefold())
                    group.setExclusive(True)
                reply.textChanged.connect(sync_choices)
                sync_choices(reply.text())
                inner.addLayout(choices)
            inner.addWidget(reply)
            prompts.addWidget(prompt)
            inputs[item.get("key")] = reply
        prompts.addStretch()
        if len(inputs) > 2:
            dialog.resize(560, 495)
            outer.addWidget(scroll(content), 1)
        else:
            outer.addWidget(content)
        send = button("提交答复", dialog.accept, "primary")
        def update_send():
            send.setEnabled(any(reply.text().strip() for reply in inputs.values()))
        for reply in inputs.values():
            reply.textChanged.connect(update_send)
        update_send()
        actions = box(horizontal=True)
        actions.addStretch()
        actions.addWidget(button("稍后", dialog.reject, "quiet"))
        actions.addWidget(send)
        outer.addLayout(actions)
        next(iter(inputs.values())).setFocus()
        guide = self._pending_observer(row['id'])
        if guide:
            self._pending_feedback('answering', '请填写你确认知道的答复。仍不确定时，可以点「稍后」保留待定。')
        if dialog.exec() == QDialog.DialogCode.Accepted:
            answers = {key: text for key, reply in inputs.items() if (text := reply.text().strip())}
            if answers:
                fields = {"answers": answers} if questions else {"answer": answers[None]}
                self._resolve(row, "answer", fields)
        elif guide is self.pending_guide and guide:
            self._pending_cancelled(row['id'], '未提交答复，原待定保留。')
        dialog.deleteLater()

    def _pending_observer(self, identifier):
        guide = self.pending_guide
        if guide and guide.item_id == identifier and guide.stage != 'closed':
            return guide
        return None

    def _pending_cancelled(self, identifier, message):
        self._pending_feedback('error', message)
        if controls := self.pending_controls.get(identifier):
            self._pending_retry_pointer(controls, message)

    def _resolve(self, row, action, fields=None):
        identifier = row["id"]
        account = self.app.account_id()
        if identifier in self.pending_inflight:
            return
        guide = self._pending_observer(identifier)
        self.pending_inflight.add(identifier)
        if action != "answer":
            self.pending_busy.add(identifier)
            if frame := self.pending_cards.get(identifier):
                frame.hide()
        self._update_pending_count()
        if guide:
            self.app.ui_guidance.clear()
            self._pending_feedback('saving', '第 3 / 3 步 · 正在保存你的选择。')

        def write():
            if account != self.app.account_id():
                raise ValueError("账号已切换，请在原账号处理。")
            if action == "answer" and hasattr(self.service, "review_pending"):
                return self.service.resolve_pending(identifier, action, fields, defer_review=True)
            return self.service.resolve_pending(identifier, action, fields)

        def complete(result):
            self.pending_inflight.discard(identifier)
            self.pending_busy.discard(identifier)
            if account != self.app.account_id():
                return
            if action == "answer":
                self.app.notice("答复已保存")
                if guide is self.pending_guide and guide:
                    self._pending_feedback('answer_saved', '答复已保存。仍待确定的安排会保留在这里。')
                if isinstance(result, dict):
                    if result.get("review_ids") and hasattr(self.service, "review_pending_many"):
                        self._review_answered(result["review_ids"], account)
                    elif result.get("review"):
                        self._review_pending(row, answer_saved=True)
            else:
                self.pending_rows = [item for item in self.pending_rows if item['id'] != identifier]
                self._update_pending_count()
                if row.get("operation") == "cancel":
                    message = "已保留原日程" if action == "ignore" else "已取消原日程"
                else:
                    message = "已跳过" if action == "ignore" else "已保存日程"
                self.app.notice(message)
                if guide is self.pending_guide and guide:
                    self._pending_feedback('closed', f'第 3 / 3 步 · {message}。')
                if not self.pending_rows:
                    self._paint_pending([])
            if action == "answer":
                self.reload()

        def failed(message):
            self.pending_inflight.discard(identifier)
            self.pending_busy.discard(identifier)
            if account != self.app.account_id():
                return
            if frame := self.pending_cards.get(identifier):
                frame.show()
            self._update_pending_count()
            if guide is self.pending_guide and guide:
                self._pending_cancelled(identifier, f'保存未完成 · {message}。原待定仍保留，请核对后重试。')
            self.reload()

        if not self.app.run("", write, complete, "pending-local:" + identifier, failed):
            failed("已有待定任务正在处理")

    def _review_answered(self, pending_ids, account):
        guided = self.pending_guide.item_id if self.pending_guide else ''
        identifier = guided if guided in pending_ids else pending_ids[0]
        self._queue_pending_review(account, identifier, lambda: self.service.review_pending_many(pending_ids),
                                   "答复已保存，关联事项已排队复核。")

    def _review_pending(self, row, images=False, *, answer_saved=False):
        identifier, account = row["id"], self.app.account_id()
        message = ('图片已排队重读。' if images else '答复已保存，事项已排队复核。' if answer_saved
                   else '待定事项已排队复核。')
        self._queue_pending_review(account, identifier, lambda: self.service.review_pending(identifier, images), message)

    def _queue_pending_review(self, account, identifier, review, queued_message):
        channel = f'pending-review:{account}:{identifier}'
        if channel in self.app.jobs:
            return
        guide = self._pending_observer(identifier)
        self.app.notice(queued_message)
        if guide:
            self._pending_feedback('reviewing', queued_message)

        def done(result):
            if account != self.app.account_id():
                return
            result = result or {}
            results = result.get('results', [result])
            if result.get('errors'):
                stage, message = 'error', '部分事项复核失败，可重新核对。'
            elif any(item.get('scheduled') for item in results):
                stage, message = 'closed', '复核完成，日程已更新。'
            elif results and all(item.get('status') in {'accepted', 'ignored', 'closed'} for item in results):
                stage, message = 'closed', '这些待定事项已处理。'
            else:
                stage, message = 'answer_saved', '复核完成，仍需确认安排。'
            self.app.notice(message, bool(result.get('errors')))
            if guide is self.pending_guide and guide:
                self._pending_feedback(stage, message)
            self.reload()

        def failed(message):
            if account == self.app.account_id():
                self.app.notice(f'复核失败 · {message}', True)
                if guide is self.pending_guide and guide:
                    self._pending_feedback('error', f'复核失败 · {message}。已保存的答复会保留。')
                self.reload()

        if not self.app.run('', lambda: review() if account == self.app.account_id() else None,
                            done, channel, failed):
            failed('暂时无法开始待定复核')

    def _paint_history(self, rows):
        empty_layout(self.history_list)
        intro, lead = card("intro")
        lead.addWidget(label("日程变更记录", "large"))
        lead.addWidget(label("查看写入前后的值，或撤销最近的修改、删除和状态变化。", "muted", True))
        self.history_list.addWidget(intro)
        if not rows:
            self.history_list.addWidget(label("目前没有变更记录", "muted"))
        verbs = {"create": "新增", "update": "修改", "complete": "完成", "reopen": "重开",
                 "delete": "删除", "cancel": "取消", "undo": "撤销", "edit": "编辑", "restore": "恢复"}
        for row in rows:
            frame, layout = card()
            head = box(horizontal=True)
            head.addWidget(label(row.get("title") or "事项变更", "section", True), 1)
            head.addWidget(label(datetime_text(row.get("created_at")), "small"))
            layout.addLayout(head)
            verb = verbs.get(row.get("action"), row.get("action", ""))
            layout.addWidget(label(f"{verb}  ·  已撤销" if row.get("undone") else verb, "muted"))
            before = row.get("before") or {}
            after = row.get("after") or {}
            differences = []
            names = {"title": "标题", "date": "日期", "time": "时间", "end_date": "结束日期",
                     "end_time": "结束时间", "location": "地点", "details": "备注", "status": "状态"}
            for key, caption in names.items():
                if before and after and before.get(key) != after.get(key):
                    previous = before.get(key) or "—"
                    current = after.get(key) or "—"
                    if key == "status":
                        previous = STATUS.get(previous, previous)
                        current = STATUS.get(current, current)
                    differences.append(f"{caption}  {previous} → {current}")
            if differences:
                layout.addWidget(label("\n".join(differences), "small", True))
            if not row.get("undone") and row.get("action") not in {"undo", "撤销"}:
                layout.addWidget(button("撤销此项", lambda _, r=row: self._undo(r), "quiet"), alignment=Qt.AlignmentFlag.AlignLeft)
            self.history_list.addWidget(frame)
        self.history_list.addStretch()

    def _undo(self, row):
        self._write_calendar("撤销变更", row.get("event_id"), lambda account: self.service.undo(
            row["id"], expected_account=account))

    def open_evidence(self, event_id, title):
        self.app.run("", lambda: self.service.evidence(event_id), lambda rows: self._evidence_dialog(title, rows), "evidence")

    def open_pending_evidence(self, row):
        guide = self.pending_guide
        account = self.app.account_id()
        if guide and guide.stage not in ('closed', 'saving', 'answering', 'reviewing'):
            guide.item_id = row['id']
            self._pending_feedback('evidence', '第 1 / 3 步 · 正在读取所选待定的通知原文。')
        else:
            guide = None

        def display(rows):
            if account != self.app.account_id():
                return
            self._evidence_dialog(row.get("title", "待定事项"), rows)
            if guide is not self.pending_guide or not guide or guide.item_id != row['id']:
                return
            if rows:
                self._pending_feedback('decision', '已查看依据。接下来请选择如何处理。')
            else:
                self._pending_feedback('missing', '没有读到可核对的原文。若不能确定安排，请先保留待定。')
            self._show_pending_guide(self.pending_rows)

        def failed(message):
            if guide is self.pending_guide and guide and account == self.app.account_id():
                self._pending_feedback('missing', f'依据未能读取 · {message}。请稍后重试。')
                self._show_pending_guide(self.pending_rows)

        if hasattr(self.service, "pending_evidence"):
            self.app.run("", lambda: self.service.pending_evidence(row["id"]), display, "evidence", failed)
        elif hasattr(self.service, "evidence_for_refs"):
            refs = row.get("evidence") or []
            self.app.run("", lambda: self.service.evidence_for_refs(refs), display, "evidence", failed)
        else:
            display(row.get("evidence") or [])

    def _evidence_dialog(self, title, rows, *, parent=None, compact=False):
        dialog = QDialog(parent or self)
        dialog.setWindowTitle("查看依据")
        available = dialog.screen().availableGeometry()
        dialog.resize(min(620, available.width() - 32), min(385 if compact else 630, available.height() - 42))
        layout = box(dialog, margins=(22, 19, 22, 18), spacing=11)
        layout.addWidget(label("查看依据", "large"))
        layout.addWidget(label(title, "muted", True))
        content = QWidget()
        inner = box(content, margins=(0, 0, 6, 4), spacing=10)
        if not rows:
            inner.addWidget(label("暂无可读取的来源", "muted"))
        for source in rows:
            if not isinstance(source, dict):
                source = {"text": str(source)}
            frame, info = card()
            info.addWidget(label(source.get("title") or source.get("session_title") or "聊天消息", "section", True))
            note = "  ·  ".join(filter(None, (str(source.get("sender") or ""), datetime_text(source.get("sent_at")), str(source.get("field") or ""))))
            info.addWidget(label(note, "small", True))
            if source.get("status") in {"missing", "recalled", "deleted"}:
                info.addWidget(label("该消息已撤回或在来源中缺失，以下为保留的版本。", "error", True))
            text = str(source.get("text") or source.get("excerpt") or source.get("id") or "")
            excerpt = label(text[:220] + ("…" if len(text) > 220 else ""), "", True)
            excerpt.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            info.addWidget(excerpt)
            evidence = QWidget()
            expanded = box(evidence)
            if len(text) > 220:
                body = label(text, "", True)
                body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                expanded.addWidget(body)
            for context in source.get("context") or []:
                if isinstance(context, dict):
                    body = label(f"{context.get('sender') or '消息'}  ·  {datetime_text(context.get('sent_at'))}\n{context.get('text', '')}", "muted", True)
                    body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    expanded.addWidget(body)
            if evidence.layout().count() and (len(text) > 220 or source.get("context")):
                evidence.hide()
                control = button("展开原文与上下文", name="quiet")
                def toggle(_, panel=evidence, target=control):
                    show = panel.isHidden()
                    panel.setVisible(show)
                    target.setText("收起上下文" if show else "展开原文与上下文")
                control.clicked.connect(toggle)
                info.addWidget(control, alignment=Qt.AlignmentFlag.AlignLeft)
                info.addWidget(evidence)
            attachments = source.get("attachment") or source.get("attachments") or []
            if isinstance(attachments, dict):
                attachments = [attachments]
            for attachment in attachments:
                if not isinstance(attachment, dict):
                    continue
                path = attachment.get("path") or attachment.get("original_path") or attachment.get("source_path")
                caption = attachment.get("name") or attachment.get("filename") or (Path(path).name if path else "附件")
                info.addWidget(label(caption, "muted", True))
                if attachment.get("excerpt"):
                    info.addWidget(label(attachment["excerpt"], "", True))
                if path and Path(path).is_file():
                    info.addWidget(button("打开附件", lambda _, p=path: QDesktopServices.openUrl(QUrl.fromLocalFile(p)), "quiet", "folder"))
            inner.addWidget(frame)
        inner.addStretch()
        layout.addWidget(scroll(content), 1)
        layout.addWidget(button("完成", dialog.accept), alignment=Qt.AlignmentFlag.AlignRight)
        dialog.exec()
