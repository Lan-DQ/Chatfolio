"""Host-owned Qt view for the Chatfolio group assistant."""

import json
from datetime import date
from html import escape
from importlib.resources import files
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import QLineEdit, QTextBrowser, QWidget

from gui.desktop_motion import Dropdown
from gui.desktop_widgets import box, button, label
from workspace_plugins import HOST_PAGES


def bundled_assistant():
    try:
        from chatfolio_assistant.engine import AssistantEngine
    except ModuleNotFoundError as error:
        if error.name == 'chatfolio_assistant':
            return None
        raise
    manifest = files('chatfolio_assistant').joinpath('wxp-plugin.json').read_text(encoding='utf-8')
    return json.loads(manifest), AssistantEngine


def _text(value):
    return escape(str(value or '')).replace('\n', '<br>')


class AssistantPanel(QWidget):
    def __init__(self, window, engine):
        super().__init__()
        self.host = window
        self.engine = engine
        self.turns = []
        self.last_session = None
        self._request = None
        self._cancel = None
        self._disposed = False

        layout = box(self, spacing=8)
        self.transcript = QTextBrowser()
        self.transcript.setAccessibleName('群聊助手对话')
        self.transcript.setOpenLinks(False)
        self.transcript.anchorClicked.connect(self._open_link)
        self.transcript.document().setDocumentMargin(11)
        layout.addWidget(self.transcript, 1)

        options = box(horizontal=True, spacing=6)
        self.days = Dropdown()
        self.days.setAccessibleName('查询范围')
        for days in (7, 14, 30, 90):
            self.days.addItem(f'近 {days} 天', days)
        self.days.setCurrentIndex(1)
        options.addWidget(self.days)
        options.addStretch()
        options.addWidget(button('新对话', self.reset_context, 'quiet'))
        layout.addLayout(options)

        self.prompt = QLineEdit()
        self.prompt.setMaxLength(2000)
        self.prompt.setAccessibleName('发给群聊助手的问题')
        self.prompt.setPlaceholderText('比如，最近群里有哪些要交的？')
        self.prompt.returnPressed.connect(self.send)
        layout.addWidget(self.prompt)

        controls = box(horizontal=True, spacing=6)
        self.status = label('', 'muted', True)
        controls.addWidget(self.status, 1)
        self.stop = button('停一下', self._stop, 'quiet')
        self.stop.hide()
        controls.addWidget(self.stop)
        self.send_button = button('发送', self.send, 'primary')
        controls.addWidget(self.send_button)
        layout.addLayout(controls)
        self.setFocusProxy(self.prompt)

        window.dispatch.assistant_progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        window.dispatch.account_changed.connect(self.reset_context)
        self._paint()

    def dispose(self):
        self._disposed = True
        if self._cancel is not None:
            self._cancel.set()
        self._request = None

    def reset_context(self):
        if self._cancel is not None:
            self._cancel.set()
        self._request = None
        self._cancel = None
        self.turns.clear()
        self.last_session = None
        self.prompt.clear()
        self._set_busy(False)
        self.status.clear()
        self._paint()

    def _set_busy(self, busy):
        self.send_button.setEnabled(not busy)
        self.stop.setVisible(busy)

    def _stop(self):
        if self._cancel is not None:
            self._cancel.set()
        self.status.setText('正在停止…')
        self.stop.setEnabled(False)

    def _progress(self, request, message):
        if request is self._request and self._cancel is not None and not self._cancel.is_set():
            self.status.setText(message)

    def _history(self):
        return tuple(item for turn in self.turns[-4:] if turn.get('answer')
                     for item in ({'role': 'user', 'content': turn['prompt'], 'session_id': turn.get('session_id')},
                                  {'role': 'assistant', 'content': turn['answer'], 'session_id': turn.get('session_id')}))

    def _active_group(self):
        active = self.host.chats.active_session
        return next((item['id'] for item in self.host.chats.rows
                     if item['id'] == active and item.get('category') == 'group'), self.last_session)

    def send(self):
        prompt = self.prompt.text().strip()
        if prompt and self._ask(prompt, self._active_group()):
            self.prompt.clear()

    def _ask(self, prompt, session_id=None):
        if 'chat-assistant' in self.host.jobs:
            self.status.setText('上一项仍在处理，稍后再试。')
            return False
        history = self._history()
        turn = {'prompt': prompt}
        self.turns.append(turn)
        self._paint()

        account = self.host.account_id()
        request, cancel = object(), Event()
        self._request, self._cancel = request, cancel
        self.status.setText('正在准备…')
        self.stop.setEnabled(True)
        self._set_busy(True)
        days = self.days.currentData()
        export_folder = self.host.data_page.archive_folder.text().strip() or None
        engine = self.engine
        signal = self.host.dispatch.assistant_progress

        def work():
            return engine.ask(prompt, session_id=session_id, days=days, history=history,
                              progress=lambda message: signal.emit(request, str(message)), cancelled=cancel.is_set,
                              export_folder=export_folder)

        def finish(result):
            if cancel.is_set():
                if request is self._request:
                    self._set_busy(False)
                    self.status.setText('已停止。')
                return
            if request is not self._request or account != self.host.account_id():
                return
            self._cancel = None
            self._set_busy(False)
            self.status.clear()
            turn.update(result or {'answer': '没有返回结果，可以再试一次。'})
            action = turn.get('action') or {}
            groups = {item.get('session_id') for item in turn.get('sources', ()) if item.get('session_id')}
            self.last_session = (turn.get('session_id') or action.get('session_id')
                                 or (next(iter(groups)) if len(groups) == 1 else session_id))
            turn['session_id'] = self.last_session
            self._apply_action(action, turn, account)
            self._paint()

        started = self.host.run('', work, finish, 'chat-assistant',
                                  lambda error: finish({'answer': f'这次没有完成 · {error}'}))
        if not started:
            self.turns.pop()
            self._set_busy(False)
            self._paint()
        return started

    def _apply_action(self, action, turn, account):
        kind = action.get('kind')
        if kind == 'open_page':
            page = action.get('page')
            if page in HOST_PAGES:
                self.host.show_page(HOST_PAGES.index(page))
            elif page in ('pending', 'history'):
                self.host.show_page(2)
                self.host.calendar._show(1 if page == 'pending' else 2)
        elif kind == 'open_chat':
            self.host.show_page(0)
            if not self.host.chats.open_session(action.get('session_id')):
                turn['note'] = '当前会话列表没有这个群。'
        elif kind == 'open_date':
            try:
                day = date.fromisoformat(action.get('date', ''))
            except (TypeError, ValueError):
                return
            self.host.show_page(2)
            self.host.calendar._show(0, load=False)
            self.host.calendar.select_day(day)
            self.host.calendar.reload()
        elif kind == 'refresh':
            sessions = action.get('session_ids') or ([action['session_id']] if action.get('session_id') else [])
            if sessions:
                self._refresh(sessions, turn, account)
        elif kind in ('merge_pending', 'undo_pending'):
            self.host.calendar.reload()

    def _refresh(self, sessions, turn, account):
        if not self.host.connection.get('connected'):
            turn['note'] = '请先连接微信，再发起刷新。'
            return
        self.host.show_page(1)
        self.host.data_page.show_tab(0)
        if 'refresh' in self.host.jobs:
            turn['note'] = '已有刷新任务在运行，数据页可以查看进度。'
            return
        def done(result):
            if self._disposed or account != self.host.account_id() or not any(item is turn for item in self.turns):
                return
            result = result or {}
            if result.get('errors'):
                turn['note'] = '刷新结束，部分步骤失败。详情见数据页。'
            elif result.get('analysis_wait') or result.get('analysis_paused'):
                turn['note'] = '同步已结束，分析会按数据页的状态继续。'
            elif result.get('synced'):
                turn['note'] = f"刷新完成，已同步 {result['synced']} 个会话。"
            else:
                turn['note'] = '刷新任务已结束，本次没有新增内容。'
            self._paint()

        def failed(error):
            if not self._disposed and account == self.host.account_id() and any(item is turn for item in self.turns):
                turn['note'] = f'刷新未完成 · {error}'
                self._paint()

        if self.host.data_page.refresh(sessions, finished=done, failed=failed):
            turn['note'] = '正在刷新，实时进度见数据页。'

    def _paint(self):
        if not self.turns:
            self.transcript.setHtml('<p>可以问群里的通知、日程，也可以请我刷新某个群。发送后会使用你配置的 AI。</p>')
            return
        parts = []
        for index, turn in enumerate(self.turns):
            parts.append(f'<p><b>你</b><br>{_text(turn["prompt"])}</p>')
            if 'answer' not in turn:
                continue
            parts.append(f'<p><b>助手</b><br>{_text(turn["answer"])}</p>')
            if turn.get('coverage'):
                parts.append(f'<p>{_text(turn["coverage"])}</p>')
            for number, item in enumerate(turn.get('sources', ())):
                title = ' · '.join(str(value) for value in (item.get('title'), item.get('time')) if value)
                parts.append(f'<p><a href="assistant:source:{index}:{number}">[{number + 1}] 查看原文 · {_text(title)}</a>'
                             f'<br>{_text(item.get("text"))}</p>')
            for number, item in enumerate(turn.get('choices', ())):
                parts.append(f'<p><a href="assistant:choice:{index}:{number}">{_text(item["title"])}</a></p>')
            action = turn.get('action') or {}
            if action.get('path') and action.get('kind') == 'export':
                parts.append(f'<p><a href="assistant:folder:{index}">打开导出目录</a></p>')
            if action.get('undo_id'):
                parts.append(f'<p><a href="assistant:undo:{index}">撤销合并</a></p>')
            if turn.get('note'):
                parts.append(f'<p>{_text(turn["note"])}</p>')
        self.transcript.setHtml(''.join(parts))
        self.transcript.verticalScrollBar().setValue(self.transcript.verticalScrollBar().maximum())

    def _open_link(self, url: QUrl):
        parts = url.toString().split(':')
        if len(parts) not in (3, 4) or parts[0] != 'assistant' or not all(n.isdecimal() for n in parts[2:]):
            return
        index = int(parts[2])
        if index >= len(self.turns):
            return
        turn = self.turns[index]
        kind = parts[1]
        if kind in ('source', 'choice') and len(parts) == 4:
            number = int(parts[3])
            items = turn.get('sources' if kind == 'source' else 'choices', ())
            if number >= len(items):
                return
            item = items[number]
            if kind == 'source':
                self.host.show_page(0)
                self.host.chats.open_reference(item)
            elif item.get('id'):
                self._ask(turn['prompt'], item['id'])
        elif len(parts) == 3:
            action = turn.get('action') or {}
            if kind == 'folder' and action.get('kind') == 'export' and action.get('path'):
                path = Path(action['path'])
                if path.is_absolute() and path.exists():
                    self.host.open_folder(path)
                else:
                    self.status.setText('导出目录已移动或不存在。')
            elif kind == 'undo' and action.get('undo_id'):
                self._undo(turn, action)

    def _undo(self, turn, action):
        if 'chat-assistant' in self.host.jobs:
            return
        account = self.host.account_id()
        request, cancel = object(), Event()
        self._request, self._cancel = request, cancel
        self.status.setText('正在撤销…')
        self._set_busy(True)
        self.stop.hide()
        engine = self.engine
        identifier = action['undo_id']

        def done(result):
            if cancel.is_set() or request is not self._request or account != self.host.account_id():
                return
            self._cancel = None
            self._set_busy(False)
            self.status.clear()
            action.pop('undo_id', None)
            turn['note'] = (result or {}).get('answer', '已撤销合并。') if isinstance(result, dict) else '已撤销合并。'
            self.host.calendar.reload()
            self._paint()

        def failed(error):
            if request is self._request and not cancel.is_set() and account == self.host.account_id():
                self._cancel = None
                self._set_busy(False)
                self.status.setText(f'无法撤销 · {error}')

        self.host.run('', lambda: engine.undo_pending(identifier), done, 'chat-assistant', failed)
