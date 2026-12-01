from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QImageReader, QPainter, QPixmap, QTextDocument
from PySide6.QtWidgets import QAbstractItemView, QDialog, QLineEdit, QListView, QScrollArea, QSplitter, QTextBrowser, QWidget

from gui.desktop_appearance import Mascot, palette, theme_key
from gui.desktop_stationery import SceneRibbon, StickerButton
from gui.desktop_style import icon
from gui.desktop_widgets import SessionDelegate, SessionsModel, avatar, box, button, card, datetime_text, empty_layout, html_text, label, scroll


CATEGORY = {"group": "群聊", "private": "私聊", "service": "订阅与服务"}


class ChatsPage(QSplitter):
    selection_edited = Signal()

    def __init__(self, app):
        super().__init__(Qt.Orientation.Horizontal)
        self.app = app
        self.service = app.service
        self.rows = []
        self.category = "all"
        self.active_tags, self.manual_selection, self.exclude_selection = set(), set(), set()
        self.tags_seeded = False
        self.tag_buttons = {}
        self.active_session = None
        self.rendered_session = None
        self.preview_rows = []
        self.avatar_cache = OrderedDict()
        self.preview_links = {}
        self.preview_is_older = False
        self.preview_reference = None
        self.preview_revision = 0
        self.setChildrenCollapsible(False)
        left, list_layout = card(margins=(12, 12, 12, 10), spacing=7)
        left.setMinimumWidth(331)
        head = box(horizontal=True)
        head.addWidget(label("会话列表", "section"))
        head.addStretch()
        reload_button = button("", self.reload, "quiet", "refresh")
        reload_button.setToolTip("重新读取会话列表")
        head.addWidget(reload_button)
        list_layout.addLayout(head)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索会话或标签")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._apply_filter)
        list_layout.addWidget(self.search)
        groups = box(horizontal=True, spacing=4)
        self.categories = {}
        for value, title in (("all", "全部"), ("group", "群聊"), ("private", "私聊"), ("service", "订阅与服务")):
            item = button(title, lambda _, c=value: self.set_category(c), "chip")
            item.setCheckable(True)
            item.setChecked(value == self.category)
            groups.addWidget(item)
            self.categories[value] = item
        groups.addStretch()
        list_layout.addLayout(groups)
        self.tags_view = QScrollArea()
        self.tags_view.setObjectName("tagStrip")
        self.tags_view.setWidgetResizable(True)
        self.tags_view.setFixedHeight(56)
        self.tags_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip = QWidget()
        self.tag_flow = box(strip, horizontal=True, margins=(0, 1, 0, 1), spacing=5)
        self.tags_view.setWidget(strip)
        self.tags_view.viewport().installEventFilter(self)
        list_layout.addWidget(self.tags_view)
        self.tags_view.hide()
        self.session_list = QListView()
        self.session_list.setUniformItemSizes(True)
        self.session_list.setMouseTracking(True)
        self.session_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.session_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.session_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.model = SessionsModel(self)
        self.delegate = SessionDelegate(self)
        self.avatar_timer = QTimer(self)
        self.avatar_timer.setSingleShot(True)
        self.avatar_timer.timeout.connect(self._load_visible_avatars)
        self.session_list.setModel(self.model)
        self.session_list.setItemDelegate(self.delegate)
        self.session_list.verticalScrollBar().valueChanged.connect(self._queue_avatars)
        self.session_list.viewport().installEventFilter(self)
        self.session_list.installEventFilter(self)
        self.session_list.selectionModel().currentChanged.connect(self._current_changed)
        list_layout.addWidget(self.session_list, 1)
        self.no_sessions = label("连接微信后加载会话。", "muted", True)
        self.no_sessions.setAlignment(Qt.AlignmentFlag.AlignCenter)
        list_layout.addWidget(self.no_sessions, 1)
        self.no_sessions.hide()
        lower = box(horizontal=True, spacing=4)
        self.selection_count = label("已选 0 个", "small")
        lower.addWidget(self.selection_count, 1)
        lower.addWidget(button("标签管理", self._manage_tags, "quiet"))
        list_layout.addLayout(lower)
        controls = box(horizontal=True, spacing=4)
        controls.addWidget(button("选中当前结果", self._select_visible, "compactAction"))
        controls.addWidget(button("清空所选", self._clear_selected, "compactAction"))
        controls.addWidget(button("打包为标签", self._add_tag, "compactAccent"))
        list_layout.addLayout(controls)

        right, layout = card(margins=(14, 13, 14, 12), spacing=9)
        toolbar = SceneRibbon("chat")
        header = box(toolbar, horizontal=True, margins=(11, 3, 8, 9), spacing=8)
        self.avatar_label = label()
        self.avatar_label.setFixedSize(35, 35)
        self.avatar_label.hide()
        header.addWidget(self.avatar_label)
        names = box(spacing=2)
        self.chat_title = label("消息预览", "section")
        self.chat_subtitle = label("选择左侧会话", "small")
        names.addWidget(self.chat_title)
        names.addWidget(self.chat_subtitle)
        header.addLayout(names, 1)
        self.mascot = Mascot("chat", height=79 if theme_key() == "miku" else 58)
        header.addWidget(self.mascot, alignment=Qt.AlignmentFlag.AlignBottom)
        self.track_button = StickerButton("追踪会话", lambda: self._go_data(0), "track")
        self.archive_button = button("导出", lambda: self._go_data(1), "quiet", "data")
        header.addWidget(self.track_button)
        header.addWidget(self.archive_button)
        layout.addWidget(toolbar)
        paging = box(horizontal=True, spacing=4)
        paging.addStretch()
        self.more = button("加载更早消息", self.load_older, "quiet")
        self.latest = button("回到最新", self.load_latest, "quiet")
        self.more.hide()
        self.latest.hide()
        paging.addWidget(self.more)
        paging.addWidget(self.latest)
        paging.addStretch()
        layout.addLayout(paging)
        self.messages = QTextBrowser()
        self.messages.setOpenLinks(False)
        self.messages.anchorClicked.connect(self._open_preview_link)
        self.messages.document().setDocumentMargin(12)
        layout.addWidget(self.messages, 1)
        empty, copy = card("intro", margins=(15, 12, 15, 12), spacing=5)
        copy.addWidget(label("先连接你的微信", "large"))
        copy.addWidget(label("会话、消息和附件在本机读取。设置好数据库连接后，可以先浏览几条消息确认账号。", "muted", True))
        copy.addWidget(button("打开连接设置", self.app.show_connection, "primary", "link"), alignment=Qt.AlignmentFlag.AlignLeft)
        self.chat_empty = empty
        layout.addWidget(empty, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addStretch()
        self.addWidget(left)
        self.addWidget(right)
        self.setStretchFactor(0, 0)
        self.setStretchFactor(1, 1)
        self.setSizes([365, 660])
        self.clear_preview()

    def reset(self):
        self.tags_seeded = False
        self.active_tags.clear()
        self.manual_selection.clear()
        self.exclude_selection.clear()
        self.tags_view.hide()
        self.rows = []
        self.model.selected.clear()
        self.avatar_cache.clear()
        self.delegate.images.clear()
        self.preview_rows = []
        self.active_session = None
        self.rendered_session = None
        self._apply_filter()
        self.clear_preview()

    def clear_preview(self):
        connected = self.app.connection.get("connected", False)
        self.no_sessions.setText("连接微信后加载会话。" if not connected else "没有符合条件的会话。")
        self.session_list.setVisible(bool(self.model.rows))
        self.no_sessions.setVisible(not self.model.rows)
        self.chat_empty.setVisible(not connected)
        self.avatar_label.hide()
        self.messages.setVisible(connected)
        self.track_button.setEnabled(False)
        self.archive_button.setEnabled(False)
        self.chat_title.setText("消息预览")
        self.chat_subtitle.setText("选择左侧会话")
        self.messages.clear()
        self.more.hide()
        self.latest.hide()
        self.preview_is_older = False
        self.preview_reference = None
        self.preview_revision += 1

    def selected_sessions(self):
        order = {row["id"]: n for n, row in enumerate(self.rows)}
        return sorted(self.model.selected, key=lambda session: order.get(session, len(order)))

    def eventFilter(self, source, event):
        if source is self.tags_view.viewport() and event.type() == QEvent.Type.Wheel:
            bar = self.tags_view.horizontalScrollBar()
            delta = event.pixelDelta()
            shift = delta.x() or delta.y() or event.angleDelta().x() or event.angleDelta().y()
            if bar.maximum() and shift:
                bar.setValue(bar.value() - shift)
                return True
        if hasattr(self, "session_list"):
            if source is self.session_list.viewport() and event.type() == QEvent.Type.MouseButtonRelease:
                position = event.position().toPoint()
                index = self.session_list.indexAt(position)
                if event.button() == Qt.MouseButton.LeftButton and index.isValid():
                    rect = self.session_list.visualRect(index)
                    if 4 <= position.x() - rect.x() <= 29:
                        self._toggle_session(index.data(Qt.ItemDataRole.UserRole)["id"])
                        self._selection_changed()
                        return True
            if source is self.session_list and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Space:
                index = self.session_list.currentIndex()
                if index.isValid():
                    self._toggle_session(index.data(Qt.ItemDataRole.UserRole)["id"])
                    self._selection_changed()
                    return True
        return super().eventFilter(source, event)

    def _rebuild_tags(self):
        empty_layout(self.tag_flow)
        self.tag_buttons.clear()
        tags = sorted({tag for row in self.rows for tag in self._tags(row)}, key=str.casefold)
        self.active_tags.intersection_update(tags)
        for tag in tags:
            item = button(tag, lambda _, value=tag: self._select_tag(value), "chip")
            item.setCheckable(True)
            item.setChecked(tag in self.active_tags)
            self.tag_flow.addWidget(item)
            self.tag_buttons[tag] = item
        self.tag_flow.addStretch()
        self.tags_view.setVisible(bool(tags))

    def _manage_tags(self):
        if not hasattr(self.service, "set_tag"):
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("标签管理")
        dialog.resize(460, 360)
        root = box(dialog, margins=(20, 18, 20, 18))
        root.addWidget(label("会话标签", "large"))
        root.addWidget(label("可按标签勾选会话，或从当前勾选的会话中移除标签。", "muted", True))
        content = QWidget()
        rows = box(content, spacing=6)
        for tag in self.tag_buttons:
            count = sum(tag in self._tags(row) for row in self.rows)
            line = box(horizontal=True)
            line.addWidget(label(f"{tag}  ·  {count} 个"), 1)
            select = button("切换勾选", lambda _, value=tag: (self._select_tag(value), dialog.accept()), "quiet")
            remove = button("从所选移除", lambda _, value=tag: (self._remove_tag(value), dialog.accept()), "quiet")
            remove.setEnabled(bool(self.model.selected))
            line.addWidget(select)
            line.addWidget(remove)
            rows.addLayout(line)
        if not self.tag_buttons:
            rows.addWidget(label("还没有标签", "muted"))
        rows.addStretch()
        root.addWidget(scroll(content), 1)
        root.addWidget(button("关闭", dialog.accept, "quiet"))

    @staticmethod
    def _tags(row):
        tags = row.get("tags") or []
        return [tags] if isinstance(tags, str) else list(tags)

    def _sync_selection(self):
        from_tags = {row["id"] for row in self.rows if self.active_tags.intersection(self._tags(row))}
        self.model.selected = self.manual_selection | (from_tags - self.exclude_selection)
        self.model.refresh_selection()
        self._selection_changed()

    def _toggle_session(self, session_id):
        if session_id in self.model.selected:
            self.manual_selection.discard(session_id)
            self.exclude_selection.add(session_id)
        else:
            self.manual_selection.add(session_id)
            self.exclude_selection.discard(session_id)
        self._sync_selection()
        self.selection_edited.emit()

    def _select_tag(self, tag):
        if tag in self.active_tags:
            self.active_tags.remove(tag)
        else:
            self.active_tags.add(tag)
            self.exclude_selection.difference_update(row["id"] for row in self.rows if tag in self._tags(row))
        self.tag_buttons[tag].setChecked(tag in self.active_tags)
        self._sync_selection()
        self.selection_edited.emit()
        if hasattr(self.service, 'save_active_tags'):
            self.service.save_active_tags(self.active_tags)

    def _remove_tag(self, tag):
        ids = self.selected_sessions()
        if ids:
            self.app.run("移除标签", lambda: self.service.set_tag(ids, tag, True), lambda _: self.reload())

    def _add_tag(self):
        ids = self.selected_sessions()
        if not ids:
            self.app.notice("先选择需要打标签的会话。", True)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("添加会话标签")
        dialog.resize(350, 160)
        layout = box(dialog, margins=(16, 15, 16, 15))
        layout.addWidget(label(f"为 {len(ids)} 个会话添加标签", "section"))
        input_ = QLineEdit()
        input_.setPlaceholderText("例如：课程项目")
        layout.addWidget(input_)
        save = button("添加标签", dialog.accept, "primary")
        save.setEnabled(False)
        input_.textChanged.connect(lambda value: save.setEnabled(bool(value.strip())))
        layout.addWidget(save, alignment=Qt.AlignmentFlag.AlignRight)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            tag = input_.text().strip()
            self.app.run("添加标签", lambda: self.service.set_tag(ids, tag), lambda _: self.reload())

    def _select_visible(self):
        self.manual_selection.update(row["id"] for row in self.model.rows)
        self._sync_selection()
        self.selection_edited.emit()

    def _clear_selected(self):
        self.active_tags.clear()
        self.manual_selection.clear()
        self.exclude_selection.clear()
        for item in self.tag_buttons.values():
            item.setChecked(False)
        self._sync_selection()
        self.selection_edited.emit()
        if hasattr(self.service, 'save_active_tags'):
            self.service.save_active_tags(())

    def _selection_changed(self):
        self.selection_count.setText(f"已选 {len(self.model.selected)} 个")
        if hasattr(self.app, "data_page"):
            self.app.data_page.selection_changed()

    def set_category(self, value):
        self.category = value
        for key, item in self.categories.items():
            item.setChecked(key == value)
        self._apply_filter()

    def reload(self):
        if not self.app.connection.get("connected"):
            self._apply_filter()
            return
        account = self.app.account_id()
        self.app.run("", self.service.sessions, lambda rows: self._load_sessions(account, rows), "sessions")

    def _load_sessions(self, account, rows):
        if account != self.app.account_id():
            return
        self.rows = rows
        if not self.tags_seeded:
            self.tags_seeded = True
            if hasattr(self.service, 'active_tags'):
                self.active_tags.update(self.service.active_tags())
        valid = {row["id"] for row in self.rows}
        self.manual_selection.intersection_update(valid)
        self._rebuild_tags()
        self._sync_selection()
        for row in rows:
            cached = self.avatar_cache.get(row["id"])
            if cached and not row.get("avatar"):
                row["avatar"] = cached
            if row['id'] == self.active_session:
                self._update_chat_heading(row)
        self._apply_filter()
        if not self.active_session and self.model.rows:
            self.session_list.setCurrentIndex(self.model.index(0))

    def _apply_filter(self):
        if not hasattr(self, "model"):
            return
        query = self.search.text().casefold().strip()
        rows = []
        for session in self.rows:
            category = session.get("category", "private")
            if (self.category == "all" and category == "service") or (self.category != "all" and category != self.category):
                continue
            tags = session.get("tags") or []
            if isinstance(tags, str):
                tags = [tags]
            searchable = " ".join(str(part or "") for part in (session.get("title"), session["id"], *tags))
            if not query or all(word in searchable.casefold() for word in query.split()):
                rows.append(session)
        scroll_position = self.session_list.verticalScrollBar().value()
        selection_model = self.session_list.selectionModel()
        selection_model.blockSignals(True)
        self.model.set_rows(rows)
        current = next((n for n, row in enumerate(rows) if row["id"] == self.active_session), None)
        if current is not None:
            self.session_list.setCurrentIndex(self.model.index(current))
            self.session_list.verticalScrollBar().setValue(scroll_position)
        selection_model.blockSignals(False)
        self.session_list.setVisible(bool(rows))
        self.no_sessions.setText("没有符合条件的会话。" if self.app.connection.get("connected") else "连接微信后加载会话。")
        self.no_sessions.setVisible(not rows)
        self._selection_changed()
        self._queue_avatars()

    def _queue_avatars(self):
        if hasattr(self.service, "avatar") and not self.app.closing:
            self.avatar_timer.start(180)

    def _cache_avatar(self, row, data):
        session_id = row["id"]
        if data:
            row["avatar"] = data
        self.avatar_cache[session_id] = data or b""
        self.avatar_cache.move_to_end(session_id)
        while len(self.avatar_cache) > 48:
            old, _ = self.avatar_cache.popitem(last=False)
            dropped = next((item for item in self.rows if item["id"] == old), {})
            if isinstance(dropped.get("avatar"), (bytes, bytearray)):
                dropped.pop("avatar", None)

    def _load_visible_avatars(self):
        if not self.session_list.isVisible() or not self.app.connection.get("connected"):
            return
        top = self.session_list.indexAt(QPoint(10, 2))
        if not top.isValid():
            return
        start = top.row()
        count = self.session_list.viewport().height() // 62 + 2
        rows = [item for item in self.model.rows[start:start + count]
                if item["id"] not in self.avatar_cache and not item.get("avatar")]
        if not rows:
            return
        account = self.app.account_id()
        ids = [row["id"] for row in rows[:12]]

        def done(images):
            if self.app.account_id() != account:
                return
            session_rows = {row["id"]: row for row in self.rows}
            for session_id, data in images:
                if session_id not in session_rows:
                    continue
                row = session_rows[session_id]
                self._cache_avatar(row, data)
                if data and session_id == self.active_session:
                    self._paint_chat_avatar(row, data)
            self.session_list.viewport().update()

        self.app.run("", lambda: [(session_id, self.service.avatar(session_id)) for session_id in ids],
                     done, "avatars")

    def _current_changed(self, current, previous):
        if not current.isValid():
            return
        row = current.data(Qt.ItemDataRole.UserRole)
        self.active_session = row["id"]
        self._update_chat_heading(row)
        self.chat_empty.hide()
        self.track_button.setEnabled(True)
        self.archive_button.setEnabled(True)
        self.messages.setVisible(True)
        self.messages.setPlainText("正在读取消息…")
        self.more.hide()
        self.latest.hide()
        self.preview_is_older = False
        self._request_preview(row["id"])

    def _update_chat_heading(self, row):
        self.chat_title.setText(row.get("title") or row["id"])
        tags = row.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        caption = [CATEGORY.get(row.get("category"), "会话")]
        if row.get("pinned"):
            caption.append("置顶")
        caption.extend(str(tag) for tag in tags)
        self.chat_subtitle.setText("  ·  ".join(caption))
        self._paint_chat_avatar(row)

    def _paint_chat_avatar(self, row, image_data=None):
        source = image_data or row.get("avatar")
        image = None
        if isinstance(source, str):
            image = QImage(source)
        elif isinstance(source, (bytes, bytearray)):
            image = QImage.fromData(bytes(source))
        pix = QPixmap(70, 70)
        pix.setDevicePixelRatio(2)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        avatar(painter, QRectF(0, 0, 35, 35), row.get("category"), image)
        painter.end()
        self.avatar_label.setPixmap(pix)
        self.avatar_label.show()

    def _request_preview(self, session_id, before=None, *, live=False):
        account = self.app.account_id()
        if not live:
            self.preview_revision += 1
            self.preview_reference = None
        revision = self.preview_revision
        need_avatar = not live and before is None and hasattr(self.service, "avatar") and session_id not in self.avatar_cache

        def read():
            rows = self.service.preview(session_id, 50, before)
            data = self.service.avatar(session_id) if need_avatar else None
            return rows, data

        def done(result):
            if (account != self.app.account_id() or self.active_session != session_id
                    or revision != self.preview_revision):
                return
            rows, data = result
            if need_avatar:
                row = next((r for r in self.rows if r["id"] == session_id), None)
                if row:
                    self._cache_avatar(row, data)
                    if data:
                        self._paint_chat_avatar(row, data)
                        self.session_list.viewport().update()
            if live:
                scrollbar = self.messages.verticalScrollBar()
                if self.preview_is_older or scrollbar.maximum() - scrollbar.value() > 16 or rows == self.preview_rows:
                    return
            self._render_preview(rows, before, session_id)

        def failed(description):
            if (not live and revision == self.preview_revision and self.app.account_id() == account
                    and self.active_session == session_id):
                self.messages.setPlainText(f"无法读取这个会话\n\n{description}")
        self.app.run("", read, done, "preview", failed)

    def open_session(self, session_id):
        if not session_id:
            return False
        row = next((item for item in self.rows if item['id'] == session_id), None)
        if not row:
            return False
        index = next((i for i, item in enumerate(self.model.rows) if item['id'] == session_id), None)
        if index is None:
            self.search.clear()
            self.set_category('service' if row.get('category') == 'service' else 'all')
            index = next((i for i, item in enumerate(self.model.rows) if item['id'] == session_id), None)
        if index is None:
            return False
        target = self.model.index(index)
        self.session_list.setCurrentIndex(target)
        self.session_list.scrollTo(target)
        return True

    def open_reference(self, source):
        """Show the cited message and nearby messages in the regular conversation page."""
        identifier, session = source.get('id'), source.get('session_id')
        if not identifier or not session:
            self.app.notice('原消息位置不可用。', True)
            return
        account = self.app.account_id()
        connected = bool(self.app.connection.get('connected'))
        if not self.open_session(session):
            self.active_session = session
            self.chat_title.setText(source.get('title') or '消息引用')
            self.chat_subtitle.setText('消息引用')
            self.chat_empty.hide()
            self.messages.show()
        self.preview_revision += 1
        revision = self.preview_revision
        self.preview_is_older = True
        self.preview_reference = None
        self.messages.setPlainText('正在定位原消息…')
        self.more.hide()
        self.latest.hide()

        def read():
            workspace = getattr(self.service, 'workspace', None)
            version = source.get('version')
            if version is not None and workspace is not None:
                exact = workspace.message(account, identifier, version)
                if exact and exact.get('wxid') == session:
                    rows = workspace.context(account, identifier, limit=8)
                    if not any(row.get('id') == identifier for row in rows):
                        rows.append(exact)
                    return [exact if row.get('id') == identifier else row for row in rows], identifier
            cursor = source.get('cursor')
            if connected and isinstance(cursor, (tuple, list)) and len(cursor) == 4:
                rows = self.service.preview(session, 50, int(cursor[0]) + 1)
                match = next((row for row in rows if tuple(row.get('cursor') or ()) == tuple(cursor)), None)
                if match:
                    return rows, match['id']
            return [], None

        def still_selected():
            return (revision == self.preview_revision and account == self.app.account_id()
                    and self.active_session == session)

        def done(result):
            if not still_selected():
                return
            rows, target = result
            if target is None:
                self.messages.setPlainText('本机已无法定位这条原消息，可回右栏查看当时的摘录。')
                self.latest.setVisible(connected)
                return
            self.preview_rows = rows
            self.rendered_session = session
            self.preview_reference = target
            self._paint_messages()
            self.messages.scrollToAnchor('assistant-reference')
            self.latest.setVisible(connected)

        def failed(error):
            if still_selected():
                self.messages.setPlainText(f'无法定位这条原消息 · {error}')
                self.latest.setVisible(connected)

        self.app.run('', read, done, 'assistant-evidence', failed)

    def _go_data(self, tab):
        if self.active_session and self.active_session not in self.model.selected:
            if tab == 0 or not self.model.selected:
                self._toggle_session(self.active_session)
        self.app.show_page(1)
        self.app.data_page.show_tab(tab)

    def load_latest(self):
        if self.active_session:
            self._request_preview(self.active_session)

    def load_older(self):
        if not self.preview_rows or not self.active_session:
            return
        first = self.preview_rows[0]
        before = first.get("cursor") or first.get("timestamp") or first.get("sent_at")
        if before:
            self._request_preview(self.active_session, before)

    def refresh_theme(self):
        self.mascot.setFixedHeight(79 if theme_key() == "miku" else 58)
        self.mascot.refresh()
        self.session_list.viewport().update()
        if self.rendered_session:
            bar = self.messages.verticalScrollBar()
            position = bar.value()
            self._paint_messages()
            bar.setValue(position)

    def _render_preview(self, rows, before, session_id):
        ordered = sorted(rows or [], key=lambda row: row.get("cursor") or (row.get("timestamp") or row.get("sent_at") or 0, 0, 0, str(row.get("id") or "")))
        if before is None or session_id != self.rendered_session:
            self.preview_rows = ordered
            self.preview_is_older = False
        else:
            existing = {row.get("id") for row in self.preview_rows if row.get("id")}
            self.preview_rows = [row for row in ordered if not row.get("id") or row["id"] not in existing] + self.preview_rows
            self.preview_rows = self.preview_rows[:200]
            self.preview_is_older = True
        self.rendered_session = session_id
        self.more.setVisible(len(ordered) >= 50)
        self.latest.setVisible(self.preview_is_older)
        scrollbar = self.messages.verticalScrollBar()
        previous_bottom = scrollbar.maximum() - scrollbar.value()
        self._paint_messages()
        if before is None:
            scrollbar.setValue(scrollbar.maximum())
        else:
            scrollbar.setValue(max(0, scrollbar.maximum() - previous_bottom))

    def _paint_messages(self):
        theme = palette()
        self.preview_links.clear()
        document = QTextDocument(self.messages)
        document.setDocumentMargin(12)
        document.setDefaultFont(self.messages.font())
        markup = [f'<html><body style="background-color:{theme["panel"]};color:{theme["text"]}">']
        previous_day = ""
        for n, message in enumerate(self.preview_rows):
            timestamp = message.get("timestamp") or message.get("sent_at")
            formatted = datetime_text(timestamp)
            day, _, stamp = formatted.partition(" ")
            owner = message.get("role") == "self"
            align = "right" if owner else "left"
            if day != previous_day:
                markup.append(f'<p align="center" style="margin-top:14px;margin-bottom:18px;color:{theme["muted"]};font-size:10px">{day}</p>')
                previous_day = day
            sender = html_text(message.get("sender") or ("我" if owner else "微信消息"))
            focused = self.preview_reference is not None and message.get('id') == self.preview_reference
            anchor = '<a name="assistant-reference"></a>' if focused else ''
            source_tag = ' &nbsp;· 引用原文' if focused else ''
            markup.append(f'<p align="{align}" style="margin-top:9px;margin-bottom:3px;color:{theme["link"]}">{anchor}<b>{sender}</b><span style="color:{theme["muted"]};font-size:10px"> &nbsp;{stamp}{source_tag}</span></p>')
            text = html_text(message.get("text")).replace("  ", " &nbsp;")
            content = []
            if text:
                content.append(text)
            image = message.get("image")
            if isinstance(image, str) and Path(image).is_file():
                reader = QImageReader(image)
                size = reader.size()
                if size.width() > 128 or size.height() > 128:
                    size.scale(QSize(128, 128), Qt.AspectRatioMode.KeepAspectRatio)
                    reader.setScaledSize(size)
                thumbnail = reader.read()
                if not thumbnail.isNull():
                    url = QUrl(f"preview-image:{n}")
                    document.addResource(QTextDocument.ResourceType.ImageResource, url, thumbnail)
                    content.append(f'<img src="preview-image:{n}" width="{thumbnail.width()}" height="{thumbnail.height()}">')
            attachments = message.get("attachments") or message.get("attachment") or []
            if isinstance(attachments, (str, dict)):
                attachments = [attachments]
            for a, attachment in enumerate(attachments):
                if isinstance(attachment, str):
                    attachment = {"name": attachment}
                source = attachment.get("path") or attachment.get("source_path") or attachment.get("original_path")
                name = html_text(attachment.get("name") or attachment.get("filename") or "微信附件")
                if source and Path(source).is_file():
                    key = f"attachment:{n}:{a}"
                    self.preview_links[key] = source
                    content.append(f'<a style="color:{theme["link"]}" href="{key}">打开附件 · {name}</a>')
                else:
                    content.append(f'<span style="color:{theme["muted"]}">附件 · {name}</span>')
            if content:
                fill = theme["wash"] if owner else theme["paper"]
                edge = theme["line"]
                copy = "<br>".join(content)
                markup.append(f'<table align="{align}" cellpadding="8" cellspacing="0" style="margin-bottom:8px"><tr><td style="background-color:{fill};border:1px solid {edge};color:{theme["text"]}">{copy}</td></tr></table>')
        if not self.preview_rows:
            markup.append(f'<p align="center" style="margin-top:28px;color:{theme["muted"]}">这个会话暂无可读取的消息。</p>')
        markup.append("</body></html>")
        document.setHtml("".join(markup))
        self.messages.setDocument(document)

    def _open_preview_link(self, link):
        path = self.preview_links.get(link.toString())
        if path and Path(path).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
