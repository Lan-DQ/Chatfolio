"""Render third-party tools in the workspace without loading their code into Qt."""

from secrets import randbelow
from time import monotonic

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt
from PySide6.QtWidgets import QCheckBox, QFileDialog, QLineEdit, QPlainTextEdit, QProgressBar, QWidget

from gui.desktop_motion import Dropdown
from gui.desktop_widgets import box, button, empty_layout, label, scroll
from workspace_plugin_catalog import check_program
from workspace_plugin_protocol import MAX_LINE, PROTOCOL, LineBuffer, ProtocolError, encode
from workspace_plugins import HOST_PAGES


_CAPABILITY_LABELS = {'navigate': '切换主页面', 'context': '读取当前页面与会话标题',
                      'file-picker': '接收你手动选中的文件或目录路径'}
_ENVIRONMENT = {'PATH', 'PATHEXT', 'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'COMMONPROGRAMFILES',
                'SYSTEMROOT', 'SYSTEMDRIVE', 'COMSPEC', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'USERNAME',
                'LOCALAPPDATA', 'APPDATA', 'HOMEDRIVE', 'HOMEPATH', 'OS', 'PROCESSOR_ARCHITECTURE',
                'LANG', 'LC_ALL', 'LC_CTYPE', 'NUMBER_OF_PROCESSORS'}


class ProcessPluginPanel(QWidget):
    def __init__(self, host, data_root, manifest):
        super().__init__()
        self.host = host
        self.data_root = data_root
        self.manifest = manifest
        self.capabilities = tuple(manifest.get('capabilities', ()))
        self.controls = {}
        self.action_buttons = []
        self.buffer = LineBuffer()
        self.disposed = False
        self.stopping = False
        self.failure = False
        self.busy = False
        self.gesture = None
        self._message_window = (0.0, 0, 0)

        layout = box(self, spacing=8)
        self.status = label('', 'muted', True)
        self.consent = QWidget()
        consent = box(self.consent, spacing=7)
        consent.addWidget(label(f"发布者 · {manifest['publisher']}", 'small', True))
        consent.addWidget(label(manifest['description'], 'muted', True))
        consent.addWidget(label('启动后，插件程序会以你的 Windows 用户身份运行。', 'muted', True))
        if self.capabilities:
            permissions = '、'.join(_CAPABILITY_LABELS[name] for name in self.capabilities)
            consent.addWidget(label('插件请求的工作台权限 · ' + permissions, 'muted', True))
        self.start_button = button('启动插件', self._verify, 'primary')
        consent.addWidget(self.start_button)
        layout.addWidget(self.consent)

        form = QWidget()
        self.form_layout = box(form, margins=(0, 0, 8, 0), spacing=8)
        self.form = scroll(form)
        layout.addWidget(self.form, 1)
        self.form.hide()
        self.stop_button = button('停止插件', self.stop, 'quiet')
        self.stop_button.hide()
        layout.addWidget(self.status)
        layout.addWidget(self.stop_button)

        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.process.started.connect(self._started)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self._discard_log)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        self.handshake_deadline = QTimer(self, singleShot=True, interval=10000)
        self.handshake_deadline.timeout.connect(lambda: self._fail('插件没有及时提供界面。'))
        self.stop_deadline = QTimer(self, singleShot=True, interval=1200)
        self.stop_deadline.timeout.connect(self.process.kill)

    def _verify(self):
        if self.disposed or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.start_button.setEnabled(False)
        self.status.setText('正在校验插件…')
        root, manifest = self.data_root, self.manifest

        def failed(message):
            if not self.disposed:
                self.status.setText(f'插件无法启动 · {message}')
                self.start_button.setEnabled(True)

        started = self.host.run('校验插件', lambda: check_program(root, manifest),
                                self._spawn, f"plugin-verify:{manifest['id']}", failed)
        if not started:
            failed('上一项操作仍在进行。')

    def _spawn(self, path, arguments=()):
        if self.disposed:
            return
        self.buffer = LineBuffer()
        self._message_window = (monotonic(), 0, 0)
        self.failure = False
        self.busy = False
        self.stopping = False
        self.gesture = None
        self._set_actions(False)
        self.consent.hide()
        self.stop_button.show()
        self.stop_button.setEnabled(True)
        self.status.setText('正在启动插件…')
        inherited = QProcessEnvironment.systemEnvironment()
        environment = QProcessEnvironment()
        for key in inherited.keys():
            if key.upper() in _ENVIRONMENT:
                environment.insert(key, inherited.value(key))
        self.process.setProcessEnvironment(environment)
        self.process.setWorkingDirectory(str(path.parent))
        self.process.setProgram(str(path))
        self.process.setArguments(list(arguments))
        self.handshake_deadline.start()
        self.process.start()

    def _started(self):
        self._send({'type': 'hello', 'protocol': PROTOCOL, 'plugin_id': self.manifest['id'],
                    'capabilities': list(self.capabilities)})

    def _send(self, message):
        if (self.process.state() != QProcess.ProcessState.Running
                or self.process.bytesToWrite() > MAX_LINE * 2):
            return False
        return self.process.write(encode(message)) >= 0

    def _discard_log(self):
        self.process.readAllStandardError()

    def _read(self):
        data = bytes(self.process.readAllStandardOutput())
        if self.disposed or self.stopping or self.failure:
            return
        try:
            messages = self.buffer.feed(data)
            started, seen, panels = self._message_window
            now = monotonic()
            if now - started >= 1:
                started, seen, panels = now, 0, 0
            seen += len(messages)
            panels += sum(message['type'] == 'panel' for message in messages)
            self._message_window = started, seen, panels
            if seen > 120 or panels > 12:
                raise ProtocolError('插件发出的消息太密集。')
            for message in messages:
                self._apply(message)
        except ProtocolError as error:
            self._fail(str(error))

    def _apply(self, message):
        kind = message['type']
        if kind == 'panel':
            if 'file-picker' not in self.capabilities and any(
                    item['kind'] == 'file' for item in message['controls']):
                raise ProtocolError('当前插件没有声明文件选择权限。')
            self._render(message)
            self.handshake_deadline.stop()
        elif kind == 'status':
            self.status.setText(message['text'])
            if 'busy' in message:
                self.busy = message['busy']
                self._set_actions(not self.busy)
        elif kind == 'set':
            for key, value in message['values'].items():
                control, widget = self.controls.get(key, (None, None))
                if control == 'text' and isinstance(value, str):
                    widget.setText(value)
                elif control == 'progress' and type(value) is int:
                    widget.setValue(value)
                else:
                    raise ProtocolError('插件只能更新已声明的文本或进度输出。')
        elif kind == 'request':
            self._bridge(message)

    def _render(self, message):
        previous = {identifier: (self.controls[identifier][0], value)
                    for identifier, value in self._field_values().items()}
        empty_layout(self.form_layout)
        self.controls.clear()
        self.action_buttons.clear()
        for item in message['controls']:
            if item['label']:
                self.form_layout.addWidget(label(item['label'], 'small', True))
            identifier = item['id']
            previous_kind, value = previous.get(identifier, (None, None))
            widget = self._control(item, value if item['kind'] == previous_kind else None)
            widget.setAccessibleName(item['label'] or identifier)
            self.controls[identifier] = item['kind'], widget
            self.form_layout.addWidget(widget)
        for item in message['actions']:
            control = button(item['label'], lambda _, key=item['id']: self._action(key),
                             'primary' if item['primary'] else 'quiet')
            self.form_layout.addWidget(control)
            self.action_buttons.append(control)
        self._set_actions(not self.busy)
        self.form_layout.addStretch()
        self.form.show()
        if self.status.text() == '正在启动插件…':
            self.status.clear()

    def _control(self, item, previous):
        kind = item['kind']
        value = item.get('value', previous)
        if kind == 'text':
            widget = label(value if isinstance(value, str) else '', '', True)
            widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            return widget
        if kind == 'input':
            field = QLineEdit(value if isinstance(value, str) else '')
            field.setMaxLength(1500)
            return field
        if kind == 'textarea':
            field = QPlainTextEdit(value if isinstance(value, str) else '')
            field.setMaximumHeight(108)
            return field
        if kind == 'select':
            field = Dropdown()
            for option in item['options']:
                field.addItem(option['label'], option['id'])
            index = field.findData(value)
            if index >= 0:
                field.setCurrentIndex(index)
            return field
        if kind == 'checkbox':
            field = QCheckBox('是')
            field.setChecked(value is True)
            return field
        if kind == 'progress':
            progress = QProgressBar()
            progress.setRange(0, 100)
            progress.setValue(value if type(value) is int else 0)
            return progress
        return FileInput(item['mode'], value if isinstance(value, str) else '')

    def _field_values(self):
        values = {}
        for identifier, (kind, widget) in self.controls.items():
            if kind == 'input':
                values[identifier] = widget.text()
            elif kind == 'textarea':
                values[identifier] = widget.toPlainText()
            elif kind == 'select':
                values[identifier] = widget.currentData()
            elif kind == 'checkbox':
                values[identifier] = widget.isChecked()
            elif kind == 'file':
                values[identifier] = widget.value
        return values

    def _set_actions(self, enabled):
        for action in self.action_buttons:
            action.setEnabled(enabled)

    def _action(self, identifier):
        if self.disposed or self.stopping or self.failure:
            return
        event = randbelow(2 ** 31 - 1) + 1
        self.gesture = None
        try:
            sent = self._send({'type': 'action', 'id': identifier, 'event': event,
                               'values': self._field_values()})
        except ProtocolError as error:
            self.status.setText(str(error))
            return
        if sent:
            self.gesture = event, monotonic() + 15
        else:
            self.status.setText('插件还没准备好，请稍后再试。')

    def _bridge(self, message):
        method = message['method']
        response = {'type': 'result', 'id': message['id'], 'ok': False}
        if method not in self.capabilities:
            response['error'] = 'capability-denied'
        elif not self.gesture or message['event'] != self.gesture[0] or monotonic() > self.gesture[1] or not self.isVisible():
            response['error'] = 'user-action-required'
        else:
            self.gesture = None
            if method == 'navigate' and message['page'] in HOST_PAGES:
                self.host.show_page(HOST_PAGES.index(message['page']))
                response['ok'] = True
            elif method == 'context':
                index = self.host.stacks.currentIndex()
                page = HOST_PAGES[index] if 0 <= index < len(HOST_PAGES) else None
                chats = self.host.chats
                title = next((item.get('title') for item in chats.rows if item['id'] == chats.active_session), None)
                response.update(ok=True, value={'page': page, 'session_title': str(title)[:200] if title else None})
            else:
                response['error'] = 'unknown-page'
        self._send(response)

    def stop(self):
        if self.stopping or self.process.state() == QProcess.ProcessState.NotRunning:
            return
        self.stopping = True
        self.gesture = None
        self._set_actions(False)
        self.stop_button.setEnabled(False)
        self.status.setText('正在停止插件…')
        self._send({'type': 'shutdown'})
        self.process.closeWriteChannel()
        self.stop_deadline.start()

    def _fail(self, message):
        if self.disposed:
            return
        self.failure = True
        self.status.setText(message)
        self.process.closeWriteChannel()
        self.stop_deadline.start(350)

    def _process_error(self, error):
        if self.disposed or self.failure or self.stopping:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self.failure = True
            self.status.setText('Windows 无法启动这个插件。')
            self._finish_controls()

    def _finish_controls(self):
        self.handshake_deadline.stop()
        self.stop_deadline.stop()
        self.gesture = None
        self._set_actions(False)
        self.stop_button.hide()
        self.start_button.setText('重新启动插件')
        self.start_button.setEnabled(True)
        self.consent.show()

    def _finished(self, code, status):
        if self.disposed:
            return
        self._finish_controls()
        if not self.failure:
            self.status.setText('插件已停止。' if self.stopping or not code
                                else f'插件已退出（{code}）。')

    def dispose(self):
        self.disposed = True
        self.handshake_deadline.stop()
        self.stop_deadline.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self._send({'type': 'shutdown'})
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(350):
                self.process.kill()
                self.process.waitForFinished(250)


class FileInput(QWidget):
    def __init__(self, mode, value):
        super().__init__()
        self.mode = mode
        self.value = value
        layout = box(self, spacing=4)
        self.path = label(value or '尚未选择', 'muted', True)
        layout.addWidget(self.path)
        layout.addWidget(button('选择目录' if mode == 'directory' else '选择文件', self._pick, 'quiet'))

    def _pick(self):
        if self.mode == 'directory':
            path = QFileDialog.getExistingDirectory(self, '选择目录')
        elif self.mode == 'save':
            path, _ = QFileDialog.getSaveFileName(self, '选择保存位置')
        else:
            path, _ = QFileDialog.getOpenFileName(self, '选择文件')
        if path:
            self.value = path
            self.path.setText(path)
