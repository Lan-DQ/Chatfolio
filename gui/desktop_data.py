from datetime import date, timedelta
from pathlib import Path
from time import time

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QDateEdit, QDialog, QFileDialog, QFormLayout, QLineEdit, QSpinBox,
    QGridLayout, QProgressBar, QStackedWidget, QWidget,
)

from gui.desktop_motion import Dropdown, SlidingChoices
from gui.desktop_usage import open_usage_dashboard
from gui.desktop_progress import ANALYSIS_PHASE, analysis_model_text, batch_context, batch_counts, lane_batch_caption, lane_caption, lane_stage
from gui.desktop_appearance import Mascot, palette, theme_key
from gui.desktop_stationery import SceneRibbon, StickerButton
from gui.desktop_style import icon
from gui.desktop_widgets import box, button, card, datetime_text, empty_layout, label, scroll


class Scope(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = box(self, horizontal=True)
        self.mode = Dropdown()
        for title, value in (("请选择首次读取范围", ""), ("最近 N 天", "days"),
                             ("指定日期至今", "date"), ("全部可读消息", "all")):
            self.mode.addItem(title, value)
        self.days = QSpinBox()
        self.days.setRange(1, 36500)
        self.days.setValue(30)
        self.days.setSuffix(" 天")
        self.days.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.days.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.days.setMaximumWidth(108)
        self.day_control = QWidget()
        stepper = box(self.day_control, horizontal=True, spacing=4)
        for glyph, handler in (("−", self.days.stepDown), ("+", self.days.stepUp)):
            item = button(glyph, handler, "compactAction")
            item.setFixedWidth(35)
            if glyph == "+":
                stepper.addWidget(self.days)
            stepper.addWidget(item)
        self.date = QDateEdit(QDate.currentDate().addDays(-30))
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setMaximumDate(QDate.currentDate())
        self.date.setCalendarPopup(True)
        self.mode.setMinimumWidth(146)
        layout.addWidget(self.mode)
        layout.addWidget(self.day_control)
        layout.addWidget(self.date)
        layout.addStretch()
        self.mode.currentIndexChanged.connect(self._changed)
        self._changed()

    def _changed(self):
        self.day_control.setVisible(self.mode.currentData() == "days")
        self.date.setVisible(self.mode.currentData() == "date")

    def value(self):
        mode = self.mode.currentData()
        if mode == "days":
            return {"mode": "days", "days": self.days.value()}
        if mode == "date":
            return {"mode": "date", "date": self.date.date().toString("yyyy-MM-dd")}
        if mode == "all":
            return {"mode": "all"}
        return None


class DataPage(QWidget):
    tracking_submitted = Signal()
    tracking_result = Signal(object, str)
    refresh_submitted = Signal()
    refresh_result = Signal(object, str)
    recheck_progress = Signal(str, str)

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.service = app.service
        self.setObjectName("plain")
        root = box(self, spacing=11)
        row = box(horizontal=True)
        self.tabs = []
        self.tab_track = SlidingChoices()
        for n, text in enumerate(("追踪", "普通导出")):
            item = button(text, lambda _, index=n: self.show_tab(index), "chip")
            item.setCheckable(True)
            self.tabs.append(item)
            self.tab_track.add(item)
        row.addWidget(self.tab_track)
        row.addStretch()
        row.addWidget(button("打开数据目录", lambda: self.app.open_folder(), "quiet", "folder"))
        root.addLayout(row)
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        self._tracking()
        self._archive()
        self.refresh_theme()
        self.show_tab(0, False)

    def show_tab(self, index, load=True):
        self.pages.setCurrentIndex(index)
        for n, tab in enumerate(self.tabs):
            tab.setChecked(n == index)
        self.tab_track.select(index)
        self.selection_changed()
        if index == 0 and load:
            self._sync_console()
            self.reload()

    def _tracking(self):
        pane = QWidget()
        layout = box(pane, margins=(2, 2, 8, 9), spacing=10)
        self.analysis_live = False
        self.track_rows = []
        intro, inner = card("intro", margins=(17, 13, 17, 13), spacing=7)
        self.tracking_setup = intro
        prep = SceneRibbon("data")
        toolbar = box(prep, horizontal=True, margins=(12, 10, 10, 10), spacing=9)
        title = box(spacing=3)
        title.addWidget(label("持续跟进选中的聊天", "large"))
        title.addWidget(label("每 12 小时同步，新消息交给 AI。", "muted", True))
        self.track_selection = label("", "small")
        title.addWidget(self.track_selection)
        toolbar.addLayout(title, 1)
        self.mascot = Mascot("data", height=96 if theme_key() == "miku" else 74)
        toolbar.addWidget(self.mascot, alignment=Qt.AlignmentFlag.AlignBottom)
        actions = self.setup_actions = box(spacing=5)
        self.tour_select = button("选择会话", self.app.select_sessions)
        actions.addWidget(self.tour_select)
        self.tour_refresh = button("全部刷新", lambda: self.refresh(), "quiet", "refresh")
        actions.addWidget(self.tour_refresh)
        toolbar.addLayout(actions)
        inner.addWidget(prep)
        range_card, range_body = card("panel", margins=(14, 10, 14, 10), spacing=5)
        range_body.addWidget(label("首次读取范围", "section"))
        self.track_scope = Scope()
        range_content = box(horizontal=True)
        range_content.addWidget(self.track_scope, 1)
        self.range_note = label("", "muted", True)
        range_content.addWidget(self.range_note)
        self.estimate_button = button("估算用量", self.estimate_tracking)
        self.estimate_button.setVisible(hasattr(self.service, "estimate_tracking"))
        range_content.addWidget(self.estimate_button)
        self.start_button = StickerButton("开启追踪", self.start_tracking, "track")
        range_content.addWidget(self.start_button)
        range_body.addLayout(range_content)
        range_body.addWidget(label("仅设置首次读取的起点。后续刷新接着上次读取，历史记录会保留。", "small", True))
        self.estimate_note = label("", "small", True)
        self.estimate_note.hide()
        range_body.addWidget(self.estimate_note)
        inner.addWidget(range_card)
        for signal in (self.track_scope.mode.currentIndexChanged, self.track_scope.days.valueChanged,
                       self.track_scope.date.dateChanged):
            signal.connect(self.estimate_note.hide)
            signal.connect(self._range_note)
        self._range_note()

        if hasattr(self.service, 'analysis_options'):
            options, line = card("panel", horizontal=True, margins=(14, 9, 14, 9), spacing=14)
            self.tour_options = options
            self.review_check = QCheckBox("AI 复核")
            self.review_check.setToolTip("本轮写入前复查候选及原文。结果显示拦下的事项和复核用量。"
                                         "准确率需按人工核对的日程样本衡量。")
            self.economy_check = QCheckBox("极省 Token")
            self.economy_check.setToolTip("全局生效。本地筛选、句子抽取和图片 OCR。可能漏掉线索很少的事项。"
                                          "模拟消息的正文输入减少 88.2%，实际费用随聊天和缓存情况变化。")
            current = self.service.analysis_options()
            self.review_check.setChecked(current["review"])
            self.economy_check.setChecked(current["economy"])
            self.parallel_choice = Dropdown()
            self.parallel_choice.setAccessibleName("AI 并行路数")
            self.parallel_choice.setToolTip("不同会话可同时分析，同一会话按顺序处理。本次修改从下轮生效。")
            for lanes in range(1, 6):
                self.parallel_choice.addItem(f"{lanes} 路", lanes)
            self.parallel_choice.setCurrentIndex(current.get("parallel", 3) - 1)
            self.parallel_choice.currentIndexChanged.connect(self._save_analysis_options)
            self.review_check.toggled.connect(self._save_analysis_options)
            self.economy_check.toggled.connect(self._save_analysis_options)
            line.addWidget(self.review_check)
            line.addWidget(self.economy_check)
            line.addStretch()
            line.addWidget(label("并行", "muted"))
            line.addWidget(self.parallel_choice)
            line.addWidget(button("用量与路由", self._usage_history, "quiet", "data"))
            inner.addWidget(options)

        layout.addWidget(intro)
        self.analysis_panel, analysis = card("intro", margins=(2, 2, 2, 2), spacing=8)
        face = QWidget()
        top = box(face, horizontal=True, margins=(18, 11, 13, 4), spacing=10)
        current_batch = box(spacing=8)
        self.analysis_status = label("AI 分析", "section", True)
        current_batch.addWidget(self.analysis_status)
        self.analysis_meter = QProgressBar()
        self.analysis_meter.setObjectName("analysisMeter")
        self.analysis_meter.setTextVisible(False)
        self.analysis_meter.setAccessibleName("已完成的分析批次")
        current_batch.addWidget(self.analysis_meter)
        self.analysis_context = label("", "muted", True)
        current_batch.addWidget(self.analysis_context)
        analysis_actions = box(horizontal=True)
        self.analysis_action = button("暂停分析", self.toggle_analysis, "quiet", "pause")
        analysis_actions.addWidget(self.analysis_action)
        self.analysis_held_action = button('继续挂起批次', lambda: self._resume_held_batches(), 'quiet')
        self.analysis_held_action.hide()
        analysis_actions.addWidget(self.analysis_held_action)
        analysis_actions.addWidget(button('查看步骤', self.app.show_analysis_activity, 'quiet', 'guide'))
        analysis_actions.addStretch()
        current_batch.addLayout(analysis_actions)
        top.addLayout(current_batch, 1)
        analysis.addWidget(face)
        lanes = QGridLayout()
        for column in range(3):
            lanes.setColumnStretch(column, 1)
        lanes.setSpacing(8)
        self.analysis_lanes = []
        for index in range(5):
            frame, inside = card("laneCard", margins=(13, 10, 13, 10), spacing=4)
            heading = box(horizontal=True, spacing=6)
            mark, phase = label(), label("", "lanePhase")
            heading.addWidget(mark)
            heading.addWidget(phase, 1)
            inside.addLayout(heading)
            chat, status = label("", "", True), label("", "small", True)
            inside.addWidget(chat)
            inside.addWidget(status)
            frame.hide()
            lanes.addWidget(frame, index // 3, index % 3)
            self.analysis_lanes.append((frame, chat, status, phase, mark))
        self.lane_panel = QWidget()
        self.lane_panel.setLayout(lanes)
        analysis.addWidget(self.lane_panel)
        self.lane_panel.hide()
        self._analysis_restart_requested = False
        self.analysis_panel.hide()
        layout.addWidget(self.analysis_panel)
        self.refresh_panel, self.refresh_details = card(margins=(13, 8, 13, 8), spacing=5)
        self.refresh_panel.hide()
        layout.addWidget(self.refresh_panel)
        tracks_bar = box(horizontal=True, spacing=8)
        self.tracks_title = label("当前账号的追踪任务", "section")
        tracks_bar.addWidget(self.tracks_title)
        self.recheck_range = Dropdown()
        self.recheck_range.setToolTip('仅复查已分析的消息。范围独立于首次读取范围。')
        for text, days in (('全部已分析', 0), ('近 7 天', 7), ('近 30 天', 30), ('近 90 天', 90)):
            self.recheck_range.addItem(text, days)
        if hasattr(self.service, 'recheck'):
            tracks_bar.addWidget(button('全部复查', self._recheck, 'quiet', 'refresh'))
            tracks_bar.addWidget(self.recheck_range)
            tracks_bar.addWidget(button('估算复查用量', self._estimate_recheck, 'quiet'))
        tracks_bar.addStretch(1)
        self.track_search = QLineEdit()
        self.track_search.setPlaceholderText("搜索追踪会话")
        self.track_search.setClearButtonEnabled(True)
        self.track_search.setMaximumWidth(230)
        self.track_search.textChanged.connect(self._render_tracks)
        tracks_bar.addWidget(self.track_search)
        self.track_filter = Dropdown()
        for caption, value in (("全部状态", ""), ("追踪中", "active"), ("已暂停", "paused"), ("待处理", "waiting")):
            self.track_filter.addItem(caption, value)
        self.track_filter.currentIndexChanged.connect(self._render_tracks)
        tracks_bar.addWidget(self.track_filter)
        layout.addLayout(tracks_bar)
        self.recheck_estimate_note = label('', 'small', True)
        self.recheck_estimate_note.hide()
        self.recheck_range.currentIndexChanged.connect(self._invalidate_recheck_estimate)
        if hasattr(self, 'review_check'):
            self.review_check.toggled.connect(self._invalidate_recheck_estimate)
            self.economy_check.toggled.connect(self._invalidate_recheck_estimate)
        layout.addWidget(self.recheck_estimate_note)
        self.tracks_layout = box(spacing=8)
        layout.addLayout(self.tracks_layout)
        layout.addStretch()
        self.pages.addWidget(scroll(pane))

    def refresh_theme(self):
        self.mascot.setFixedHeight(96 if theme_key() == "miku" else 74)
        self.mascot.refresh()
        self._sync_console()

    def _sync_console(self):
        self.analysis_panel.setVisible(self.analysis_live)
        self.analysis_action.setEnabled(self.analysis_live)
        if not self.analysis_live:
            self.analysis_held_action.hide()
            self.analysis_status.setText("等待下一次刷新")
            self.analysis_meter.setRange(0, 1)
            self.analysis_meter.setValue(0)
            self.analysis_context.hide()

    def _range_note(self):
        scope = self.track_scope.value() or {}
        mode = scope.get("mode")
        today = date.today()
        if mode == "days":
            start = max(date(1970, 1, 1), today - timedelta(days=scope["days"]))
            text = f"从 {start:%m 月 %d 日} 同一时刻开始"
        elif mode == "date":
            text = f"从 {scope['date']} 00:00 开始"
        elif mode == "all":
            text = "从微信可读取的最早记录开始"
        else:
            text = ""
        self.range_note.setText(text)

    def _archive(self):
        pane = QWidget()
        layout = box(pane, margins=(2, 2, 8, 9), spacing=10)
        lead, description = card("intro", margins=(17, 13, 17, 13))
        description.addWidget(label("普通导出", "large"))
        description.addWidget(label("按标签或完全相同的会话集合续写归档。滚动快照可单独分享指定范围。", "muted", True))
        layout.addWidget(lead)
        panel, inner = card(margins=(19, 15, 19, 15), spacing=12)
        form = QFormLayout()
        form.setSpacing(11)
        self.export_selection = label("", "muted")
        select_row = box(horizontal=True)
        select_row.addWidget(self.export_selection, 1)
        select_row.addWidget(button("选择会话", self.app.select_sessions))
        form.addRow("会话", select_row)
        self.archive_scope = Scope()
        form.addRow("读取范围", self.archive_scope)
        self.archive_mode = Dropdown()
        self.archive_mode.addItem("持续累积 · 默认", False)
        self.archive_mode.addItem("独立滚动快照", True)
        self.archive_mode.currentIndexChanged.connect(self._archive_mode_changed)
        form.addRow("更新方式", self.archive_mode)
        self.mode_hint = label("已存在的归档在原位置更新。", "small", True)
        form.addRow("", self.mode_hint)
        self.archive_format = Dropdown()
        for caption, key in (("Markdown · 推荐", "md"), ("JSONL", "jsonl"),
                             ("HTML", "html"), ("Excel", "excel"), ("CSV", "csv"),
                             ("PDF", "pdf"), ("AI 语料", "ai"), ("TXT", "txt"), ("JSON", "json")):
            self.archive_format.addItem(caption, key)
        form.addRow("格式", self.archive_format)
        self.archive_label = QLineEdit()
        self.archive_label.setPlaceholderText("可选。留空时按已选会话集合匹配")
        form.addRow("标签", self.archive_label)
        self.archive_folder = QLineEdit()
        self.archive_folder.setPlaceholderText(".\\data\\普通导出")
        files = box(horizontal=True)
        files.addWidget(self.archive_folder, 1)
        files.addWidget(button("浏览", self.pick_export_folder))
        files.addWidget(button("打开", self.open_export_folder, "quiet", "folder"))
        form.addRow("目录", files)
        self.copy_files = QCheckBox("另存附件副本")
        self.copy_files.setToolTip("默认记录文件名和微信原始路径。开启后在归档中保留附件副本。")
        form.addRow("附件", self.copy_files)
        inner.addLayout(form)
        controls = box(horizontal=True)
        controls.addWidget(label("附件默认记录原始路径", "small"), 1)
        self.export_button = button("导出归档", self.start_export, "primary", "data")
        controls.addWidget(self.export_button)
        inner.addLayout(controls)
        layout.addWidget(panel)
        self.result, self.result_layout = card()
        self.result.hide()
        layout.addWidget(self.result)
        layout.addStretch()
        self.pages.addWidget(scroll(pane))

    def _archive_mode_changed(self):
        self.mode_hint.setText("快照只保留所选范围。滚出范围的消息会从快照消失。" if self.archive_mode.currentData()
                               else "已存在的归档在原位置更新。")

    def pick_export_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择导出位置", self.archive_folder.text() or self.app.data_root)
        if folder:
            self.archive_folder.setText(folder)

    def open_export_folder(self):
        folder = self.archive_folder.text().strip() or str(Path(self.app.data_root) / "普通导出")
        self.app.open_folder(folder)

    def selection_changed(self):
        ids = self.app.selected_sessions()
        text = f"已选 {len(ids)} 个会话" if ids else "尚未选择会话"
        self.track_selection.setText(text)
        self.export_selection.setText(text)
        self.start_button.setEnabled(bool(ids))
        self.estimate_button.setEnabled(bool(ids))
        self.export_button.setEnabled(bool(ids))
        self.estimate_note.hide()

    def _save_analysis_options(self):
        self.service.save_analysis_options(self.review_check.isChecked(), self.economy_check.isChecked(),
                                           self.parallel_choice.currentData())
        self.estimate_note.hide()

    @staticmethod
    def _usage_text(usage):
        if not usage.get("requests"):
            return "没有请求记录"
        if usage.get("unreported_requests") == usage["requests"]:
            return f'{usage["requests"]:,} 次请求 · 服务未提供 Token 用量'
        pieces = [f'{usage["requests"]:,} 次请求', f'合计 {usage.get("total_tokens", 0):,} Token']
        for key, caption in (("input_tokens", "输入"), ("output_tokens", "输出"),
                             ("cache_hit_tokens", "缓存命中"), ("cache_miss_tokens", "缓存未命中")):
            if key in usage:
                pieces.append(f'{caption} {usage[key]:,}')
        if usage.get("unreported_requests"):
            pieces.append(f'{usage["unreported_requests"]:,} 次未返回用量')
        low, high = usage.get("cost_cny_low"), usage.get("cost_cny_high")
        if low is not None and high is not None:
            pieces.append(f'估算 ¥{low:.5f}–{high:.5f}')
        return "  ·  ".join(pieces)

    def _usage_history(self):
        open_usage_dashboard(self, self.app)

    def estimate_tracking(self):
        ids, scope = self.app.selected_sessions(), self.track_scope.value()
        if not scope:
            self.app.notice("请先明确选择追踪的读取范围。", True)
            self.track_scope.mode.setFocus()
            return

        get_options = getattr(self.service, "analysis_options", lambda: {})
        options = get_options()

        def show(result):
            if ids != self.app.selected_sessions() or scope != self.track_scope.value() or options != get_options():
                return
            text = (f'{result["from"]} 至 {result["to"]} · {result["messages"]:,} 条可读消息'
                    f'\n原始输入约 {result["input_low"]:,}–{result["input_high"]:,} Token')
            if "total_low" in result:
                calibrated = "按本机近期用量校准" if result["samples"] >= 6 else "暂无足够样本，初步估算"
                text += (f' · 预计整轮 {result["total_low"]:,}–{result["total_high"]:,} Token'
                         f'\n约为原始输入参考值的 {result["factor_low"]:.1f}–{result["factor_high"]:.1f} 倍'
                         f' · {calibrated} · 含检索、输出及启用的复核')
            self.estimate_note.setText(text)
            self.estimate_note.show()

        self.app.run("估算分析用量", lambda: self.service.estimate_tracking(ids, scope), show, "track-estimate")

    def start_tracking(self):
        ids = self.app.selected_sessions()
        scope = self.track_scope.value()
        if not scope:
            self.app.notice("请先明确选择追踪的读取范围。", True)
            self.track_scope.mode.setFocus()
            return

        def fail(error):
            self.tracking_result.emit({}, error or "开启追踪失败")

        if self.app.run("开启追踪", lambda: self.app.analysis_call(self.service.start_tracking, ids, scope),
                        self._tracking_started, "tracking", fail):
            self.tracking_submitted.emit()

    def _tracking_started(self, result):
        self.finish_analysis_progress(result or {})
        if result:
            self.show_refresh_result(result)
        self.reload()
        self.app.reload_sessions()
        self.app.calendar.reload()
        self.tracking_result.emit(result or {}, '')

    def start_export(self):
        ids = self.app.selected_sessions()
        scope = self.archive_scope.value()
        if not scope:
            self.app.notice("请先明确选择归档的读取范围。", True)
            self.archive_scope.mode.setFocus()
            return
        args = (ids, scope, self.archive_folder.text().strip(), self.archive_format.currentData(),
                self.archive_label.text().strip(), self.archive_mode.currentData(), self.copy_files.isChecked())
        self.result.hide()
        self.app.run("导出归档", lambda: self.service.export_archive(*args), self._exported, "export")

    def _exported(self, result):
        result = result or {}
        empty_layout(self.result_layout)
        failures = result.get("failed") or []
        headline = ("部分会话导出失败" if result.get("ok") or result.get("unchanged") else "归档导出失败") if failures else "归档已保存"
        self.result_layout.addWidget(label(headline, "error" if failures else "section"))
        for failure in failures[:8]:
            failure_info = label(f'{failure.get("title", "会话")} · {failure.get("error", "")}', "muted", True)
            failure_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.result_layout.addWidget(failure_info)
        where = result.get("folder") or result.get("archive_dir") or result.get("output") or result.get("path")
        if where:
            path_info = label(where, "muted", True)
            path_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.result_layout.addWidget(path_info)
            self.result_layout.addWidget(button("打开归档位置", lambda: self.app.open_folder(str(where)), "quiet", "folder"),
                                         alignment=Qt.AlignmentFlag.AlignLeft)
        counts = []
        for key, description in (("messages", "消息"), ("added", "新增"), ("changes", "变更"), ("events", "消息变更"), ("reused", "复用")):
            if isinstance(result.get(key), int):
                counts.append(f"{description} {result[key]}")
        if counts:
            self.result_layout.addWidget(label("  ·  ".join(counts), "small"))
        self.result.show()

    def show_refresh_result(self, result):
        empty_layout(self.refresh_details)
        head = box(horizontal=True)
        head.addWidget(label("最近一次刷新", "section"), 1)
        head.addWidget(label(datetime_text(time()), "small"))
        self.refresh_details.addLayout(head)
        operations = result.get("operations") or []
        labels = (
            ("synced", "同步会话"), ("added", "新增消息"), ("events", "消息变更"),
            ("analyzed", "已分析"), ("pending_batches", "待分析批次"),
        )
        summary = [f"{caption} {int(result.get(key, 0))}" for key, caption in labels if result.get(key)]
        if counts := result.get('batch_progress'):
            self.refresh_details.addWidget(label(batch_counts(counts), "muted", True))
            self.refresh_details.addWidget(label(" · ".join(
                f"{caption} {counts['operations'].get(key, 0)}"
                for key, caption in (("created", "新增"), ("updated", "修订"), ("pending", "待定"))), "small"))
        elif operations:
            summary.append(f"日程操作 {len(operations)}")
        self.refresh_details.addWidget(label("  ·  ".join(summary) or "已完成", "muted", True))
        if wait := result.get('analysis_wait'):
            self.refresh_details.addWidget(label(
                f"{wait['reason']} · {datetime_text(wait['until'])} 后自动重试 · 已保留剩余批次", 'muted', True))
        for switch in (result.get('route_switches') or [])[:5]:
            notice = label(f"{switch['from']} → {switch['to']} · {switch['reason']}", 'small', True)
            notice.setTextFormat(Qt.TextFormat.PlainText)
            self.refresh_details.addWidget(notice)
        usage = result.get("usage") or {}
        if usage.get("requests"):
            self.refresh_details.addWidget(label("本次刷新  ·  " + self._usage_text(usage), "small", True))
        review = result.get("review") or {}
        if review.get("checked") or review.get("dropped") or review.get("held"):
            review_usage = (usage.get("by_stage") or {}).get("review") or {}
            review_text = (f'AI 复核 {review.get("checked", 0):,} 项 · 转待定 {review.get("held", 0):,}'
                           f' · 拦下 {review.get("dropped", 0):,}（含规则）')
            if review_usage.get("requests"):
                review_text += f' · 复核用量 {review_usage["total_tokens"]:,} Token'
                if review_usage.get("unreported_requests"):
                    review_text += '（部分未报告）'
            self.refresh_details.addWidget(label(review_text, "small", True))
        if result.get("filtered"):
            self.refresh_details.addWidget(label(
                f'极省模式  ·  本地保留 {result["filtered"]:,} 条未发给 AI · 提交 {result.get("submitted", 0):,} 条',
                "small", True))
        errors = result.get("errors", [])
        if operations or errors:
            toggle = button("展开结果", name="quiet")
            more = QWidget()
            lines = box(more)
            for item in operations[:15]:
                description = {
                    "active": "写入日程", "pending": "待确认", "cancelled": "取消日程",
                }.get(item.get("status"), "更新事项")
                lines.addWidget(label(f"{description}  ·  {item.get('title') or '在日程中查看'}", "muted", True))
            for problem in errors[:8]:
                detail = label(str(problem), "error", True)
                detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                lines.addWidget(detail)
            if len(operations) > 15 or len(errors) > 8:
                lines.addWidget(label("其余日程操作可在日程的「变更记录」查看。", "small", True))

            def expand():
                expanded = more.isHidden()
                more.setVisible(expanded)
                toggle.setText("收起结果" if expanded else "展开结果")

            more.hide()
            toggle.clicked.connect(expand)
            self.refresh_details.addWidget(toggle, alignment=Qt.AlignmentFlag.AlignLeft)
            self.refresh_details.addWidget(more)
        self.refresh_panel.show()

    def analysis_progress(self, state):
        paused = self.service.analysis_paused()
        counts = state.get('batch_progress') or {}
        summary = batch_counts(counts)
        if paused:
            status = '正在暂停 · 等待当前请求返回' if state.get('lanes') else '分析已暂停'
            context = ' · '.join(filter(None, (summary, batch_context(counts))))
        else:
            status = summary or ANALYSIS_PHASE.get(state['phase'], '准备分析')
            context = batch_context(counts)
        self.analysis_status.setText(status)
        self.analysis_meter.setRange(0, counts.get('total', 0))
        self.analysis_meter.setValue(counts.get('done', 0))
        self.analysis_context.setText(context)
        self.analysis_context.setVisible(bool(context))
        self.set_analysis_lanes(state)
        self.analysis_action.setText('继续分析' if paused else '暂停分析')
        self.analysis_held_action.hide()
        self.analysis_live = True
        self._sync_console()

    def set_analysis_lanes(self, state):
        lanes = sorted(state.get('lanes', ()), key=lambda lane: lane.get('lane', 0))
        active = {lane.get('lane', index): lane for index, lane in enumerate(lanes)}
        self.lane_panel.setVisible(bool(active))
        for index, (frame, chat, status, heading, mark) in enumerate(self.analysis_lanes):
            lane = active.get(index)
            frame.setVisible(lane is not None)
            if lane:
                phase, caption, glyph = lane_stage(lane)
                if heading.text() != caption:
                    heading.setText(caption)
                stamp = (glyph, theme_key())
                if mark.property('laneIcon') != list(stamp):
                    mark.setPixmap(icon(glyph, palette()['link']).pixmap(18, 18))
                    mark.setProperty('laneIcon', list(stamp))
                if frame.property('phase') != phase:
                    frame.setProperty('phase', phase)
                    frame.style().unpolish(frame)
                    frame.style().polish(frame)
                title = lane['title']
                detail = analysis_model_text(lane)
                if lane.get('inflight') is not None or lane.get('retry'):
                    detail += f" · {lane_caption(lane)}"
                if lane.get('route_total', 0) > 1:
                    detail += f" · 节点 {lane['route']}/{lane['route_total']}"
                last = lane.get('last_reply')
                if last and lane.get('phase') != 'received':
                    outcome = '收到回复' if last['success'] else '请求超时' if last.get('timed_out') else '请求失败'
                    detail += f" · 上次{outcome} {last['seconds']:.1f} 秒"
                if batch := lane_batch_caption(lane):
                    detail += f'\n{batch}'
                if chat.text() != title:
                    chat.setText(title)
                if status.text() != detail:
                    status.setText(detail)

    def held_batch_notes(self):
        return list(dict.fromkeys(row['error'] for row in self.track_rows
                                  if (row.get('error') or '').startswith('分析已挂起：')))

    def finish_analysis_progress(self, result):
        if result.get('coalesced'):
            return
        paused = hasattr(self.service, "analysis_paused") and self.service.analysis_paused()
        self.set_analysis_lanes({})
        counts = result.get('batch_progress') or {}
        if paused or result.get('analysis_wait') or counts.get('failed') or counts.get('held') or result.get('analysis_unconfigured'):
            phase, note, action = 'paused', '', '继续分析'
            if wait := result.get('analysis_wait'):
                phase, note, action = 'waiting', f"{wait['reason']} · {datetime_text(wait['until'])} 后自动重试", '暂停分析'
            elif counts.get('failed') and not paused:
                phase, action = 'failed', '重试分析'
                note = next(iter(result.get('errors', ())), '失败批次已保留，可继续重试。')
            elif result.get('analysis_unconfigured') and not paused:
                phase, action = 'unconfigured', '重试分析'
            elif counts.get('held') and not paused:
                phase, action = 'held', '继续挂起批次'
                reasons = self.held_batch_notes()
                note = ' '.join((*reasons, '普通刷新跳过挂起批次，点「继续挂起批次」恢复。'))
            self.analysis_status.setText(ANALYSIS_PHASE[phase])
            description = ' · '.join(filter(None, (batch_counts(counts), batch_context(counts), note)))
            self.analysis_context.setText(description)
            self.analysis_context.setVisible(bool(description))
            self.analysis_meter.setRange(0, max(1, counts.get('total', 0)))
            self.analysis_meter.setValue(counts.get('done', 0))
            self.analysis_action.setText(action)
            self.analysis_held_action.setVisible(bool(counts.get('held') and not paused and phase != 'held'))
            self.analysis_live = True
        else:
            self.analysis_live = False
        self._sync_console()
        if self._analysis_restart_requested:
            self._analysis_restart_requested = False
            if result.get('analysis_paused') and not paused:
                self._resume_analysis()

    def _resume_analysis(self):
        self.app.run("", lambda: self.app.analysis_call(self.service.resume_analysis), self.app.refreshed, "refresh")

    def _resume_held_batches(self, conversation=None):
        if conversation is None:
            resume = lambda: self.app.analysis_call(self.service.resume_analysis, include_held=True)
        else:
            resume = lambda: self.app.analysis_call(self.service.refresh, [conversation], force=False,
                                                    retry_now=True, include_held=True)
        self.app.run('', resume, self.app.refreshed, 'refresh')

    def toggle_analysis(self):
        if self.analysis_action.text() == '重试分析':
            self.refresh()
            return
        if self.analysis_action.text() == '继续挂起批次':
            self._resume_held_batches()
            return
        paused = not self.service.analysis_paused()
        self.service.set_analysis_paused(paused)
        if paused:
            self._analysis_restart_requested = False
            self.analysis_status.setText("正在暂停 · 等待当前请求返回")
            self.analysis_action.setText("继续分析")
        else:
            self.analysis_action.setText("暂停分析")
            if {'refresh', 'tracking'}.intersection(self.app.jobs):
                self._analysis_restart_requested = True
            else:
                self._resume_analysis()

    def reset(self):
        self.track_scope.mode.setCurrentIndex(0)
        self.archive_scope.mode.setCurrentIndex(0)
        self.refresh_panel.hide()
        self.analysis_live = False
        self.set_analysis_lanes({})
        self._analysis_restart_requested = False
        self.result.hide()
        self._loaded([])

    def reload(self):
        account = self.app.account_id()
        self.app.run("", self.service.tracks,
                     lambda rows: self._loaded(rows) if account == self.app.account_id() else None, "tracks")

    def _loaded(self, rows):
        self.track_rows = rows
        if hasattr(self.service, 'analysis_activity'):
            state = self.service.analysis_activity()
            if state.get('phase') == 'held' or (not self.analysis_live and
                    state.get('phase') in ('paused', 'waiting', 'failed', 'unconfigured')):
                self.finish_analysis_progress({'batch_progress': state.get('batch_progress'),
                                               'analysis_wait': state.get('wait'),
                                               'analysis_unconfigured': state['phase'] == 'unconfigured'})
        self._sync_console()
        self._render_tracks()

    def _render_tracks(self, *_):
        rows = self.track_rows
        empty_layout(self.tracks_layout)
        query = self.track_search.text().strip().casefold()
        wanted = self.track_filter.currentData()
        original_count = len(rows)
        matches = []
        for row in rows:
            status = ("paused" if row.get("paused") else "waiting"
                      if row.get("error") or row.get("analysis_waiting") else "active")
            if (not wanted or status == wanted) and query in str(row.get("title") or row["id"]).casefold():
                matches.append(row)
        rows = matches
        if not rows:
            frame, inner = card()
            inner.addWidget(label("没有符合条件的会话" if original_count else "还没有追踪任务", "muted"))
            self.tracks_layout.addWidget(frame)
        for row in rows:
            paused = row.get("paused")
            frame, inner = card(margins=(13, 10, 13, 10))
            headline = box(horizontal=True)
            headline.addWidget(label(row.get("title") or row["id"], "section", True), 1)
            headline.addWidget(label("已暂停" if paused else "追踪中", "badge" if paused else "badgeOk"))
            inner.addLayout(headline)
            state = [
                f"同步 {datetime_text(row.get('last_sync'))}", f"分析 {datetime_text(row.get('analyzed_at') or row.get('last_analyzed'))}",
                f"下次 {datetime_text(row.get('next_run')) if not paused else '已暂停'}",
            ]
            if row.get("analyzed_through"):
                state.insert(0, f"消息至 {datetime_text(row['analyzed_through'])}")
            inner.addWidget(label("     ·     ".join(state), "small", True))
            if row.get("error"):
                held = row['error'].startswith('分析已挂起：')
                problem = label(row["error"], 'muted' if held else 'error', True)
                problem.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                inner.addWidget(problem)
            elif row.get("analysis_waiting"):
                inner.addWidget(label(f"等待 AI 分析 · {row['analysis_waiting']} 批", "muted"))
            actions = box(horizontal=True)
            if row.get("root"):
                actions.addWidget(button("打开文件", lambda _, p=str(row["root"]): self.app.open_folder(p), "quiet", "folder"))
            actions.addStretch()
            if row.get('analysis_held') and not paused and not self.service.analysis_paused():
                actions.addWidget(button('继续挂起批次', lambda _, chat=row['id']: self._resume_held_batches(chat), 'quiet'))
            actions.addWidget(button("读取范围", lambda _, r=row: self._read_range(r), "quiet"))
            if paused:
                actions.addWidget(button("从现在恢复", lambda _, r=row: self._resume(r, True), "quiet"))
                actions.addWidget(button("恢复并补读", lambda _, r=row: self._resume(r, False), "primary"))
            else:
                actions.addWidget(button("暂停", lambda _, r=row: self._pause(r), "quiet"))
                actions.addWidget(button("刷新", lambda _, r=row: self.refresh([r["id"]]), "quiet", "refresh"))
            inner.addLayout(actions)
            self.tracks_layout.addWidget(frame)

    def _read_range(self, row):
        dialog = QDialog(self)
        dialog.setWindowTitle("设置追踪读取范围")
        dialog.resize(455, 205)
        outer = box(dialog, margins=(20, 18, 20, 18))
        outer.addWidget(label(row.get("title") or row["id"], "section", True))
        outer.addWidget(label("选择需要补读的时间范围。", "muted"))
        scope = Scope()
        outer.addWidget(scope)
        apply = button("开始补读", name="primary")
        apply.setEnabled(False)
        scope.mode.currentIndexChanged.connect(lambda _: apply.setEnabled(bool(scope.value())))
        apply.clicked.connect(dialog.accept)
        outer.addWidget(apply, alignment=Qt.AlignmentFlag.AlignRight)
        if dialog.exec() == QDialog.DialogCode.Accepted and scope.value():
            args = ([row["id"]], scope.value())
            self.app.run("更新追踪范围", lambda: self.app.analysis_call(self.service.start_tracking, *args),
                         self._tracking_started, "tracking")

    def _pause(self, row):
        self.app.run("暂停追踪", lambda: self.service.pause_tracking(row["id"]), lambda _: self.reload(), "tracking")

    def _resume(self, row, from_now):
        self.app.run("恢复追踪", lambda: self.app.analysis_call(self.service.resume_tracking, row["id"], from_now), self._tracking_started, "tracking")

    def _invalidate_recheck_estimate(self):
        self.recheck_estimate_note.hide()
        self.recheck_progress.emit('estimate', '范围或分析选项已更新。请重新估算复查用量。')

    def _estimate_recheck(self):
        if not self.app.connection.get('connected'):
            self.app.notice('请先连接微信账号。', True)
            self.recheck_progress.emit('estimate', '请先在「微信连接」连接账号，再回来估算。')
            return
        account, days = self.app.account_id(), self.recheck_range.currentData()
        options = self.service.analysis_options()

        def show(result):
            if (account != self.app.account_id() or days != self.recheck_range.currentData()
                    or options != self.service.analysis_options()):
                return
            scope = '上次未完成的复查（按整个待处理范围估计）' if result['resuming'] else self.recheck_range.currentText()
            text = (f'{scope} · {result["messages"]:,} 条消息 · 预计 {result["total_low"]:,}–'
                    f'{result["total_high"]:,} Token · 含检索、输出及当前复核设置')
            self.recheck_estimate_note.setText(text)
            self.recheck_estimate_note.show()
            if result['messages']:
                self.recheck_progress.emit('confirm', text)
            else:
                self.recheck_progress.emit('empty', '这个范围没有已分析的消息。可以换个范围重新估算。')

        def failed(message):
            self.recheck_progress.emit('estimate', f'估算未完成 · {message}。可重试。')

        if self.app.run('估算复查用量', lambda: self.service.estimate_recheck(days), show, 'recheck-estimate', failed):
            self.recheck_progress.emit('waiting', '正在估算。收到结果后，我会告诉你能不能继续。')

    def _recheck(self):
        if not self.app.connection.get('connected'):
            self.app.notice('请先连接微信账号。', True)
            self.recheck_progress.emit('estimate', '请先连接微信账号，再复查。')
            return
        days = self.recheck_range.currentData()

        def complete(result):
            self.app.refreshed(result)
            result = result or {}
            if result.get('errors') or result.get('analysis_wait') or result.get('analysis_paused'):
                self.recheck_progress.emit('result', '本轮复查已结束，仍有待处理步骤。请看数据页的分析状态。')
            else:
                self.recheck_progress.emit('result', '本轮复查已结束。请在数据页查看结果。')

        def failed(message):
            self.recheck_progress.emit('confirm', f'复查未完成 · {message}。可重试。')

        started = self.app.run('复查已分析消息', lambda: self.app.analysis_call(self.service.recheck, days),
                               complete, 'refresh', failed)
        if started:
            self.recheck_progress.emit('running', '复查已启动。当前同步和分析阶段会在数据页持续更新。')
        elif 'refresh' in self.app.jobs:
            self.recheck_progress.emit('confirm', '已有刷新或复查任务正在运行。等它结束后可再次点击。')

    def refresh(self, ids=None, *, finished=None, failed=None):
        def complete(result):
            self.app.refreshed(result)
            self.refresh_result.emit(result or {}, '')
            if finished:
                finished(result)

        def fail(error):
            self.refresh_result.emit({}, error or "刷新失败")
            if failed:
                failed(error)

        started = self.app.run("刷新追踪", lambda: self.app.analysis_call(self.service.refresh, ids, True),
                               complete, "refresh", fail)
        if started:
            self.refresh_submitted.emit()
        return started
