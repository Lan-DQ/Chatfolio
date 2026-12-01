"""Model usage, account balances, and live analysis details."""
from datetime import datetime

from PySide6.QtCore import QDate, QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QDateEdit, QDialog, QHeaderView, QLayout, QTableWidget, QTableWidgetItem, QWidget

from gui.desktop_appearance import palette, reduce_motion
from gui.desktop_progress import analysis_model_text, lane_caption, last_request_caption
from gui.desktop_widgets import box, button, card, empty_layout, label, scroll
from workspace_dashboard import CHINA, NAMES, build_dashboard, dashboard_wallets, provider_model


_PURPOSE_NAMES = {'assistant': 'AI 助手', 'analysis': '追踪分析', 'test': '连接测试'}


def _number(value):
    return f'{value:,.2f}'.rstrip('0').rstrip('.') if value is not None else '未回报'


def _seconds(seconds):
    if seconds is None:
        return '历史未记录'
    if seconds < 60:
        return f'{seconds:.1f} 秒'
    minutes, remain = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours} 小时 {minutes} 分' if hours else f'{minutes} 分 {remain} 秒'


def _short_tokens(value):
    return f'{value / 1_000_000:.1f}M' if value >= 1_000_000 else f'{value / 1000:.1f}k' if value >= 1000 else str(value)


class TokenTrend(QWidget):
    selected = Signal(str)

    def __init__(self):
        super().__init__()
        self.entries = []
        self.hover = -1
        self.growth = 1.0
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(260)
        self.animation.setStartValue(0.1)
        self.animation.setEndValue(1.0)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self._animate)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(150)
        self.setAccessibleName('近十四天 Token 用量趋势')

    def set_entries(self, entries):
        items = sorted(entries.items())
        changed_day = items and (not self.entries or items[-1][0] != self.entries[-1][0])
        self.entries = items
        if changed_day and not reduce_motion():
            self.animation.stop()
            self.animation.start()
        else:
            self.growth = 1.0
        self.update()

    def _animate(self, progress):
        self.growth = progress
        self.update()

    def _rect(self):
        return QRectF(48, 16, self.width() - 62, self.height() - 49)

    def _at(self, x):
        area = self._rect()
        return int((x - area.left()) / area.width() * len(self.entries)) if area.left() <= x < area.right() else -1

    def mouseMoveEvent(self, event):
        index = self._at(event.position().x())
        if index != self.hover:
            self.hover = index
            self.update()
        if 0 <= index < len(self.entries):
            day, tokens = self.entries[index]
            self.setToolTip(f'{day} · {tokens:,} Token')
        else:
            self.setToolTip('')

    def leaveEvent(self, event):
        self.hover = -1
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        index = self._at(event.position().x())
        if event.button() == Qt.MouseButton.LeftButton and 0 <= index < len(self.entries):
            self.selected.emit(self.entries[index][0])

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.entries:
            painter.setPen(QColor(palette()['muted']))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, '等待账本数据')
            return
        colors = palette()
        area = self._rect()
        maximum = max((num for _, num in self.entries), default=0)
        maximum = maximum or 1
        for coefficient in (0, 0.5, 1):
            y = area.bottom() - area.height() * coefficient
            painter.setPen(QPen(QColor(colors['line']), 1))
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            painter.setPen(QColor(colors['muted']))
            painter.drawText(QRectF(0, y - 9, 42, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             _short_tokens(round(maximum * coefficient)))
        slot = area.width() / len(self.entries)
        for index, (day, value) in enumerate(self.entries):
            is_selected = index in (len(self.entries) - 1, self.hover)
            center = area.left() + slot * (index + 0.5)
            h = max(2, area.height() * value / maximum * self.growth)
            width = min(34, slot * 0.61)
            tint = QColor(colors['accent'])
            if not is_selected:
                tint.setAlpha(160)
            fill = QLinearGradient(center, area.bottom() - h, center, area.bottom())
            fill.setColorAt(0, tint)
            fill.setColorAt(1, QColor(colors['link'] if is_selected else colors['wash']))
            painter.setBrush(fill)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(center - width / 2, area.bottom() - h, width, h), 4, 4)
            painter.setPen(QColor(colors['text'] if is_selected else colors['muted']))
            painter.drawText(QRectF(center - slot / 2, area.bottom() + 7, slot, 20), Qt.AlignmentFlag.AlignCenter,
                             day[5:].replace('-', '/'))


class DateField(QDateEdit):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(palette()['link']), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        x, y = self.width() - 14, self.height() / 2
        painter.drawLine(QPointF(x - 4, y - 2), QPointF(x, y + 2))
        painter.drawLine(QPointF(x, y + 2), QPointF(x + 4, y - 2))


def _total_tokens(rows):
    return sum(row.get('input_tokens', 0) + row.get('output_tokens', 0) for row in rows)


def _purpose_tokens(usage, suffix=''):
    requests = usage.get('requests', 0)
    if requests and requests == usage.get('unreported_requests'):
        return '未回报'
    return f"{usage.get('total_tokens', 0):,}{suffix}"


def _data_row(layout, title, description, tail=''):
    frame, row = card('rowCard', horizontal=True, margins=(13, 9, 13, 9), spacing=14)
    text = box(spacing=3)
    text.addWidget(label(title, '', True))
    if description:
        text.addWidget(label(description, 'small', True))
    row.addLayout(text, 1)
    if tail:
        row.addWidget(label(tail, 'badge'))
    layout.addWidget(frame)


def _model_table(rows):
    headers = ('模型', '输入', '输出', '缓存读取', '请求', '失败', '生成速度', '平均首字', '端到端输出')
    table = QTableWidget(len(rows), len(headers))
    table.setObjectName('usageTable')
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    table.verticalHeader().setDefaultSectionSize(34)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    table.setFixedHeight(32 + 34 * min(len(rows), 9) + 6)
    table.setAccessibleName('模型用量明细')
    for index, row in enumerate(rows):
        speed = row.get('speed')
        first = row.get('first_ms')
        local_speed = row.get('request_speed')
        data = (row['name'], f"{row.get('input_tokens', 0):,}", f"{row.get('output_tokens', 0):,}",
                f"{row.get('cache_hit_tokens', 0):,}", f"{row.get('requests', 0):,}",
                f"{row['failed']:,}" if 'failed' in row else '历史未记录',
                '未回报' if speed is None else f'{speed:.1f} /秒',
                '未回报' if first is None else f'{first / 1000:.2f} 秒',
                '历史未记录' if local_speed is None else f'{local_speed:.1f} /秒')
        missing = row.get('unreported_requests', 0)
        if missing and missing == row.get('requests'):
            data = (data[0], '未回报', '未回报', '未回报', *data[4:])
        hint = [row['model'], row['source']]
        if purposes := row.get('local_purposes'):
            hint.extend(f"{name} {_purpose_tokens(purposes[key], ' Token')}"
                        for key, name in _PURPOSE_NAMES.items() if key in purposes)
        if missing:
            hint.append(f'{missing:,} 次请求未回报 Token')
        if 'duration' in row:
            hint.append('工作台采集耗时 ' + _seconds(row['duration']))
        for column, value in enumerate(data):
            cell = QTableWidgetItem(value)
            if column:
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            cell.setToolTip(' · '.join(hint))
            table.setItem(index, column, cell)
    p = palette()
    table.setStyleSheet(f"""
        QTableWidget {{ background:{p['panel']}; alternate-background-color:{p['paper']};
                         border:0; selection-background-color:{p['wash']}; selection-color:{p['text']}; }}
        QHeaderView::section {{ background:{p['wash']}; color:{p['muted']}; border:0;
                               padding:6px 5px; font-weight:600; }}
    """)
    return table


class UsageDialog(QDialog):
    def __init__(self, parent, window):
        super().__init__(parent)
        self.window = window
        self.service = window.service
        self.closed = False
        self.snapshot = None
        self.wallets = None
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle('用量与路由')
        self.resize(1070, 760)
        self.setMinimumSize(790, 480)
        outer = box(self, margins=(24, 20, 24, 17), spacing=12)

        heading, header = card('hero', horizontal=True, margins=(19, 14, 17, 14), spacing=15)
        titles = box(spacing=3)
        titles.addWidget(label('用量与路由', 'heroTitle'))
        titles.addWidget(label('北京时间 · 查看助手和分析用量、积分余额与路由状态', 'heroSub', True))
        header.addLayout(titles, 1)
        self.reload_button = button('刷新指标', self._refresh, 'heroButton', 'refresh')
        header.addWidget(self.reload_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(button('返回', self.reject, 'quiet'))
        outer.addWidget(heading)

        filter_bar = box(horizontal=True, spacing=6)
        filter_bar.addWidget(label('用量日期', 'muted'))
        previous_day = button('‹', lambda: self.date.setDate(self.date.date().addDays(-1)), 'chip')
        previous_day.setAccessibleName('前一天')
        filter_bar.addWidget(previous_day)
        self.date = DateField()
        self.date.setAccessibleName('用量日期')
        self.date.setDisplayFormat('yyyy-MM-dd')
        self.date.setCalendarPopup(True)
        self.date.setMinimumWidth(148)
        self.date.setStyleSheet('QDateEdit::drop-down { border:0; width:25px; }')
        self.date.setDate(self._today())
        self.date.setMaximumDate(self._today())
        self.date.setMinimumDate(self._today().addYears(-5))
        self.date.dateChanged.connect(self._load)
        filter_bar.addWidget(self.date)
        self.next_day = button('›', lambda: self.date.setDate(self.date.date().addDays(1)), 'chip')
        self.next_day.setAccessibleName('后一天')
        self.next_day.setEnabled(False)
        filter_bar.addWidget(self.next_day)
        filter_bar.addWidget(button('今天', lambda: self.date.setDate(self._today()), 'quiet'))
        filter_bar.addStretch()
        self.status = label('读取本机账本…', 'small')
        filter_bar.addWidget(self.status)
        self.live_link = button('实时处理', self._jump_to_live, 'quiet')
        filter_bar.addWidget(self.live_link)
        outer.addLayout(filter_bar)

        content = QWidget()
        sections = box(content, margins=(0, 0, 5, 4), spacing=12)
        sections.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self.summary = box(horizontal=True, spacing=9)
        self.tiles = {}
        for name in ('Token 合计', '请求与失败', '分析请求耗时', '分析整轮耗时'):
            tile, body = card(margins=(13, 10, 13, 10), spacing=3)
            body.addWidget(label(name, 'muted'))
            value = label('—', 'large')
            note = label('', 'small', True)
            body.addWidget(value)
            body.addWidget(note)
            self.tiles[name] = value, note
            self.summary.addWidget(tile, 1)
        sections.addLayout(self.summary)
        usage_purposes = self._section(sections, '按用途 · 工作台记录')
        purposes = box(horizontal=True, spacing=9)
        self.purpose_tiles = {}
        for key, name in _PURPOSE_NAMES.items():
            tile, body = card('rowCard', margins=(13, 9, 13, 9), spacing=3)
            body.addWidget(label(name, 'muted'))
            value, note = label('—', 'section'), label('', 'small', True)
            body.addWidget(value)
            body.addWidget(note)
            self.purpose_tiles[key] = value, note
            purposes.addWidget(tile, 1)
        usage_purposes.addLayout(purposes)
        self.purpose_scope = label('', 'small', True)
        usage_purposes.addWidget(self.purpose_scope)
        trend, graph = card(spacing=5)
        graph.addWidget(label('近 14 天 · Token 趋势', 'section'))
        self.trend = TokenTrend()
        self.trend.selected.connect(lambda day: self.date.setDate(QDate.fromString(day, 'yyyy-MM-dd')))
        graph.addWidget(self.trend)
        sections.addWidget(trend)
        self.models = self._section(sections, '供应商与模型')
        self.wallet_cards = self._section(sections, '平台积分')
        self.wallet_cards.addWidget(label('正在查询已授权平台的积分余额…', 'muted'))
        self.route_cards = self._section(sections, '路由与分析状态')
        self.live_area = self._section(sections, '实时处理')
        self.limit_cards = self._section(sections, '限流与恢复')
        sections.addStretch()
        self.scroll_area = scroll(content)
        outer.addWidget(self.scroll_area, 1)
        self.live_timer = QTimer(self)
        self.live_timer.setInterval(800)
        self.live_timer.timeout.connect(self._paint_live)
        self.window.dispatch.analysis_progress.connect(self._paint_live)
        self.window.dispatch.account_changed.connect(self._account_changed)
        self.poll = QTimer(self)
        self.poll.setInterval(15000)
        self.poll.timeout.connect(self._poll)
        self.finished.connect(self._finish)
        self.live_timer.start()
        self.poll.start()
        self._paint_live()
        QTimer.singleShot(0, self._refresh)

    @staticmethod
    def _section(parent, title):
        frame, container = card(spacing=9)
        container.addWidget(label(title, 'section'))
        body = box(spacing=8)
        container.addLayout(body)
        parent.addWidget(frame)
        return body

    @staticmethod
    def _today():
        return QDate.fromString(datetime.now(CHINA).date().isoformat(), 'yyyy-MM-dd')

    def _poll(self):
        today = self._today()
        self.date.setMaximumDate(today)
        if self.date.date() == today:
            self._load()

    def _finish(self, _):
        self.closed = True
        self.live_timer.stop()
        self.poll.stop()

    def _refresh(self):
        self._load()
        self._load_wallets()

    def _account_changed(self):
        if self.closed:
            return
        self.snapshot = None
        self.status.setText('账号已切换，正在读取用量…')
        for value, note in (*self.tiles.values(), *self.purpose_tiles.values()):
            value.setText('—')
            note.clear()
        self.purpose_scope.clear()
        self.trend.set_entries({})
        empty_layout(self.models)
        self._paint_wallets()
        self._load()

    def _jump_to_live(self):
        first = self.live_area.itemAt(0)
        if first and first.widget():
            self.scroll_area.ensureWidgetVisible(first.widget(), 0, 49)

    def _load(self, *_):
        if self.closed:
            return
        day = self.date.date().toString('yyyy-MM-dd')
        account = self.service._account or ''
        self.next_day.setEnabled(self.date.date() < self._today())
        key = f'ofm-dashboard:{id(self)}'
        if key in self.window.jobs:
            if getattr(self, 'loading_day', '') != day:
                self.status.setText('日期已切换，正在等待加载…')
            return
        self.loading_day = day
        if self.snapshot is not None and self.snapshot['day'] != day:
            self.status.setText('读取所选日期…')

        def current():
            if self.closed:
                return False
            if self.date.date().toString('yyyy-MM-dd') != day or (self.service._account or '') != account:
                self._load()
                return False
            return True

        def show(data):
            if current():
                if data != self.snapshot:
                    self.snapshot = data
                    self._paint_snapshot(data)
                stamp = datetime.now(CHINA).strftime('%H:%M:%S')
                partial = ' · 第三方平台用量暂未读取' if data['gateway_state'] == 'unavailable' else ''
                self.status.setText(f'更新于 {stamp}{partial}')
                self.status.setToolTip('')

        def failed(message):
            if current():
                self.status.setText('用量暂未读取，请刷新指标')
                self.status.setToolTip(str(message))

        self.window.run('', lambda: build_dashboard(self.service, day, account=account), show, key, failed)

    def _load_wallets(self):
        key = f'ofm-wallets:{id(self)}'
        if self.closed or key in self.window.jobs:
            return

        def show(wallets):
            if not self.closed:
                self.wallets = wallets
                self._paint_wallets()

        def failed(_):
            if not self.closed:
                empty_layout(self.wallet_cards)
                self.wallet_cards.addWidget(label('平台积分暂未读取，可刷新重试。', 'muted'))

        self.window.run('', lambda: dashboard_wallets(self.service), show, key, failed)

    def _paint_snapshot(self, data):
        rows = data['rows']
        requests = sum(row.get('requests', 0) for row in rows)
        failures = [row['failed'] for row in rows if 'failed' in row]
        unreported = sum(row.get('unreported_requests', 0) for row in rows)
        durations = [row['duration'] for row in rows if 'duration' in row]
        timed = sum(row.get('timed', 0) for row in rows)
        observed = (len(failures) == len(rows)) or any(failures)
        captions = {
            'Token 合计': (f'{_total_tokens(rows):,}' if unreported != requests or requests == 0 else '未回报',
                          f'{unreported:,} 次请求未回报' if unreported else '输入 + 输出 · 缓存计入输入'),
            '请求与失败': (f'{requests:,} 次', f'可见失败 {sum(failures):,} 次' if observed else '失败次数历史未记录'),
            '分析请求耗时': (_seconds(sum(durations) if durations else None),
                             f'本机已计时 {timed:,} 次 · 含并行' if timed else '并行请求分别计时'),
            '分析整轮耗时': (_seconds(data['wall']), '本机已完成刷新轮次合计'),
        }
        for name, (value, note) in captions.items():
            self.tiles[name][0].setText(value)
            self.tiles[name][1].setText(note)
        self.trend.set_entries(data['graph'])
        self._paint_purposes(data)
        self._paint_models(data)
        self._paint_wallets()
        self._paint_routes(data)
        self._paint_limits(data)
        self._paint_live()

    def _paint_purposes(self, data):
        for key, (value, note) in self.purpose_tiles.items():
            usage = data['purposes'].get(key, {})
            value.setText(_purpose_tokens(usage, ' Token'))
            caption = f"{usage.get('requests', 0):,} 次请求"
            if missing := usage.get('unreported_requests'):
                caption += f' · {missing:,} 次未回报 Token'
            note.setText(caption)
        scope = '用途拆分来自工作台本机记录，按当前微信账号统计。第三方平台汇总覆盖整个账号池。'
        if unlinked := data['unlinked_assistant_requests']:
            scope += f' 助手用量含 {unlinked:,} 次本机未关联微信的请求。'
        self.purpose_scope.setText(scope)

    def _paint_models(self, data):
        empty_layout(self.models)
        grouped = {}
        for row in data['rows']:
            grouped.setdefault(row['provider'], []).append(row)
        if not grouped:
            self.models.addWidget(label('所选日期没有可读取的请求记录。', 'muted'))
        for provider, rows in grouped.items():
            names = ' / '.join(sorted(set(row['source'] for row in rows)))
            header = box(horizontal=True)
            header.addWidget(label(NAMES.get(provider, provider), 'section'), 1)
            header.addWidget(label(f'{_total_tokens(rows):,} Token · {names}', 'small'))
            self.models.addLayout(header)
            self.models.addWidget(_model_table(rows))
        self.models.addWidget(label('网关速度与首字按有回报的账号取均值。端到端速度包含等待时间。'
                                    '悬停可查看模型 ID 和本机用途。',
                                    'small', True))

    def _paint_wallets(self):
        empty_layout(self.wallet_cards)
        wallets = self.wallets
        if wallets is not None:
            for wallet in wallets:
                accounts = wallet['accounts']
                title = NAMES[wallet['provider']]
                if accounts is None:
                    _data_row(self.wallet_cards, title, '暂未读取积分，可刷新指标重试')
                elif accounts:
                    for account in accounts:
                        balance = account['balance']
                        status = '暂未读取' if account['unavailable'] else '未回报' if balance is None else f'余额 {_number(balance)}'
                        packages = []
                        for item in account['packages']:
                            title_pkg = item.get('name') or '额度包'
                            unit = {'credits': ' 积分', 'tokens': ' Token'}.get(item.get('unit'), '')
                            reset = item.get('cycleEndTime') or item.get('expiredTime') or ''
                            used = item.get('used')
                            label_pkg = f"{title_pkg} · 已用 {_number(used)}{unit if used is not None else ''}"
                            packages.append(f'{label_pkg} · 截至 {reset[:10]}' if reset else label_pkg)
                        _data_row(self.wallet_cards, f"{title} · {account['name']}", '\n'.join(packages), status)
                else:
                    _data_row(self.wallet_cards, title, '暂无已接入账号')
        else:
            self.wallet_cards.addWidget(label('正在查询已授权平台的积分余额…', 'muted'))
        if self.snapshot is not None:
            official = [row for row in self.snapshot['rows'] if row['provider'] == 'deepseek']
            estimates = [row for row in official if 'cost_cny_low' in row]
            if estimates:
                low, high = (sum(row[key] for row in estimates) for key in ('cost_cny_low', 'cost_cny_high'))
                _data_row(self.wallet_cards, 'DeepSeek 官方 API', '所选日 · 根据已回报用量估算', f'¥{low:.5f}–{high:.5f}')
            elif official:
                _data_row(self.wallet_cards, 'DeepSeek 官方 API', '所选日 · 缺少可计价记录')
        self.wallet_cards.addWidget(label('平台余额和额度包为查询时数据。平台未回报按日积分扣减。', 'small', True))

    def _paint_routes(self, data):
        empty_layout(self.route_cards)
        if not data['routes']:
            self.route_cards.addWidget(label('尚未配置首选分析服务。', 'muted'))
            return
        for index, route in enumerate(data['routes']):
            provider = route['provider']
            _data_row(self.route_cards, f"{NAMES.get(provider, provider)} · {route['name']}", route['model'],
                      f'备用 {index}' if index else '已配置首选')
        self.route_cards.addWidget(label('账号渠道先在当前模型的账号池中接续。当前节点不可用时，按备用顺序尝试。',
                                         'small', True))

    def _paint_live(self):
        if self.closed:
            return
        state = self.service.analysis_activity() if hasattr(self.service, 'analysis_activity') else {}
        lanes = sorted(state.get('lanes', []), key=lambda lane: lane.get('lane', 0))
        live_status = f'实时处理 · {len(lanes)} 路' if lanes else '实时处理'
        if self.live_link.text() != live_status:
            self.live_link.setText(live_status)
        names = (self.snapshot or {}).get('names', {})
        values = []
        if lanes:
            latest = (self.snapshot or {}).get('latest_accounts', {})
            for lane in lanes:
                model = lane.get('model') or ''
                if not model:
                    continue
                provider, _ = provider_model(lane.get('provider') or 'ofm_standalone', model)
                action = lane_caption(lane)
                if lane.get('route_total', 0) > 1:
                    action += f" · 节点 {lane['route']}/{lane['route_total']}"
                prior = latest.get((provider, model))
                if prior:
                    action += f' · 最近回报账号 {prior[1]}'
                model_line = analysis_model_text(lane, names)
                values.append((lane.get('title') or '当前会话', f'{model_line} · {action}'))
        if not values:
            caption = {'syncing': '正在同步微信消息', 'waiting': '等待渠道恢复', 'paused': '分析已暂停',
                       'analyzing': '正在整理分析资料', 'reviewing': '正在准备复核',
                       'continuing': '正在整理续跑依据', 'failed': '分析遇到异常'}.get(state.get('phase'), '当前没有分析请求')
            values.append((caption, ''))
        if request := state.get('last_request'):
            values.append(('最后完成请求', last_request_caption(request, names)))
        summary = tuple(values)
        if getattr(self, 'live_summary', None) != summary:
            self.live_summary = summary
            empty_layout(self.live_area)
            for title, description in summary:
                _data_row(self.live_area, title, description)
            self.live_area.addWidget(label('Token 随请求完成后更新。', 'small'))

    def _paint_limits(self, data):
        empty_layout(self.limit_cards)
        for item in data['limits']:
            stamp = datetime.fromtimestamp(item['until'], CHINA).strftime('%m/%d %H:%M')
            _data_row(self.limit_cards, f"{NAMES.get(item['provider'], item['provider'])} · {item['model']}",
                      f"{item['account']} · {item['state']}", f'{stamp} 后再试')
        if not data['limits']:
            self.limit_cards.addWidget(label('当前未发现可读取的限流标记。', 'muted'))
        if issues := data['account_status_unavailable']:
            names = '、'.join(NAMES[channel] for channel in issues)
            self.limit_cards.addWidget(label(f'{names} 的账号状态暂未读取。', 'muted'))
        model_hits = [row for row in data['rows'] if row.get('limits') or row.get('recent_limits')]
        for row in model_hits:
            scope = []
            if row.get('limits'):
                scope.append(f"工作台记录 {row['limits']:,} 次")
            if row.get('recent_limits'):
                scope.append(f"网关近期日志 {row['recent_limits']:,} 次")
            self.limit_cards.addWidget(label(f"{NAMES.get(row['provider'], row['provider'])} · {row['name']}   {' / '.join(scope)}",
                                             'small', True))
        self.limit_cards.addWidget(label('历史限额按所选日期展示。两份来源可能涉及同一请求。网关近期日志保留至多 500 条。',
                                         'small', True))


def open_usage_dashboard(parent, window):
    dialog = UsageDialog(parent, window)
    if hasattr(window, 'present_panel'):
        window.present_panel(dialog)
    else:
        dialog.open()
    return dialog

