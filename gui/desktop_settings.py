from dataclasses import dataclass
from time import monotonic

from workspace_ofm_standalone import CHANNELS as OFM_STANDALONE_CHANNELS
from workspace_ofm_standalone import display_model

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QDialog, QFileDialog, QFormLayout, QLineEdit, QListWidget, QWidget

from gui.desktop_motion import Dropdown, SlidingChoices
from gui.desktop_onboarding import DialogGuide
from gui.desktop_usage import open_usage_dashboard
from gui.desktop_widgets import box, button, card, label


class ConnectionDialog(QDialog):
    def __init__(self, window, *, guided=False):
        super().__init__(window)
        self.window = window
        self.service = window.service
        self.setup_lesson = None
        self.guide_account_confirmed = False
        self.setWindowTitle("微信连接")
        self.resize(590, 480)
        self.setMinimumWidth(490)
        root = box(self, margins=(24, 22, 24, 22), spacing=13)
        root.addWidget(label("微信连接", "large"))
        root.addWidget(label("选择本机微信账号，连接后便可浏览会话和同步消息。", "muted", True))
        pane, inner = card(margins=(16, 12, 16, 12), spacing=11)
        form = QFormLayout()
        form.setSpacing(10)
        self.directory = QLineEdit()
        self.directory.setPlaceholderText("选择微信文件目录或账号子目录")
        directory_row = box(horizontal=True)
        directory_row.addWidget(self.directory, 1)
        self.browse = button("浏览", self._browse, "quiet", "folder")
        directory_row.addWidget(self.browse)
        self.detect = button("检测", self._detect)
        directory_row.addWidget(self.detect)
        form.addRow("数据目录", directory_row)
        self.accounts = Dropdown()
        form.addRow("微信账号", self.accounts)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("粘贴 64 位十六进制密钥")
        key_row = box(horizontal=True)
        key_row.addWidget(self.key, 1)
        self.reveal = button("显示", self._reveal, "quiet")
        key_row.addWidget(self.reveal)
        form.addRow("数据库密钥", key_row)
        inner.addLayout(form)
        self.state = label("", "muted", True)
        self.state.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inner.addWidget(self.state)
        root.addWidget(pane)
        tip, guidance = card("intro", margins=(12, 9, 12, 9), spacing=5)
        self._setup_intro = tip
        guidance.addWidget(label("如何捕获密钥", "section"))
        guidance.addWidget(label("先完全退出微信。点击「捕获密钥」，再重新打开微信并登录所选账号。密钥只用于在本机读取聊天数据库。", "muted", True))
        extra = label("若检测出了多个账号，用下拉选择你现在要连接的账号。没有检测到时，可在桌面微信的「设置 → 文件管理」核对存储路径，再返回此处点「浏览」。", "muted", True)
        extra.hide()
        guidance.addWidget(button("ⓘ  多账号或检测不到目录", lambda: extra.setVisible(extra.isHidden()), "quiet"),
                           alignment=Qt.AlignmentFlag.AlignLeft)
        guidance.addWidget(extra)
        root.addWidget(tip)
        root.addStretch()
        actions = box(horizontal=True)
        actions.addWidget(button("关闭", self.reject, "quiet"))
        actions.addStretch()
        self.capture = button("捕获密钥", self._capture)
        self.connect = button("连接数据库", self._connect, "primary", "link")
        actions.addWidget(self.capture)
        actions.addWidget(self.connect)
        root.addLayout(actions)
        self.key.textChanged.connect(self._update_controls)
        self.directory.textChanged.connect(self._update_controls)
        self.accounts.currentIndexChanged.connect(self._account_changed)
        self.info = {}
        self.busy = False
        self.capturing = False
        self.capture_monitor = QTimer(self)
        self.capture_monitor.setInterval(325)
        self.capture_monitor.timeout.connect(self._capture_status)
        self._load(window.connection, True)
        if guided:
            self.show_setup_guide()

    def show_setup_guide(self):
        if self.setup_lesson is None:
            self._setup_intro.hide()
            self.setup_lesson = DialogGuide(self)
            self.layout().insertWidget(2, self.setup_lesson)
            self.setup_lesson.show()
        self._guide_connection()

    def _account_changed(self):
        self.key.clear()
        self.guide_account_confirmed = bool(self._account())
        self._update_controls()

    def _account(self):
        return self.accounts.currentData() or {}

    def _path(self):
        return self._account().get("path") or self.directory.text().strip()

    def _saved_key(self):
        account = self._account()
        current = self.info.get("account") or {}
        current_id = self.info.get("account_id") or (current.get("id") if isinstance(current, dict) else current)
        return bool(account.get("has_key") or (self.info.get("has_key") and (account.get("id") == current_id or not current_id)))

    def _update_controls(self):
        if self._saved_key():
            self.key.setPlaceholderText("已有本机密钥，留空即可使用")
        else:
            self.key.setPlaceholderText("粘贴 64 位十六进制密钥")
        self.connect.setEnabled(not self.busy and bool(self._path()) and (self._saved_key() or bool(self.key.text().strip())))
        can_cancel = self.capturing and hasattr(self.service, "cancel_capture")
        self.capture.setEnabled(can_cancel or (not self.busy and bool(self._path())))
        self.capture.setText("取消捕获" if can_cancel else "捕获密钥")
        self.detect.setEnabled(not self.busy)
        self.browse.setEnabled(not self.busy)
        self.accounts.setEnabled(not self.busy)
        self._guide_connection()

    def _guide_connection(self):
        lesson = self.setup_lesson
        if lesson is None:
            return
        if self.capturing:
            lesson.step('03 / 04 · 等待微信登录', '请完全退出微信，再重新打开并登录刚选的账号。获取成功后会自动验证。', self.state)
        elif self.busy:
            lesson.step('正在处理', '完成后继续当前步骤。若出现错误，可按下方状态提示重试。', self.state)
        elif not self._account():
            lesson.step('01 / 04 · 检测数据库', '先点「检测」。如果没有找到账号，用「浏览」选微信文件目录，再检测一次。',
                        self.detect, self.browse)
        elif not self.guide_account_confirmed:
            def confirmed():
                self.guide_account_confirmed = True
                self._guide_connection()
            lesson.step('02 / 04 · 确认微信账号', '在下拉框里选这次要连接的账号。只有一个账号时，确认当前项即可。',
                        self.accounts, action=('确认当前账号', confirmed))
        elif not self.key.text().strip() and not self._saved_key():
            lesson.step('03 / 04 · 获取数据库密钥', '点「捕获密钥」后重新登录微信。已持有密钥时，也可以直接粘贴到密钥框。',
                        self.capture, self.key)
        else:
            lesson.step('04 / 04 · 验证连接', '点「连接数据库」。验证成功后会回到主界面继续教程。', self.connect)

    def _load(self, info, set_directory=False):
        self.info = info or {}
        self.guide_account_confirmed = False
        if set_directory:
            self.directory.setText(str(self.info.get("data_dir") or ""))
        current = self.info.get("account") or {}
        current_id = self.info.get("account_id") or (current.get("id") if isinstance(current, dict) else current)
        self.accounts.blockSignals(True)
        self.accounts.clear()
        for account in self.info.get("accounts", []):
            self.accounts.addItem(str(account.get("label") or account.get("id") or ""), account)
            if account.get("id") == current_id:
                self.accounts.setCurrentIndex(self.accounts.count() - 1)
        self.accounts.blockSignals(False)
        if self.info.get("connected"):
            message = "当前账号已连接。可在这里切换微信账号。"
        elif self.accounts.count():
            message = "已发现本地账号。可使用已保存的密钥，也可重新捕获。"
        else:
            message = "暂未发现数据库。可手动选择包含 db_storage 的微信账号目录。"
        self.state.setText(message)
        self._update_controls()

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "选择微信数据目录", self.directory.text())
        if path:
            self.directory.setText(path)
            self._detect()

    def _detect(self):
        path = self.directory.text().strip()
        self._run("检测微信目录", lambda: self.service.discover(path), lambda info: self._load(info, True))

    def _reveal(self):
        show = self.key.echoMode() == QLineEdit.EchoMode.Password
        self.key.setEchoMode(QLineEdit.EchoMode.Normal if show else QLineEdit.EchoMode.Password)
        self.reveal.setText("隐藏" if show else "显示")

    def _capture(self):
        if self.capturing and hasattr(self.service, "cancel_capture"):
            self.service.cancel_capture()
            self.state.setText("正在停止捕获…")
            return
        path = self._path()
        self.state.setText("等待微信登录。请完全退出微信，再重新打开并登录。")
        self.capturing = True
        self.capture_monitor.start()
        self._run("捕获微信密钥", lambda: self.service.capture_key(path), self._captured)

    def _capture_status(self):
        stage = getattr(self.service, "capture_stage", "")
        if self.capturing and stage:
            self.state.setText(stage)

    def _finish_capture(self):
        self.capturing = False
        self.capture_monitor.stop()

    def _captured(self, key):
        self._finish_capture()
        if key:
            self.key.setText(key)
            self.state.setText("密钥捕获成功，正在验证连接。")
            self._connect()
        else:
            self.state.setText("未捕获到密钥。请完整退出并重新登录微信后重试。")

    def _connect(self):
        path, key = self._path(), self.key.text().strip()
        self.state.setText("正在打开本机数据库…")
        self._run("连接微信数据库", lambda: self.service.connect(path, key), self._connected)

    def _connected(self, info):
        self.window.apply_connection(info)
        self.key.clear()
        self.accept()

    def _run(self, title, fn, callback):
        def finished(value):
            self.busy = False
            self._update_controls()
            callback(value)

        def failed(description):
            self._finish_capture()
            self.busy = False
            self.state.setText(description)
            self._update_controls()

        self.busy = True
        self._update_controls()
        if not self.window.run(title, fn, finished, "connection", failed):
            failed("正在处理另一项微信操作，请稍后重试。")

    def reject(self):
        if not self.busy:
            super().reject()


@dataclass(slots=True)
class _BrowserLogin:
    channel: str
    deadline: float
    account: str = ''


class ApiDialog(QDialog):
    _choices = (
        ("第三方应用模型", "ofm_standalone"),
        ("DeepSeek 官方 API", "deepseek"),
        ("自定义兼容接口", "custom"),
    )
    _instructions = {
        "ofm_standalone": "在系统浏览器授权，模型使用所选平台的个人额度。测试会发送一条简短的模型请求。",
        "deepseek": "使用 DeepSeek API Key。测试只发送一条验证请求。",
        "custom": "填写支持工具调用的兼容接口。测试只发送一条验证请求。",
    }

    def __init__(self, window, settings, *, guided=False):
        super().__init__(window)
        self.window = window
        self.service = window.service
        self.settings = settings
        self.drafts = {}
        self.previous = ""
        self.ofm_login = None
        self._ofm_accounts = {}
        self._ofm_wanted = {}
        self._model_names = {}
        self.setup_lesson = None
        self.guide_method_confirmed = not guided
        self.guide_platform_confirmed = None
        self.guide_api_confirmed = None
        self.guide_tested = None
        self.guide_goal = ''
        self.route_progress = None
        self._route_lesson_connected = False
        self.guide_backup_added = False
        self.ofm_timer = QTimer(self)
        self.ofm_timer.setInterval(2500)
        self.ofm_timer.timeout.connect(self._poll_ofm_login)
        self.finished.connect(lambda _: self._end_ofm_login())
        self.setWindowTitle("AI 与接口")
        self.resize(622, 492)
        outer = box(self, margins=(24, 22, 24, 22), spacing=12)
        outer.addWidget(label("AI 与接口", "large"))
        current = settings.get('provider') or 'deepseek'
        current_name = dict((key, title) for title, key in self._choices).get(current, current)
        self.active_model_id = settings.get('model') or ''
        if current == 'ofm_standalone' and '/' in self.active_model_id:
            platform, _, _ = self.active_model_id.partition('/')
            current_name = OFM_STANDALONE_CHANNELS.get(platform, current_name)
        self.active_name = current_name
        self.active_label = label('', 'section', True)
        self._paint_active_model()
        outer.addWidget(self.active_label)
        outer.addWidget(label('点击「设为首位响应」后，下轮使用所选服务。网页登录和测试连接只验证所选服务。', 'muted', True))
        if guided:
            self.setup_lesson = DialogGuide(self)
            outer.addWidget(self.setup_lesson)

        pane, inner = card()
        self.form = QFormLayout()
        self.form.setSpacing(10)
        self.channels = {}
        self.method_choices = QWidget()
        choices = box(self.method_choices, horizontal=True, spacing=7)
        for text, key in self._choices:
            item = button(text, lambda _, channel=key: self._choose_provider(channel), "chip")
            item.setCheckable(True)
            self.channels[key] = item
            choices.addWidget(item, 1)
        inner.addWidget(self.method_choices)
        self.url = QLineEdit()
        self.model = QLineEdit()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.textChanged.connect(self._guide_ai)
        self.url.textChanged.connect(self._guide_ai)
        self.model.textChanged.connect(self._guide_ai)
        self.ofm_channel = Dropdown()
        for channel, name in OFM_STANDALONE_CHANNELS.items():
            self.ofm_channel.addItem(name, channel)
        self.ofm_channel.currentIndexChanged.connect(self._ofm_channel_changed)
        self.form.addRow("接口地址", self.url)
        self.form.addRow("模型", self.model)
        self.ofm_model = Dropdown()
        self.ofm_model.addItem("请选择账号模型", "")
        self.ofm_model.currentIndexChanged.connect(self._update_login_controls)
        self.form.addRow("登录平台", self.ofm_channel)
        self.form.addRow("账号模型", self.ofm_model)
        self.model_id = label('', 'small', True)
        self.form.addRow(self.model_id)
        self.form.addRow("访问凭证", self.key)
        inner.addLayout(self.form)

        setup = box(horizontal=True)
        self.guide = label("", "small", True)
        setup.addWidget(self.guide, 1)
        inner.addLayout(setup)
        account_actions = box(horizontal=True)
        account_actions.addStretch()
        self.login = button("登录账号", self._start_ofm_login, "primary", "link")
        self.cancel_login = button('取消等待', self._cancel_ofm_login, 'quiet')
        self.refresh_ofm = button("刷新模型清单", lambda: self._load_ofm(refresh=True), "quiet", "refresh")
        self.manage_accounts = button('账号池', self._show_accounts, 'quiet')
        account_actions.addWidget(self.manage_accounts)
        account_actions.addWidget(self.refresh_ofm)
        account_actions.addWidget(self.cancel_login)
        account_actions.addWidget(self.login)
        inner.addLayout(account_actions)
        self.status = label("", "small", True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.hide()
        inner.addWidget(self.status)
        outer.addWidget(pane)
        outer.addStretch()

        actions = box(horizontal=True)
        self.usage_button = button('用量与路由', self._show_ofm_usage, 'quiet', 'data')
        actions.addWidget(self.usage_button)
        self.route_button = button('备用路由', self._show_routes, 'quiet')
        actions.addWidget(self.route_button)
        actions.addStretch()
        actions.addWidget(button("关闭", self.reject, "quiet"))
        self.check = button("测试连接", lambda: self._run(False))
        self.add_backup = button('加入备用', lambda: self._run(False, backup=True), 'quiet')
        self.save = button("保存", lambda: self._run(True), "primary")
        self.guide_finish = button('完成 AI 配置', self.accept, 'chip')
        self.guide_finish.hide()
        actions.addWidget(self.check)
        actions.addWidget(self.add_backup)
        actions.addWidget(self.save)
        actions.addWidget(self.guide_finish)
        outer.addLayout(actions)

        active = settings.get("provider") or (
            "deepseek" if str(settings.get("base_url", "")).startswith("https://api.deepseek.com")
            or not settings.get("base_url") else "custom")
        self.active = active
        saved_model = settings.get("model") or ""
        platform = saved_model.partition('/')[0] if active == 'ofm_standalone' else settings.get('ofm_platform')
        self.ofm_channel.setCurrentIndex(max(0, self.ofm_channel.findData(platform)))
        initial = 'ofm_standalone' if platform in OFM_STANDALONE_CHANNELS and not settings.get('has_key') else active
        if guided and not settings.get('has_key'):
            initial = 'ofm_standalone'
        self._provider_changed(initial if initial in self.channels else 'deepseek')
        self._refresh_assistant_configuration()

    def _choose_provider(self, provider):
        self.guide_method_confirmed = True
        if provider != self.previous:
            self.guide_platform_confirmed = None
            self.guide_api_confirmed = None
            self.guide_tested = None
            self.guide_backup_added = False
        if provider == self.previous:
            self.channels[provider].setChecked(True)
            if provider == 'ofm_standalone' and not self._ofm_accounts.get(self.ofm_channel.currentData()):
                self._ofm_channel_changed()
            self._guide_ai()
        else:
            self._provider_changed(provider)

    def _values(self):
        if self.previous == "ofm_standalone":
            return "", self.ofm_model.currentData() or "", ""
        return tuple(widget.text().strip() for widget in (self.url, self.model, self.key))

    def _paint_active_model(self):
        name = self.active_model_id
        if self.settings.get('provider') == 'ofm_standalone':
            name = display_model(name, self._model_names)
        self.active_label.setText(f'已设为首选 {self.active_name} · {name}'
                                  if self.settings.get('has_key') else '当前尚未启用 AI 服务')

    def _provider_changed(self, provider):
        if provider != 'ofm_standalone' and self.ofm_login:
            self._end_ofm_login()
        if self.previous:
            self.drafts[self.previous] = self._values()
        prior, self.previous = self.previous, provider
        for key, item in self.channels.items():
            item.setChecked(key == provider)
        ofm = provider == "ofm_standalone"
        stored = self.settings if provider == self.active else self.settings.get('configured', {}).get(provider, {})
        default_url = "https://api.deepseek.com" if provider == "deepseek" else ""
        default_model = "deepseek-flash" if provider == "deepseek" else ""
        url, model, key = self.drafts.get(provider, (
            stored.get('base_url') or default_url,
            stored.get('model') or default_model,
            "",
        ))
        self.url.setText(url)
        self.url.setReadOnly(provider == "deepseek")
        self.model.setText(model)
        self.model.setPlaceholderText("填写支持工具调用的模型")
        self.key.setText(key)
        self.key.setPlaceholderText("留空保留已保存凭证" if stored.get('has_key')
                                    else "粘贴 API Key")
        self.form.setRowVisible(self.url, not ofm)
        self.form.setRowVisible(self.model, not ofm)
        self.form.setRowVisible(self.ofm_channel, ofm)
        self.form.setRowVisible(self.ofm_model, ofm)
        self.form.setRowVisible(self.key, not ofm)
        self.guide.setText(self._instructions[provider])
        self.save.setText('设为首位响应')
        self.status.hide()
        if ofm and provider != prior and self.guide_method_confirmed:
            self._ofm_channel_changed(preferred=model)
        self._update_login_controls()

    def _ofm_channel_changed(self, *_args, preferred=""):
        if self.previous != "ofm_standalone" or not self.guide_method_confirmed:
            return
        channel = self.ofm_channel.currentData()
        if self.ofm_login and self.ofm_login.channel != channel:
            self._end_ofm_login()
        note = self._instructions["ofm_standalone"]
        if channel in ("trae", "qodercn"):
            note += " 此渠道已开放网页登录，个人积分扣费尚待实测。"
        self.guide.setText(note)
        existing = self.ofm_model.currentData() or ''
        if existing:
            self._ofm_wanted[existing.partition('/')[0]] = existing
        self.ofm_model.clear()
        self.ofm_model.addItem("请选择账号模型", "")
        self._update_login_controls()
        QTimer.singleShot(0, lambda: self._load_ofm(preferred) if self.ofm_channel.currentData() == channel else None)

    def _update_login_controls(self, *_):
        ofm = self.previous == "ofm_standalone"
        self.login.setVisible(ofm)
        self.cancel_login.setVisible(ofm and self.ofm_login is not None)
        self.refresh_ofm.setVisible(ofm)
        self.manage_accounts.setVisible(ofm)
        model_id = self.ofm_model.currentData() or ''
        self.form.setRowVisible(self.model_id, ofm and bool(model_id))
        self.model_id.setText(f'模型 ID · {model_id.partition("/")[2]}')
        self.ofm_model.setToolTip(model_id)
        signed_in = self._ofm_accounts.get(self.ofm_channel.currentData())
        self.login.setText('添加账号' if signed_in else '登录账号')
        self.login.setEnabled(self.ofm_login is None)
        allowed = not ofm or bool(self.ofm_model.currentData())
        self.save.setEnabled(allowed)
        self.check.setEnabled(allowed)
        self.add_backup.setEnabled(allowed and bool(self.settings.get('has_key')))
        self._guide_ai()

    def start_route_guide(self, goal, progress=None):
        self.route_progress = progress
        if self.guide_goal == goal and self.setup_lesson is not None:
            self._route_step(self.setup_lesson.heading.text(), self.setup_lesson.detail.text())
            return
        self.guide_goal = goal
        self.guide_backup_added = False
        if self.setup_lesson is None:
            self.setup_lesson = DialogGuide(self)
            self.layout().insertWidget(3, self.setup_lesson)
        if not self._route_lesson_connected:
            self.setup_lesson.step_changed.connect(self._route_step)
            self._route_lesson_connected = True
        self.guide_method_confirmed = goal == 'manage'
        self._guide_ai()

    def _route_step(self, heading, detail):
        if self.route_progress:
            self.route_progress(heading, detail)

    def _route_activity(self, heading, detail):
        current = self.setup_lesson.heading.text() if self.setup_lesson else ''
        counter, separator, _ = current.partition(' · ')
        if separator and ' / ' in counter:
            heading = f'{counter} · {heading}'
        self._route_step(heading, detail)

    def _guide_ai(self, *_):
        lesson = self.setup_lesson
        if lesson is None or not hasattr(self, 'save') or not self.previous:
            return
        if self.guide_backup_added:
            lesson.step('第 4 / 4 步 · 已完成', '备用模型已保存。可以结束引导，或打开「备用路由」核对顺序。', self.guide_finish)
            return
        if self.guide_goal == 'manage':
            lesson.step('第 1 / 2 步 · 打开备用路由', '点「备用路由」查看当前顺序。', self.route_button)
            return
        if self.guide_goal == 'backup' and self.guide_method_confirmed:
            _, model, _ = self._values()
            if model and self.previous == self.active and model == self.active_model_id:
                lesson.step('第 2 / 4 步 · 选择另一个模型', '当前选中的是首位模型。选择一个不同的模型，或切换到另一个平台，再测试连接。',
                            self.ofm_model if self.previous == 'ofm_standalone' else self.model, self.method_choices)
                return
        if not self.guide_method_confirmed:
            text = ('请选择备用模型所属的配置方式，再选一个和首位不同的模型。现有首位设置可以继续使用。'
                    if self.guide_goal == 'backup' else
                    '请点击要使用的方式。推荐用第三方应用模型在浏览器授权。已有 DeepSeek API Key 或兼容接口时，也可以继续使用对应的配置。')
            lesson.step('第 1 / 4 步 · 选择配置方式', text, self.method_choices)
        elif self.previous == 'ofm_standalone':
            platform = self.ofm_channel.currentData()
            if self.guide_platform_confirmed != platform:
                def confirmed():
                    self.guide_platform_confirmed = platform
                    self._guide_ai()
                lesson.step('第 2 / 4 步 · 选择登录平台', '从 WorkBuddy 国内版、TRAE 或 QoderCN 中选择，然后确认。',
                            self.ofm_channel, action=('确认所选平台', confirmed))
            elif self.ofm_login:
                lesson.step('第 2 / 4 步 · 在浏览器授权', '在浏览器完成授权后回到这里。关掉网页后，可取消等待或直接换平台。', self.status)
            elif not self._ofm_accounts.get(platform):
                lesson.step('第 2 / 4 步 · 打开网页登录', '点「登录账号」。软件会打开系统浏览器；在网页里授权，无需手填令牌。', self.login)
            elif not self.ofm_model.currentData():
                ready = self.ofm_model.count() > 1
                lesson.step('第 2 / 4 步 · 选择账号模型',
                            '在下拉框选一个可用模型。' if ready else '正在读取可用模型。如果列表仍为空，可点「刷新模型清单」。',
                            self.ofm_model if ready else self.refresh_ofm)
            elif self.guide_tested != (self.previous, self._values()):
                lesson.step('第 3 / 4 步 · 测试连接', '点「测试连接」。软件会发一条验证请求，等页面显示已验证工具调用。失败时请重试或选择另一个模型。', self.check)
            else:
                self._guide_save_step()
        else:
            key_present = bool(self.key.text().strip()) or bool(
                (self.settings if self.previous == self.active else
                 self.settings.get('configured', {}).get(self.previous, {})).get('has_key'))
            if self.previous == 'custom' and not (self.url.text().strip() and self.model.text().strip()):
                lesson.step('第 2 / 4 步 · 填写兼容接口', '填写接口地址和模型名，再填 API Key。', self.url, self.model)
            elif not key_present:
                lesson.step('第 2 / 4 步 · 填写 API Key', '把供应商发给你的 API Key 粘贴到「访问凭证」。', self.key)
            elif self.guide_api_confirmed != self._values():
                def confirmed():
                    self.guide_api_confirmed = self._values()
                    self._guide_ai()

                title = '核对 DeepSeek 配置' if self.previous == 'deepseek' else '核对兼容接口'
                credential = ('访问凭证留空时会使用已保存的 API Key。'
                              if not self.key.text().strip() else '测试时会使用当前填写的 API Key。')
                lesson.step(f'第 2 / 4 步 · {title}', f'核对接口地址和模型。{credential}确认后再测试连接。',
                            self.url, self.model, self.key, action=('确认当前配置', confirmed))
            elif self.guide_tested != (self.previous, self._values()):
                lesson.step('第 3 / 4 步 · 测试连接', '点「测试连接」发送一条验证请求，确认当前模型可调用。', self.check)
            else:
                self._guide_save_step()

    def _guide_save_step(self):
        if self.guide_goal == 'backup':
            self.setup_lesson.step('第 4 / 4 步 · 加入备用', '测试通过。点「加入备用」保存这个备用模型。', self.add_backup)
        else:
            self.setup_lesson.step('第 4 / 4 步 · 设为首位响应', '测试通过。点「设为首位响应」保存，之后的分析会优先使用这个模型。', self.save)

    def _show_routes(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('备用路由')
        dialog.resize(558, 409)
        layout = box(dialog, margins=(22, 19, 22, 19), spacing=10)
        layout.addWidget(label('备用路由', 'large'))
        layout.addWidget(label('首选模型可用时优先使用。同平台先由账号池选择有额度的账号，模型不可用时再按此顺序切换。', 'muted', True))
        layout.addWidget(label('在接口页选择模型后点「加入备用」。路由中的服务都可能接收本轮分析资料，并使用各自额度。', 'small', True))
        lesson = DialogGuide(dialog) if self.guide_goal == 'manage' else None
        if lesson is not None:
            layout.addWidget(lesson)
            lesson.step_changed.connect(self._route_step)
        listing = QListWidget()
        layout.addWidget(listing, 1)
        routes = list(self.service.backup_routes())

        def render(selected=0):
            listing.clear()
            for index, route in enumerate(routes, 1):
                model = route['model']
                provider = route['provider']
                if provider == 'ofm_standalone':
                    channel, _, _ = model.partition('/')
                    name = OFM_STANDALONE_CHANNELS.get(channel, channel)
                    model = display_model(model, self._model_names)
                else:
                    name = dict((key, title) for title, key in self._choices)[provider]
                listing.addItem(f'{index}    {name} · {model}')
            listing.setCurrentRow(min(selected, len(routes) - 1))

        def move(by):
            source = listing.currentRow()
            if source < 0:
                return
            if by == 0:
                routes.pop(source)
            elif 0 <= source + by < len(routes):
                routes[source], routes[source + by] = routes[source + by], routes[source]
            else:
                return
            render(max(source + by, 0))
            if lesson is not None:
                lesson.step('第 2 / 2 步 · 保存顺序', '顺序已在列表中调整。确认无误后，点「保存顺序」。', save_order)

        render()
        tools = box(horizontal=True)
        tools.addWidget(button('上移', lambda: move(-1), 'quiet'))
        tools.addWidget(button('下移', lambda: move(1), 'quiet'))
        tools.addWidget(button('移出备用', lambda: move(0), 'quiet'))
        tools.addStretch()
        cancel = button('取消', dialog.reject, 'quiet')
        save_order = button('保存顺序', dialog.accept, 'primary')
        tools.addWidget(cancel)
        tools.addWidget(save_order)
        layout.addLayout(tools)
        if lesson is not None:
            if routes:
                lesson.step('第 1 / 2 步 · 检查备用顺序', '选中一个模型，用「上移」或「下移」调整优先级，再保存顺序。', listing)
            else:
                lesson.step('第 1 / 2 步 · 还没有备用模型', '返回「AI 与接口」选择其他模型，测试通过后点「加入备用」。', cancel)
        def finished(result):
            if result == QDialog.DialogCode.Accepted:
                def saved(_):
                    self._show_status('备用顺序已保存。')
                    if lesson is not None:
                        self._route_step('第 2 / 2 步 · 已完成', '备用顺序已保存。')

                def save_failed(message):
                    self._show_status(message)
                    if lesson is not None:
                        self._route_step('第 2 / 2 步 · 保存顺序失败', message)

                self.window.run('', lambda: self.service.save_backup_routes(routes),
                                saved, 'ofm-route-save', save_failed)
            elif lesson is not None:
                self._route_step('已返回 AI 与接口', '这次调整未保存。可以重新打开「备用路由」。')
        if hasattr(self.window, 'present_panel'):
            self.window.present_panel(dialog, finished)
        else:
            finished(dialog.exec())

    def _show_status(self, message):
        if self.isVisible():
            self.status.setText(message)
            self.status.show()

    def _show_accounts(self):
        channel = self.ofm_channel.currentData()
        dialog = QDialog(self)
        dialog.setWindowTitle(f'{OFM_STANDALONE_CHANNELS[channel]} · 账号池')
        dialog.resize(515, 340)
        layout = box(dialog, margins=(22, 19, 22, 19), spacing=10)
        layout.addWidget(label('账号池', 'large'))
        status = label('正在读取已授权账号…', 'muted', True)
        layout.addWidget(status)
        listing = QListWidget()
        layout.addWidget(listing, 1)
        rows = []
        changed = False
        actions = box(horizontal=True)
        toggle = button('启用 / 停用', lambda: set_enabled(), 'quiet')
        toggle.setEnabled(False)
        actions.addWidget(toggle)
        actions.addStretch()
        actions.addWidget(button('关闭', dialog.accept, 'quiet'))
        layout.addLayout(actions)

        def render(data):
            if not dialog.isVisible():
                return
            rows[:] = data
            listing.clear()
            for count, row in enumerate(rows, 1):
                nickname = row.get('nickname')
                name = nickname if nickname and nickname != row['id'] else f'账号 {count}'
                listing.addItem(f"{name}    ·    {'已启用' if row.get('enabled', True) else '已停用'}")
            listing.setCurrentRow(0 if rows else -1)
            toggle.setEnabled(bool(rows))
            status.setText(f'{len(rows)} 个已授权账号。可在平台设置里点「添加账号」。')

        def reload():
            self.window.run('', lambda: self.service.ofm_standalone.accounts(channel, include_disabled=True),
                            render, f'ofm-accounts:{id(dialog)}', status.setText)

        def set_enabled():
            nonlocal changed
            at = listing.currentRow()
            if at < 0:
                return
            row = rows[at]
            changed = True
            toggle.setEnabled(False)
            def failed(message):
                status.setText(message)
                toggle.setEnabled(True)
            def update_account():
                self.service.ofm_standalone.set_account_enabled(channel, row['id'], not row.get('enabled', True))
                invalidate = getattr(self.service, 'invalidate_assistant_platform', None)
                if invalidate:
                    invalidate(channel)
            def updated(_):
                self._refresh_assistant_configuration()
                reload()
            self.window.run('', update_account, updated, 'ofm-account-update', failed)

        QTimer.singleShot(0, reload)
        def finished(_):
            if changed:
                self._load_ofm()
        if hasattr(self.window, 'present_panel'):
            self.window.present_panel(dialog, finished)
        else:
            finished(dialog.exec())

    def _load_ofm(self, preferred="", *, refresh=False):
        provider = self.previous
        if provider != "ofm_standalone":
            return
        selected_channel = self.ofm_channel.currentData()
        wanted = preferred or self.ofm_model.currentData() or self._ofm_wanted.get(selected_channel, '')
        self.refresh_ofm.setEnabled(False)
        self.status.setText("正在读取可用模型…")
        self.status.show()

        def finish(message):
            self.refresh_ofm.setEnabled(True)
            if self.isVisible() and self.previous == provider and selected_channel == self.ofm_channel.currentData():
                self.status.setText(message)
                self.status.show()

        def show(data):
            if not self.isVisible() or self.previous != provider or selected_channel != self.ofm_channel.currentData():
                self.refresh_ofm.setEnabled(True)
                return
            accounts, models, model_error, names = data
            self._ofm_accounts[selected_channel] = accounts
            self._model_names.update(names)
            self._paint_active_model()
            self.ofm_model.clear()
            self.ofm_model.addItem("请选择账号模型", "")
            models = [model for model in models if accounts and model.partition('/')[0] == selected_channel]
            for model in models:
                self.ofm_model.addItem(display_model(model, self._model_names), model)
                self.ofm_model.setItemData(self.ofm_model.count() - 1, model, Qt.ItemDataRole.ToolTipRole)
            self.ofm_model.setCurrentIndex(max(0, self.ofm_model.findData(wanted)))
            if accounts:
                self.service.remember_ofm_platform(selected_channel)
                message = f'已登录 {len(accounts)} 个账号 · {len(models)} 个模型'
                if not models:
                    message += ' · 可点刷新模型清单'
            else:
                message = '当前平台没有已授权账号'
            if self.ofm_login is None:
                finish(message + (f' · {model_error}' if model_error else ''))
            else:
                self.refresh_ofm.setEnabled(True)
            self._update_login_controls()

        def load():
            ofm = self.service.ofm_standalone
            accounts = ofm.accounts(selected_channel)
            try:
                models = ofm.models(refresh=refresh)
                if not refresh and accounts and not any(model.startswith(selected_channel + '/') for model in models):
                    models = ofm.models(refresh=True)
                names = ofm.model_names(selected_channel) if accounts and hasattr(ofm, 'model_names') else {}
                return accounts, models, '', names
            except RuntimeError as exc:
                return accounts, [], str(exc), {}

        if not self.window.run("", load, show, f'ofm-models:{id(self)}:{selected_channel}', finish):
            finish("正在读取模型清单。")

    def _show_ofm_usage(self):
        open_usage_dashboard(self, self.window)

    def _start_ofm_login(self):
        if self.previous != 'ofm_standalone' or self.ofm_login is not None:
            return
        channel = self.ofm_channel.currentData()
        attempt = self.ofm_login = _BrowserLogin(channel, monotonic() + 600)
        self.status.setText("正在准备网页登录…")
        self.status.show()
        self._update_login_controls()
        self.ofm_timer.start()

        def start(result):
            if self.ofm_login is not attempt or not self.isVisible():
                return
            account, url = result
            if not QDesktopServices.openUrl(QUrl(url)):
                failed("未能打开系统浏览器。")
                return
            attempt.account = account
            attempt.deadline = monotonic() + 600
            self.status.setText('请在浏览器完成授权。网页已关闭时，可取消等待或换平台。')

        def failed(message):
            if self.ofm_login is attempt:
                self._end_ofm_login(message)

        def prepare():
            try:
                return self.service.ofm_standalone.login(channel), ''
            except (RuntimeError, ValueError, OSError) as exc:
                return None, str(exc)

        def prepared(reply):
            result, error = reply
            if result is None:
                failed(error or '暂时无法发起网页登录，请重试。')
            else:
                start(result)

        if not self.window.run('', prepare, prepared, f'ofm-login:{id(attempt)}', failed):
            failed('暂时无法发起网页登录，请重试。')

    def _end_ofm_login(self, message=''):
        self.ofm_timer.stop()
        self.ofm_login = None
        self._update_login_controls()
        if message:
            self.status.setText(message)
            self.status.show()
            self._route_step('网页登录', message)

    def _cancel_ofm_login(self):
        self._end_ofm_login('已取消等待。可重新登录或选择其他平台。')

    def _poll_ofm_login(self):
        attempt = self.ofm_login
        if attempt is None:
            return
        if monotonic() >= attempt.deadline:
            self._end_ofm_login('网页登录等待超时，可重试或换平台。')
            return
        job = f'ofm-login:{id(attempt)}'
        if not attempt.account or job in self.window.jobs:
            return

        def poll():
            try:
                return self.service.ofm_standalone.login_status(attempt.channel, attempt.account)
            except RuntimeError:
                return None

        def show(result):
            if self.ofm_login is not attempt or not result or not result.get('done'):
                return
            if result.get('success'):
                self._end_ofm_login('授权已完成，正在读取模型。')
                self._load_ofm(refresh=True)
            else:
                self._end_ofm_login('该账号未完成授权，可重试或换平台。')

        self.window.run('', poll, show, job)

    def _run(self, saving, *, backup=False):
        provider = self.previous
        url, model, key = self._values()
        if provider in ("deepseek", "custom") and not (url and model):
            self.status.setText("请填写接口地址和模型名。")
            self.status.show()
            return
        if self.setup_lesson and (saving or backup) and self.guide_tested != (provider, (url, model, key)):
            self.status.setText('请先点「测试连接」，等测试通过后再保存这个模型。')
            self.status.show()
            return
        if not (saving or backup):
            self.guide_tested = None
        for control in (self.check, self.save, self.login, self.add_backup, *self.channels.values()):
            control.setEnabled(False)
        self.status.setText('保存设置中…' if saving or backup else '发送一条验证请求…')
        self.status.show()
        self._route_activity('正在保存设置' if saving or backup else '正在测试连接',
                         '等软件返回结果，这一步会自动继续。')

        def end(message):
            self.status.setText(message)
            for control in (self.check, self.save, self.login, self.add_backup, *self.channels.values()):
                control.setEnabled(True)
            self._update_login_controls()

        def success(result):
            if saving:
                self.key.clear()
                self.drafts.clear()
                self.settings = result
                self.active = provider
                self.active_model_id = result.get('model', model)
                self.active_name = dict((key, title) for title, key in self._choices)[provider]
                self._paint_active_model()
                end('已设为首位响应。可切换另一个模型，测试后点「加入备用」，再到「备用路由」调整顺序。')
                if self.setup_lesson:
                    self.setup_lesson.step('第 4 / 4 步 · AI 已接通', '首位模型已保存。可以完成配置，或另行添加备用模型。', self.guide_finish)
                self.window.auto_refresh()
            elif backup:
                self.guide_backup_added = self.guide_goal == 'backup'
                self.key.clear()
                end('已加入备用路由。可打开「备用路由」调整顺序。')
            else:
                self.guide_tested = (provider, (url, model, key))
                end(str((result or {}).get("message") or "连接成功，已验证工具调用。"))
                self._guide_ai()
            self._refresh_assistant_configuration()

        method = self.service.add_backup_api if backup else self.service.save_api if saving else self.service.test_api
        def failed(message):
            end(message)
            self._route_activity('保存设置失败' if saving or backup else '测试连接失败',
                             f'{message} 可以修正当前设置后重试。')
            self._refresh_assistant_configuration()
        if not self.window.run(
            '保存接口设置' if saving or backup else '测试接口',
            lambda: method(url, model, key, provider=provider),
            success, "api", failed,
        ):
            end("正在处理另一项接口设置，请稍后重试。")

    def _refresh_assistant_configuration(self):
        ready = getattr(self.window, 'assistant_ready', None)
        self.guide_finish.setVisible(bool(self.setup_lesson and ready and ready()))
        refresh = getattr(self.window, 'refresh_assistant_readiness', None)
        if refresh:
            refresh()
