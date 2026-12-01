"""Qt view for the native Chatfolio assistant."""

from dataclasses import dataclass, field
from datetime import date
from html import escape
from pathlib import Path
import re
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QComboBox, QInputDialog, QMenu, QMessageBox, QTextBrowser, QWidget
from shiboken6 import isValid

from chatfolio_assistant.conversations import MAX_CONVERSATIONS, MAX_TURNS, read_conversations, write_conversations
from chatfolio_assistant.engine import AssistantEngine
from chatfolio_assistant.guidance import credential_in_text
from gui.desktop_ai_guidance import style_guide_bubble
from gui.desktop_assistant_prompt import (AssistantPrompt, CONNECTION_QUESTION, PROGRESS_QUESTION,
                                          TRACKING_QUESTIONS, active_guide_question, next_question)
from gui.desktop_motion import Dropdown
from gui.desktop_widgets import box, button, card, label
from workspace_plugins import HOST_PAGES


def _text(value):
    return escape(str(value or '')).replace('\n', '<br>')


_REPLY_MARKUP = re.compile(r'`([^`\r\n]+)`|(?<![\\*])\*\*(?=\S)([^*\r\n]+?)(?<=\S)\*\*(?!\*)')


def _reply_text(value):
    """Render only the assistant's inline emphasis and code as safe HTML."""
    value = str(value or '')
    parts = []
    offset = 0
    for match in _REPLY_MARKUP.finditer(value):
        parts.append(_text(value[offset:match.start()]))
        code, strong = match.groups()
        parts.append(f'<code>{_text(code)}</code>' if code else f'<b>{_text(strong)}</b>')
        offset = match.end()
    parts.append(_text(value[offset:]))
    return ''.join(parts)


@dataclass
class _Conversation:
    id: str = field(default_factory=lambda: uuid4().hex)
    title: str = ''
    draft: str = ''
    days: int = 14
    turns: list = field(default_factory=list)
    pending: object = None
    status: str = ''

    def record(self):
        return {key: getattr(self, key) for key in ('id', 'title', 'draft', 'days', 'turns')}


@dataclass(eq=False)
class _Request:
    conversation: _Conversation
    account: str | None
    turn: dict
    cancel: Event = field(default_factory=Event)
    received: str = ''
    shown: str = ''
    result: dict | None = None
    model_seen: bool = False
    stoppable: bool = True


class AssistantPanel(QWidget):
    stream_event = Signal(object, str, str)

    def __init__(self, window, engine=None):
        super().__init__()
        self.host = window
        self.engine = engine if engine is not None else AssistantEngine(window.service)
        self._account = window.account_id()
        data_root = getattr(window.service, 'data_root', None)
        self._data_root = Path(data_root) if data_root else None
        self._conversations = []
        self._conversation = None
        self._disposed = False
        self._schedule_report = None
        self._pending_report = None
        self._review_report = None
        self._plugin_guide = None
        self._theme_guide = None
        self.feature_workflow = None

        layout = box(self, spacing=8)
        navigation = box(horizontal=True, spacing=6)
        self.conversation_picker = Dropdown()
        self.conversation_picker.setAccessibleName('助手会话')
        self.conversation_picker.setToolTip(f'对话只保存在本机，每个会话保留最近 {MAX_TURNS} 轮。')
        self.conversation_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.conversation_picker.setMinimumContentsLength(8)
        self.conversation_picker.currentIndexChanged.connect(self._pick_conversation)
        navigation.addWidget(self.conversation_picker, 1)
        self.new_conversation = button('新会话', self.reset_context, 'quiet')
        navigation.addWidget(self.new_conversation)
        self.conversation_menu = button('⋯', name='quiet')
        self.conversation_menu.setAccessibleName('管理当前助手会话')
        menu = QMenu(self.conversation_menu)
        menu.addAction('重命名', self._rename_conversation)
        menu.addAction('删除会话', self._confirm_delete_conversation)
        self.conversation_menu.setMenu(menu)
        navigation.addWidget(self.conversation_menu)
        layout.addLayout(navigation)
        self.guide_card, guide_body = card('assistantProgressCard', margins=(11, 8, 11, 8), spacing=4)
        self.guide_card.setAccessibleName('助手引导进度')
        self.guide_title = label('', 'guideTitle', True)
        self.guide_detail = label('', wrap=True)
        for item in (self.guide_title, self.guide_detail):
            item.setTextFormat(Qt.TextFormat.PlainText)
            guide_body.addWidget(item)
        self.guide_card.hide()
        layout.addWidget(self.guide_card)
        self.transcript = QTextBrowser()
        self.transcript.setAccessibleName('Chatfolio 助手对话')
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
        layout.addLayout(options)

        self.prompt = AssistantPrompt()
        self.prompt.setMaxLength(2000)
        self.prompt.setAccessibleName('发给 Chatfolio 助手的问题')
        self.prompt.returnPressed.connect(self.send)
        layout.addWidget(self.prompt.create_overflow_hint())
        layout.addWidget(self.prompt)

        controls = box(horizontal=True, spacing=6)
        self.status = label('', 'muted', True)
        controls.addWidget(self.status, 1)
        self.stop = button('停一下', self._stop, 'quiet')
        self.stop.hide()
        controls.addWidget(self.stop)
        self.setup_button = button('配置 AI', lambda: self.host.show_api(guided=True), 'primary')
        controls.addWidget(self.setup_button)
        self.send_button = button('发送', self.send, 'primary')
        controls.addWidget(self.send_button)
        layout.addLayout(controls)
        self.setFocusProxy(self.prompt)

        self._stream_timer = QTimer(self, interval=20)
        self._stream_timer.timeout.connect(self._advance_stream)
        self.stream_event.connect(self._stream, Qt.ConnectionType.QueuedConnection)
        window.dispatch.assistant_progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        window.dispatch.account_changed.connect(self._account_changed)
        self._load_conversations()

    @property
    def turns(self):
        return self._conversation.turns

    def _load_conversations(self):
        records, active = read_conversations(self._data_root, self._account) if self._data_root else ([], '')
        self._conversations = [_Conversation(**item) for item in records] or [_Conversation()]
        self._conversation = next((item for item in self._conversations if item.id == active), self._conversations[0])
        self._restore_conversation()

    def _remember_draft(self):
        draft = self.prompt.text()
        self._conversation.draft = '' if credential_in_text(draft) else draft
        self._conversation.days = self.days.currentData()

    def _save_conversations(self):
        if not self._data_root:
            return
        self._remember_draft()
        try:
            write_conversations(self._data_root, self._account, self._conversation.id,
                                (item.record() for item in self._conversations))
        except OSError:
            self.host.notice('无法保存助手会话。请检查数据目录。', True)

    @staticmethod
    def _title(item):
        return item.title or (' '.join(item.turns[0]['prompt'].split())[:24] if item.turns else '新会话')

    def _update_conversation_picker(self):
        with QSignalBlocker(self.conversation_picker):
            self.conversation_picker.clear()
            for item in self._conversations:
                name = self._title(item)
                if item.pending:
                    name += ' · 进行中'
                self.conversation_picker.addItem(name, item.id)
            self.conversation_picker.setCurrentIndex(self._conversations.index(self._conversation))

    def _restore_conversation(self):
        state = self._conversation
        self.prompt.setText(state.draft)
        self.days.setCurrentIndex(self.days.findData(state.days))
        self._update_conversation_picker()
        self.refresh_readiness()
        if state.pending and state.pending.received != state.pending.shown:
            self._stream_timer.start()

    def _pick_conversation(self, index):
        if index < 0 or index >= len(self._conversations) or self._conversations[index] is self._conversation:
            return
        self._switch_conversation(self._conversations[index])

    def _switch_conversation(self, state):
        self._remember_draft()
        self._clear_conversation_tour()
        self._stream_timer.stop()
        previous = self._conversation.pending
        self._conversation = state
        self._restore_conversation()
        if previous and previous.result is not None:
            self._finish_response(previous)
        else:
            self._save_conversations()

    def _rename_conversation(self):
        state = self._conversation
        title, accepted = QInputDialog.getText(self, '重命名会话', '会话名称', text=self._title(state))
        if accepted:
            state.title = ' '.join(title.split())[:48]
            self._update_conversation_picker()
            self._save_conversations()

    def _confirm_delete_conversation(self):
        title = self._title(self._conversation)
        result = QMessageBox.question(self, '删除助手会话', f'删除「{title}」及本机保存的对话记录？',
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if result == QMessageBox.StandardButton.Yes:
            self._delete_conversation()

    def _delete_conversation(self):
        state = self._conversation
        self._clear_conversation_tour()
        self._cancel_request(state)
        index = self._conversations.index(state)
        self._conversations.remove(state)
        if not self._conversations:
            self._conversations.append(_Conversation())
        self._conversation = self._conversations[min(index, len(self._conversations) - 1)]
        self._restore_conversation()
        self._save_conversations()

    def refresh_readiness(self):
        self._set_busy()
        self._paint()

    def dispose(self):
        if self._disposed:
            return
        self._save_conversations()
        self._disposed = True
        self._clear_conversation_tour()
        self._stream_timer.stop()
        for state in self._conversations:
            self._cancel_request(state)

    def _account_changed(self):
        account = self.host.account_id()
        if account == self._account:
            return
        workflow = self.feature_workflow
        connecting = bool(workflow and hasattr(workflow, 'steps') and workflow.steps[workflow.index] == 'connection')
        continue_overview = (getattr(workflow, 'waiting_for_connection', False)
                             and self.host.connection.get('connected'))
        self._save_conversations()
        for state in self._conversations:
            self._cancel_request(state)
        self._clear_conversation_tour(keep_connection_guide=connecting)
        self._account = account
        self._load_conversations()
        if continue_overview:
            QTimer.singleShot(0, self, lambda: self._continue_overview_after_connection(account))

    def _continue_overview_after_connection(self, account):
        if self._disposed or self._account != account or not self.host.connection.get('connected'):
            return
        turn = {'prompt': '继续全程导览', 'answer': '微信已连接。接下来一起看看如何查找会话。',
                'guide': True, 'overview_step': 2}
        if len(self.turns) == MAX_TURNS:
            self.turns.pop(0)
        self.turns.append(turn)
        if self.isVisible() and self.feature_workflow is None:
            self._apply_action({'kind': 'guided_workflow', 'workflow': 'overview'}, turn, account)
        self._paint()
        self._save_conversations()

    def _clear_conversation_tour(self, *, keep_connection_guide=False):
        self._stop_schedule_tour()
        self._stop_pending_tour()
        self._stop_review_tour()
        self.stop_plugin_tour()
        theme, self._theme_guide = self._theme_guide, None
        if theme is not None and isValid(theme):
            theme.stop_theme_guide()
        if not keep_connection_guide:
            self._stop_feature_workflow()
            self.host.ui_guidance.clear()

    def reset_context(self, _checked=False):
        if len(self._conversations) >= MAX_CONVERSATIONS:
            self.status.setText(f'最多保存 {MAX_CONVERSATIONS} 个会话，请先删除不用的会话。')
            return
        state = _Conversation()
        self._conversations.append(state)
        self._switch_conversation(state)
        self.prompt.setFocus()

    def _update_suggestion(self):
        turn = self.turns[-1] if self.turns else {}
        hint = ''
        if turn and self.host.assistant_ready() and not self._conversation.pending:
            live = active_guide_question(self.feature_workflow)
            if not live and self.feature_workflow is None and '第' in (turn.get('note') or ''):
                if (self._schedule_report or self._pending_report or self._review_report
                        or self._plugin_guide or self._theme_guide or turn.get('guide_subject') == 'api-routes'):
                    live = PROGRESS_QUESTION
            hint = next_question(turn, self.turns[:-1], live_guide=live)
        self.prompt.set_suggestion(hint)

    def _set_busy(self):
        pending = self._conversation.pending
        ready = self.host.assistant_ready()
        self.prompt.setEnabled(ready)
        self._update_suggestion()
        self.setup_button.setVisible(not ready)
        self.send_button.setVisible(ready)
        self.send_button.setEnabled(ready and pending is None)
        self.stop.setVisible(pending is not None and pending.stoppable)
        self.stop.setEnabled(pending is not None and pending.stoppable and not pending.cancel.is_set())
        self.status.setText(self._conversation.status)

    @staticmethod
    def _cancel_request(state):
        if state.pending:
            state.pending.cancel.set()
            state.pending = None

    def _stop(self):
        state = self._conversation
        request = state.pending
        if request is None:
            return
        request.cancel.set()
        if request.result is not None:
            self._finish_response(request)
        else:
            self._set_status(state, '正在停止…')
            self.stop.setEnabled(False)

    def _set_status(self, state, message):
        state.status = message
        if state is self._conversation:
            self.status.setText(message)

    def _progress(self, request, message):
        state = request.conversation
        if state.pending is request and not request.cancel.is_set():
            self._set_status(state, message)

    def _history(self):
        history = []
        for turn in self.turns[-12:]:
            if turn.get('interrupted'):
                continue
            reply = turn.get('answer') or turn.get('note')
            if reply:
                context = {'session_id': turn.get('session_id'), 'guide': bool(turn.get('guide')),
                           'chat_retrieval': turn.get('chat_retrieval') is True,
                           'local_only': turn.get('local_only') is True,
                           'chat_scope': turn.get('chat_scope', ()), 'has_chat_sources': bool(turn.get('sources')
                                                                                              or turn.get('coverage') or turn.get('calendar_verification'))}
                if turn.get('profile_task'):
                    context['profile_task'] = turn['profile_task']
                if turn.get('tag_receipt'):
                    context['tag_receipt'] = turn['tag_receipt']
                if turn.get('guide_subject') == 'api-routes':
                    context.update(guide_subject='api-routes', guide_mode=turn.get('guide_mode'))
                elif turn.get('guide_subject') == 'tracking':
                    context.update(guide_subject='tracking', tracking_stage=turn.get('tracking_stage'))
                history.append(dict(context, role='user', content=turn['prompt'][:800]))
                if not (context['session_id'] or context['chat_retrieval'] or context['has_chat_sources']):
                    history.append(dict(context, role='assistant', content=reply[:800]))
                    for exchange in turn.get('guide_exchanges', ()):
                        history.append(dict(context, role='user', content=exchange['prompt']))
                        history.append(dict(context, role='assistant', content=exchange['answer']))
        return tuple(history)

    def send(self):
        prompt = self.prompt.text().strip()
        short = prompt.rstrip('。？！?!')
        workflow = self.feature_workflow
        if (short in (*TRACKING_QUESTIONS, CONNECTION_QUESTION, PROGRESS_QUESTION)
                and active_guide_question(workflow) and not self._conversation.pending):
            if short != PROGRESS_QUESTION:
                workflow.point()
            self._set_status(self._conversation, workflow.heading.text() + ' · ' + workflow.detail.text())
            self._record_guide_followup(prompt)
            self._update_suggestion()
            return
        if (self.host.assistant_ready() and short in (
                PROGRESS_QUESTION, '我卡住了', '卡在哪', '卡在哪里', '我现在卡在哪', '我卡在哪一步', '怎么没反应',
                '为什么没反应', '点了没反应', '我现在做什么', '现在要干什么') and self._show_current_guide_step()):
            self._record_guide_followup(prompt)
            return
        if (self.host.assistant_ready() and short in (
                '继续', '继续带我', '继续导览', '继续走', '下一步', '然后呢', '接下来', '接下来呢', '怎么没后续了')
                and self._continue_tour()):
            self._record_guide_followup(prompt)
            return
        if prompt and self._ask(prompt):
            self.prompt.clear()
            self.prompt.setFocus()

    def _record_guide_followup(self, prompt):
        self.prompt.clear()
        if not self.turns:
            return
        turn = self.turns[-1]
        flow = self.feature_workflow
        if flow is not None and flow.isVisible():
            reply = flow.detail.text()
        else:
            reply = turn.get('note') or self.status.text()
        if reply:
            exchanges = turn.setdefault('guide_exchanges', [])
            exchanges.append({'prompt': prompt, 'answer': reply})
            del exchanges[:-12]
            self._paint()
            self._save_conversations()
        self.prompt.setFocus()

    def _show_current_guide_step(self):
        workflow = self.feature_workflow
        if workflow is not None and workflow.isVisible():
            message = workflow.detail.text()
        elif self.turns and (self._schedule_report or self._pending_report or self._review_report or self._plugin_guide
                             or self.turns[-1].get('guide_subject') in ('api-routes', 'theme')):
            message = self.turns[-1].get('note', '')
        else:
            return False
        if not message:
            return False
        self._set_status(self._conversation, message)
        return True

    def _continue_tour(self):
        if self.turns and self.turns[-1].get('guide_subject') == 'theme':
            turn = self.turns[-1]
            if (self._theme_guide is not None and isValid(self._theme_guide)
                    and self.host.stacks.currentWidget() is self._theme_guide) or turn.get('theme_ended'):
                return self._show_current_guide_step()
            self._start_theme_tour(turn, self._account)
            return True
        if (self._plugin_guide is not None and isValid(self._plugin_guide)
                and self.host.stacks.currentWidget() is self._plugin_guide):
            return self._show_current_guide_step()
        if self.turns and self.turns[-1].get('guide_subject') == 'api-routes':
            turn = self.turns[-1]
            if self.host.ui_guidance.snapshot()['page'] in ('api', 'backups'):
                self._show_current_guide_step()
            else:
                self._open_route_guide(turn, self._account, turn['guide_mode'])
            return True
        workflow = self.feature_workflow
        if workflow is not None and workflow.isVisible() and workflow.next.isVisible():
            workflow.advance()
            return True
        calendar = self.host.calendar
        if self._schedule_report is not None and calendar.create_event_guide is self._schedule_report:
            if self.host.stacks.currentWidget() is calendar:
                self._open_schedule_form()
                return True
        if self.turns and type(self.turns[-1].get('overview_step')) is int:
            turn = self.turns[-1]
            if turn['overview_step'] >= 0:
                self._apply_action({'kind': 'guided_workflow', 'workflow': 'overview'}, turn, self._account)
                self._paint()
            else:
                self.status.setText('这次导览已经结束。可以让我继续教你某个具体功能。')
            return True
        return False

    def _job_channel(self, state):
        if 'chat-assistant' not in self.host.jobs:
            return 'chat-assistant'
        return f'chat-assistant:{state.id}'

    def _ask(self, prompt, session_id=None):
        if not self.host.assistant_ready():
            self.refresh_readiness()
            self.status.setText('请先配置一条可用的 AI 路由。')
            return False
        state = self._conversation
        if state.pending or f'chat-assistant:{state.id}' in self.host.jobs:
            self._set_status(state, '这个会话仍在处理上一条消息。')
            return False
        history = self._history()
        turn = {'prompt': '[已隐藏访问凭证]' if credential_in_text(prompt) else prompt}
        if len(state.turns) == MAX_TURNS:
            state.turns.pop(0)
        state.turns.append(turn)
        request = _Request(state, self._account, turn)
        state.pending = request
        self._set_status(state, '正在准备…')
        self._update_conversation_picker()
        self._set_busy()
        self._paint()

        days = self.days.currentData()
        export_folder = self.host.data_page.archive_folder.text().strip() or None
        engine = self.engine
        signal = self.host.dispatch.assistant_progress
        stream = self.stream_event
        guide_state = self._guide_state()

        def work():
            model_status = 'local'

            def streamed(kind, text=''):
                nonlocal model_status
                if kind == 'model_received':
                    model_status = 'received'
                else:
                    if kind == 'waiting':
                        model_status = 'attempted'
                    stream.emit(request, str(kind), str(text))

            result = engine.ask(prompt, session_id=session_id, days=days, history=history,
                                progress=lambda message: signal.emit(request, str(message)),
                                on_stream=streamed, cancelled=request.cancel.is_set,
                                export_folder=export_folder, guide_state=guide_state)
            return dict(result, model_status=model_status) if result is not None else None

        def finish(result):
            self._receive_result(request, result)

        started = self.host.run('', work, finish, self._job_channel(state),
                               lambda error: finish({'answer': f'这次没有完成 · {error}', 'interrupted': True}))
        if not started:
            state.turns.pop()
            state.pending = None
            self._set_status(state, '')
            self._update_conversation_picker()
            self._set_busy()
            self._paint()
        return started

    def _stream(self, request, kind, value):
        state = request.conversation
        if state.pending is not request or request.cancel.is_set() or request.result is not None:
            return
        if kind in ('waiting', 'thinking', 'output'):
            request.model_seen = True
        if kind == 'output' and value:
            request.received += value
            self._set_status(state, '正在输出…')
            if state is self._conversation and not self._stream_timer.isActive():
                self._stream_timer.start()
        elif kind == 'reset':
            request.received = request.shown = ''
            if state is self._conversation:
                self._paint()
        elif kind == 'thinking':
            self._set_status(state, '思考中…')
        elif kind == 'waiting':
            self._set_status(state, '等待模型响应…')
        elif kind == 'status':
            self._set_status(state, value)

    def _advance_stream(self):
        request = self._conversation.pending
        if request is None or request.cancel.is_set():
            self._stream_timer.stop()
            return
        unread = len(request.received) - len(request.shown)
        if unread > 0:
            start = len(request.shown)
            fragment = request.received[start:start + max(1, (unread + 24) // 25)]
            request.shown += fragment
            if start == 0 or any(mark in fragment for mark in ('*', '`')):
                self._paint()
            else:
                bar = self.transcript.verticalScrollBar()
                pinned = bar.maximum() - bar.value() <= 4
                cursor = QTextCursor(self.transcript.document())
                cursor.movePosition(QTextCursor.MoveOperation.End)
                cursor.insertText(fragment, QTextCharFormat())
                if pinned:
                    bar.setValue(bar.maximum())
        if request.shown == request.received:
            self._stream_timer.stop()
            if request.result is not None:
                self._finish_response(request)

    def _receive_result(self, request, result):
        state = request.conversation
        if request.account != self._account or self._disposed:
            return
        if ((result or {}).get('action') or {}).get('kind') == 'tags_saved':
            # The write has already committed, even if its chat was hidden, switched or deleted.
            self.host.chats.reload()
        if state.pending is not request:
            return
        result = dict(result or {'answer': '没有返回结果，可以再试一次。'})
        request.result = result
        if request.cancel.is_set() or state is not self._conversation or self._disposed:
            self._finish_response(request)
            return
        answer = result.get('answer') or ''
        if (request.model_seen and not request.received and answer
                and not result.get('action') and not result.get('interrupted')):
            request.received = answer
            self._set_status(state, '正在输出…')
        elif request.received and answer.startswith(request.received):
            request.received = answer
        if request.received != request.shown:
            self._stream_timer.start()
        else:
            self._finish_response(request)

    def _finish_response(self, request):
        state, turn = request.conversation, request.turn
        if state.pending is not request or request.account != self._account:
            return
        state.pending = None
        active = state is self._conversation
        committed_tags = ((request.result or {}).get('action') or {}).get('kind') == 'tags_saved'
        if request.cancel.is_set() and not committed_tags:
            turn.update(answer=request.shown, note='已停止。', interrupted=True)
            self._set_status(state, '已停止。')
        else:
            result = request.result
            turn.update(result)
            action = turn.get('action') or {}
            groups = {item.get('session_id') for item in turn.get('sources', ()) if item.get('session_id')}
            if not turn.get('session_id') and len(groups) == 1 and not turn.get('calendar_verification'):
                turn['session_id'] = next(iter(groups))
            self._set_status(state, '')
            if active and self.isVisible():
                self._apply_action(action, turn, request.account)
            elif action.get('kind') in {'ui_guide', 'schedule_tour', 'guided_workflow',
                                        'open_page', 'open_chat', 'open_date', 'refresh', 'api_route_guide',
                                        'pending_tour', 'review_tour', 'plugin_tour', 'theme_tour'}:
                turn['deferred'] = True
                turn['note'] = '这条回复在后台完成。切回此会话后可继续操作。'
        if active:
            self._stream_timer.stop()
            self._set_busy()
            self._paint()
        self._update_conversation_picker()
        self._save_conversations()

    def _guide_state(self):
        from gui.desktop_help import TOPICS
        workflow = self.feature_workflow
        task = None
        if workflow is not None and workflow.isVisible() and not getattr(workflow, 'done', False):
            task = {'步骤': workflow.heading.text()[:80], '当前提示': workflow.detail.text()[:240]}
        return dict(self.host.ui_guidance.snapshot(), ai_ready=True, live_tutorial=task,
                    wechat_connected=bool(self.host.connection.get('connected')),
                    tracking_job_active='tracking' in self.host.jobs,
                    tracking_selected=len(self.host.selected_sessions()),
                    tracking_scope_ready=bool(self.host.data_page.track_scope.value()),
                    topics=tuple((topic.name, topic.lead, topic.sections) for topic in TOPICS))

    def _apply_action(self, action, turn, account):
        kind = action.get('kind')
        # Switching tasks replaces the previous tour's button listeners and Tab hint.
        if self.feature_workflow is not None and kind in (
                'open_date', 'open_chat', 'open_page', 'schedule_tour', 'pending_tour',
                'review_tour', 'theme_tour', 'plugin_tour', 'api_route_guide'):
            self._stop_feature_workflow()
        if (self.feature_workflow is not None and kind == 'ui_guide' and action.get('operation') == 'open'
                and action.get('target') not in ('chats', 'tracking', 'data', 'connection')):
            self._stop_feature_workflow()
        if kind == 'ui_guide':
            state = self._conversation

            def completed(note):
                if (not self._disposed and account == self._account and state is self._conversation
                        and state.turns and state.turns[-1] is turn):
                    turn['note'] = note
                    self._paint()
                    self._save_conversations()

            try:
                turn['note'] = self.host.ui_guidance.apply(action, completed=completed)
            except (RuntimeError, ValueError) as exc:
                turn['note'] = str(exc) or '当前界面暂时无法执行这一步。'
        elif kind == 'api_route_guide':
            self._clear_conversation_tour()
            self._open_route_guide(turn, account, action.get('mode'))
        elif kind == 'pending_tour':
            self._start_pending_tour(turn, account, action.get('hint', ''))
        elif kind == 'review_tour':
            self._start_review_tour(turn, account)
        elif kind == 'plugin_tour':
            self._start_plugin_tour(turn, account, action.get('mode'))
        elif kind == 'theme_tour':
            self._start_theme_tour(turn, account)
        elif kind == 'schedule_tour':
            self._start_schedule_tour(turn, account)
            if action.get('auto_open') is True:
                turn['note'] = '第 1 / 5 步 · 正在打开新建事项表单。'
                self._open_schedule_form()
        elif kind == 'guided_workflow':
            from gui.desktop_assistant_workflow import show_workflow
            self._stop_schedule_tour()
            show_workflow(self, action, turn)
        elif kind == 'open_page':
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

    def _open_route_guide(self, turn, account, mode):
        if mode not in ('primary', 'backup', 'manage'):
            return
        state = self._conversation
        latest = state.turns[-1]
        turn['note'] = '正在打开 AI 路由设置…'
        opening_message = ''
        current_step = ''

        def still_current():
            return (not self._disposed and self.isVisible() and self._account == account
                    and self._conversation is state and state.turns and state.turns[-1] is latest)

        def update(message):
            if turn.get('note') == message:
                return
            if state.status == turn.get('note'):
                self._set_status(state, '')
            turn['note'] = message
            self._paint()
            self._save_conversations()

        def progress(heading, detail):
            nonlocal current_step
            current_step = f'{heading} · {detail}'
            if opening_message and still_current():
                update(f'{opening_message} {current_step}')

        def opened(success, message):
            nonlocal opening_message
            if still_current():
                opening_message = message if success else ''
                update(f'{message} {current_step}' if success and current_step else message)

        self.host.show_api(route_goal=mode, opened=opened, still_current=still_current, progress=progress)

    def _start_pending_tour(self, turn, account, hint):
        self._clear_conversation_tour()
        state = self._conversation
        calendar = self.host.calendar

        def report(_stage, message):
            if (not self._disposed and state is self._conversation and account == self._account
                    and any(item is turn for item in state.turns) and turn.get('note') != message):
                turn['note'] = message
                self._paint()
                self._save_conversations()

        self._pending_report = report
        calendar.start_pending_guide(report, hint)

    def _start_plugin_tour(self, turn, account, mode):
        if mode not in ('choose', 'catalog', 'file'):
            return
        self._clear_conversation_tour()
        dialog = self.host.show_plugins()
        turn['guide_subject'] = 'plugin-install'
        if not dialog:
            turn['note'] = '未能打开插件中心。处理当前页面后，可以再说「带我安装插件」。'
            return
        self._plugin_guide = dialog
        state = self._conversation
        latest = state.turns[-1]

        def report(heading, detail):
            if (self._disposed or not self.isVisible() or state is not self._conversation
                    or account != self._account or not state.turns or state.turns[-1] is not latest):
                return
            message = f'{heading} · {detail}'
            if turn.get('note') != message:
                turn['note'] = message
                self._paint()
                self._save_conversations()

        dialog.start_install_guide(mode, report)

    def stop_plugin_tour(self):
        dialog, self._plugin_guide = self._plugin_guide, None
        if dialog is not None and isValid(dialog):
            dialog.stop_install_guide()

    def _start_theme_tour(self, turn, account):
        self._clear_conversation_tour()
        dialog = self.host.show_appearance()
        turn['guide_subject'] = 'theme'
        if not dialog:
            turn['note'] = '主题页面尚未打开。处理当前页面后，可以说「继续」。'
            return
        self._theme_guide = dialog
        state = self._conversation

        def report(heading, detail):
            if (self._disposed or state is not self._conversation or account != self._account
                    or not state.turns or state.turns[-1] is not turn):
                return
            turn['theme_ended'] = heading.startswith(('已完成', '引导已结束'))
            turn['note'] = f'{heading} · {detail}'
            self._paint()
            self._save_conversations()

        dialog.start_theme_guide(report)

    def _stop_pending_tour(self):
        if self._pending_report is not None:
            self.host.calendar.stop_pending_guide()
            self._pending_report = None

    def _start_review_tour(self, turn, account):
        self._clear_conversation_tour()
        data = self.host.data_page
        self.host.show_page(1)
        data.show_tab(0)
        state = self._conversation

        def report(stage, message):
            if (self._disposed or state is not self._conversation or account != self._account
                    or not state.turns or state.turns[-1] is not turn):
                return
            next_control = {
                'estimate': ('tracking.recheck_estimate', '调整好复查范围后，点击这里估算用量。'),
                'confirm': ('tracking.recheck', '看过估算后，决定要不要开始复查。'),
                'empty': ('tracking.recheck_scope', '换一个有已分析消息的范围，再重新估算。'),
            }.get(stage)
            if self.host.stacks.currentWidget() is data and data.pages.currentIndex() == 0:
                if next_control:
                    target, tip = next_control
                    self.host.ui_guidance.apply({'kind': 'ui_guide', 'operation': 'callout',
                                                 'target': target, 'message': tip})
                else:
                    self.host.ui_guidance.clear()
            turn['note'] = message
            self._paint()
            self._save_conversations()

        self._review_report = report
        data.recheck_progress.connect(report)
        report('estimate', '第 1 步 · 选好复查范围和分析选项，点「估算复查用量」。')

    def _stop_review_tour(self):
        if self._review_report is not None:
            self.host.data_page.recheck_progress.disconnect(self._review_report)
            self._review_report = None

    def _start_schedule_tour(self, turn, account):
        self._clear_conversation_tour()
        self.host.show_page(2)
        calendar = self.host.calendar
        calendar._show(0)
        scope = '' if account else ' 当前使用本机日历。'
        turn['schedule_stage'] = 'open'
        turn['note'] = '第 1 / 5 步 · 点击月历中高亮的「新建事项」，接下来我会带你填表。' + scope

        def report(stage, message):
            if (not self._disposed and account == self.host.account_id()
                    and any(item is turn for item in self.turns)):
                turn['schedule_stage'] = stage
                turn['note'] = message
                self._paint()

        self._schedule_report = report
        calendar.create_event_guide = report
        self.host.ui_guidance.apply({
            'kind': 'ui_guide', 'operation': 'callout', 'target': 'calendar.new',
            'message': '第 1 / 5 步 · 点这里打开新建表单',
        })

    def _stop_schedule_tour(self):
        if self._schedule_report is not None and self.host.calendar.create_event_guide is self._schedule_report:
            self.host.calendar.create_event_guide = None
            self.host.ui_guidance.clear()
        self._schedule_report = None

    def _open_schedule_form(self):
        calendar = self.host.calendar
        report = self._schedule_report

        def open_if_current():
            if report is not None and calendar.create_event_guide is report and calendar.new_event.isVisible():
                calendar.new_event.click()

        QTimer.singleShot(0, calendar, open_if_current)

    def _stop_feature_workflow(self):
        if self.feature_workflow is not None:
            self.feature_workflow.close()
            self.feature_workflow.deleteLater()
            self.feature_workflow = None

    def _refresh(self, sessions, turn, account):
        if not self.host.connection.get('connected'):
            turn['note'] = '请先连接微信，再发起刷新。'
            return
        self.host.show_page(1)
        self.host.data_page.show_tab(0)
        if 'refresh' in self.host.jobs:
            turn['note'] = '已有刷新任务在运行，数据页可以查看进度。'
            return
        state = self._conversation

        def valid():
            return not self._disposed and account == self._account and any(item is turn for item in state.turns)

        def update():
            if state is self._conversation:
                self._paint()
            self._save_conversations()

        def done(result):
            if not valid():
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
            update()

        def failed(error):
            if valid():
                turn['note'] = f'刷新未完成 · {error}'
                update()

        if self.host.data_page.refresh(sessions, finished=done, failed=failed):
            turn['note'] = '正在刷新，实时进度见数据页。'

    def _paint(self, *, keep_scroll=False):
        if self._conversation.pending is None:
            self._update_suggestion()
        scroll = self.transcript.verticalScrollBar()
        position = scroll.value()
        self.guide_card.hide()
        if not self.host.assistant_ready():
            self.transcript.setHtml('<p>先在「AI 与接口」测试并设置一条服务，即可使用助手。'
                                    '你也可以随时从左侧打开「使用指南」。</p>')
            return
        if not self.turns:
            self.transcript.setHtml('<p>我是 Chatfolio 的操作助手，可以替你打开页面、查你的日程和群聊通知，'
                                    '也能陪你一步一步使用软件。</p><p>试试「带我过一遍这个软件」或「带我新建日程」。</p>')
            return
        current = self.turns[-1]
        guide_name = {'api-routes': 'AI 路由引导', 'plugin-install': '插件安装引导',
                      'theme': '更换主题引导'}.get(current.get('guide_subject'))
        progress = current.get('note') if guide_name else ''
        if progress:
            match = re.search(r'(第 \d+ / \d+ 步 · [^·]+?) · (.+)', progress, re.DOTALL)
            if match:
                heading, detail = match.groups()
            elif current.get('guide_subject') in ('plugin-install', 'theme') and ' · ' in progress:
                heading, detail = progress.split(' · ', 1)
            else:
                heading, detail = guide_name, progress
            self.guide_title.setText(heading)
            self.guide_detail.setText(detail)
            style_guide_bubble(self.guide_card)
            self.guide_card.show()
        parts = []
        pending = self._conversation.pending
        for index, turn in enumerate(self.turns):
            parts.append(f'<p><b>你</b><br>{_text(turn["prompt"])}</p>')
            if 'answer' not in turn:
                if pending and pending.turn is turn and pending.shown:
                    parts.append(f'<p><b>助手</b><br>{_reply_text(pending.shown)}</p>')
                continue
            reply = turn['answer'] or turn.get('note', '')
            speaker = {'local': '助手 · 本机处理', 'received': '助手 · 模型已响应',
                       'attempted': '助手 · 模型未返回有效回复'}.get(turn.get('model_status'), '助手')
            parts.append(f'<p><b>{speaker}</b><br>{_reply_text(turn["answer"]) if turn["answer"] else _text(reply)}</p>')
            sources = turn.get('sources') or ()
            expanded = bool(turn.get('_sources_open'))
            if sources:
                caption = '收起原文' if expanded else f'查看原文（{len(sources)} 条）'
                parts.append(f'<p><a href="assistant:evidence:{index}">{caption}</a></p>')
            if turn.get('coverage') and (expanded or not sources):
                parts.append(f'<p>{_text(turn["coverage"])}</p>')
            if expanded:
                for number, item in enumerate(sources):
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
            if turn['answer'] and turn.get('note') and not (turn is current and progress):
                parts.append(f'<p>{_text(turn["note"])}</p>')
            if action.get('kind') == 'schedule_tour' and turn.get('schedule_stage') in ('open', 'cancelled', 'failed'):
                caption = '打开新建表单' if turn['schedule_stage'] == 'open' else '重新开始引导'
                parts.append(f'<p><a href="assistant:schedule:{index}">{caption}</a></p>')
            if turn.get('deferred'):
                parts.append(f'<p><a href="assistant:continue:{index}">继续此操作</a></p>')
            if type(turn.get('overview_step')) is int and turn['overview_step'] >= 0:
                parts.append(f'<p><a href="assistant:overview:{index}">继续全程导览</a></p>')
            for exchange in turn.get('guide_exchanges', ()):
                parts.append(f'<p><b>你</b><br>{_text(exchange["prompt"])}</p>'
                             f'<p><b>助手 · 操作引导</b><br>{_text(exchange["answer"])}</p>')
        self.transcript.setHtml(''.join(parts))
        scroll.setValue(position if keep_scroll else scroll.maximum())

    def _open_link(self, url: QUrl):
        if not self.host.assistant_ready():
            self.refresh_readiness()
            return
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
            if kind == 'evidence' and turn.get('sources'):
                turn['_sources_open'] = not turn.get('_sources_open', False)
                self._paint(keep_scroll=True)
            elif kind == 'continue' and turn.pop('deferred', False):
                turn.pop('note', None)
                self._apply_action(action, turn, self._account)
                self._paint()
                self._save_conversations()
            elif kind == 'overview' and type(turn.get('overview_step')) is int and turn['overview_step'] >= 0:
                self._apply_action({'kind': 'guided_workflow', 'workflow': 'overview'}, turn, self._account)
                self._paint()
            elif kind == 'schedule' and action.get('kind') == 'schedule_tour':
                stage = turn.get('schedule_stage')
                if stage in ('open', 'cancelled', 'failed'):
                    self._start_schedule_tour(turn, self.host.account_id())
                    self._paint()
                    if stage == 'open':
                        self._open_schedule_form()
            elif kind == 'folder' and action.get('kind') == 'export' and action.get('path'):
                path = Path(action['path'])
                if path.is_absolute() and path.exists():
                    self.host.open_folder(path)
                else:
                    self.status.setText('导出目录已移动或不存在。')
            elif kind == 'undo' and action.get('undo_id'):
                self._undo(turn, action)

    def _undo(self, turn, action):
        state = self._conversation
        if state.pending or f'chat-assistant:{state.id}' in self.host.jobs:
            return
        request = _Request(state, self._account, turn, stoppable=False)
        state.pending = request
        self._set_status(state, '正在撤销…')
        self._set_busy()
        engine = self.engine
        identifier = action['undo_id']

        def finish(message):
            if state.pending is not request or request.account != self._account:
                return
            state.pending = None
            self._set_status(state, '')
            turn['note'] = message
            if state is self._conversation:
                self._set_busy()
                self._paint()
            self._update_conversation_picker()
            self._save_conversations()

        def done(result):
            action.pop('undo_id', None)
            if request.account == self._account:
                self.host.calendar.reload()
            finish(result.get('answer', '已撤销合并。') if isinstance(result, dict) else '已撤销合并。')

        if self.host.run('', lambda: engine.undo_pending(identifier), done, self._job_channel(state),
                         lambda error: finish(f'无法撤销 · {error}')):
            self._update_conversation_picker()
        else:
            finish('当前无法撤销，请稍后再试。')
