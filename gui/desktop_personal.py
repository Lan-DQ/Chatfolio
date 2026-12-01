"""The desktop settings for the account profile and appearance."""
from datetime import date, datetime

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QFormLayout, QLineEdit, QStackedWidget, QTextEdit, QWidget

from gui.desktop_motion import Dropdown, SlidingChoices
from gui.desktop_onboarding import DialogGuide
from gui.desktop_appearance import ILLUSTRATED_THEMES, THEMES, app_icon, appearance
from gui.desktop_widgets import box, button, card, empty_layout, label, scroll
from workspace_calendar import PROFILE_FIELDS, profile_label
from workspace_memory import MEMORY_KINDS


class AppearanceDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('主题与动效')
        self.setMinimumWidth(420)
        layout = box(self, margins=(22, 20, 22, 20), spacing=12)
        layout.addWidget(label('主题与动效', 'large'))
        theme, reduced = appearance()
        self.theme = Dropdown()
        for key, (name, *_) in THEMES.items():
            self.theme.addItem(name, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(theme)))
        preview = box(horizontal=True, spacing=12)
        picture = label()
        picture.setFixedSize(QSize(52, 52))
        caption = label('', 'muted', True)
        preview.addWidget(picture)
        preview.addWidget(caption, 1)

        def show_preview():
            key = self.theme.currentData()
            picture.setPixmap(app_icon(key).pixmap(52, 52))
            caption.setText(ILLUSTRATED_THEMES.get(key, '经典主题'))
        self.theme.currentIndexChanged.connect(show_preview)
        show_preview()
        self.reduced = QCheckBox('减少动态效果')
        self.reduced.setChecked(reduced)
        layout.addWidget(self.theme)
        layout.addLayout(preview)
        layout.addWidget(self.reduced)
        self.apply_button = button('应用主题', self.accept, 'primary')
        layout.addWidget(self.apply_button)
        self.theme_guide = None
        self._report_theme = None
        self.theme.currentIndexChanged.connect(self._theme_selected)
        self.theme.activated.connect(self._theme_selected)

    def start_theme_guide(self, report):
        self.stop_theme_guide()
        self._report_theme = report
        self.theme_guide = DialogGuide(self)
        self.layout().insertWidget(1, self.theme_guide)
        self.theme_guide.step_changed.connect(report)
        self.theme_guide.step('第 1 / 2 步 · 选择主题', '打开下拉框，点一个喜欢的主题，看看旁边的预览。', self.theme)

    def _theme_selected(self, _index):
        if self._report_theme:
            self.theme_guide.step('第 2 / 2 步 · 应用主题', f'当前预览是「{self.theme.currentText()}」。点「应用主题」保存。',
                                  self.apply_button)

    def report_theme_result(self, result):
        if self._report_theme:
            if result == QDialog.DialogCode.Accepted:
                self._report_theme('已完成 · 更换主题', f'已应用「{self.theme.currentText()}」。')
            else:
                self._report_theme('引导已结束', '已离开主题页面，本次选择未应用。')

    def stop_theme_guide(self):
        if self.theme_guide:
            guide, self.theme_guide = self.theme_guide, None
            guide.step_changed.disconnect(self._report_theme)
            guide.step('', '')
            guide.ring_update.stop()
            for widget in (guide.ring, guide.bubble, guide):
                widget.hide()
                widget.deleteLater()
        self._report_theme = None


class ProfileDialog(QDialog):
    def __init__(self, parent, values, *, state=None, account='', guided=False):
        super().__init__(parent)
        self.setWindowTitle('画像与记忆')
        self.resize(830, 670)
        self.setMinimumSize(650, 520)
        self.app, self.account = parent, account
        self.workspace_state = state or {}
        self.original = dict(values)
        self.inputs = {}
        layout = box(self, margins=(26, 23, 26, 23), spacing=13)
        head, headings = card('hero', margins=(22, 17, 22, 17), spacing=5)
        headings.addWidget(label('画像与记忆', 'heroTitle'))
        headings.addWidget(label('字段可以留空。需要确认时会按事项提问，答复仅保存在当前微信账号。', 'heroSub', True))
        layout.addWidget(head)
        guide = DialogGuide(self) if guided else None
        if guide:
            layout.addWidget(guide)
        tabs, self.pages = SlidingChoices(), QStackedWidget()
        tab_buttons = []
        for index, text in enumerate(('个人画像', '排程记忆')):
            tab = button(text, lambda _, n=index: self.pages.setCurrentIndex(n), 'chip')
            tabs.add(tab)
            tab_buttons.append(tab)
        tabs.select(0, animate=False)
        self.pages.currentChanged.connect(tabs.select)
        layout.addWidget(tabs, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.pages, 1)
        if guide:
            def guide_tab(index):
                if index == 0:
                    guide.step('01 · 个人画像', '可以先填你愿意提供的资料，例如是否在读、所属班级。以后回答日程里的画像问题，也可以直接保存。', tab_buttons[0],
                               action=('看看排程记忆', lambda: self.pages.setCurrentIndex(1)))
                else:
                    guide.step('02 · 排程记忆', '打开一条记忆，可以核对来源。课表默认留作排程参考，需要时再手动加入月历。', tab_buttons[1])
            self.pages.currentChanged.connect(guide_tab)
            guide_tab(0)

        profile = QWidget()
        profile_body = box(profile, margins=(0, 0, 6, 0), spacing=10)
        facts = QWidget()
        self.fact_cards = box(facts)
        profile_body.addWidget(facts)
        for caption, fields in (
                ('身份与组织', ('role', 'student_status', 'party_membership', 'education', 'organization',
                              'groups', 'responsibilities', 'location', 'roster_identifier')),
                ('时间与偏好', ('availability', 'interests', 'exclusions', 'priorities', 'preferences', 'notes')),
                ('课程班与补充字段', tuple(key for key in values if key not in PROFILE_FIELDS))):
            if not fields:
                continue
            frame, body = card(margins=(17, 12, 17, 15))
            body.addWidget(label(caption, 'section'))
            form = QFormLayout()
            form.setSpacing(10)
            body.addLayout(form)
            for key in fields:
                item = QLineEdit(values.get(key, ''))
                item.setMaxLength(1000)
                item.setPlaceholderText('可留空')
                if key == 'roster_identifier':
                    item.setToolTip('只用于在本机唯一核对名单行。')
                self.inputs[key] = item
                form.addRow(profile_label(key), item)
            profile_body.addWidget(frame)
        profile_body.addStretch()
        self.pages.addWidget(scroll(profile))

        memory = QWidget()
        memory_body = box(memory, margins=(0, 0, 6, 0), spacing=10)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText('搜索资料名称、课程或适用范围')
        self.filter.setClearButtonEnabled(True)
        memory_actions = box(horizontal=True)
        memory_actions.addWidget(self.filter, 1)
        memory_actions.addWidget(button('添加偏好', self._add_preference, 'primary'))
        memory_body.addLayout(memory_actions)
        self.preference_editor = QLineEdit()
        self.preference_editor.setPlaceholderText('例如：我通常不订复习资料，也不参加自愿报名的晚间活动。')
        self.preference_editor.setMaxLength(1000)
        self.preference_editor.returnPressed.connect(self._save_preference)
        memory_body.addWidget(self.preference_editor)
        self.preference_save = button('保存偏好', self._save_preference, 'quiet')
        memory_body.addWidget(self.preference_save)
        self.preference_editor.hide()
        self.preference_save.hide()
        rows = QWidget()
        self.memory_cards = box(rows, spacing=9)
        memory_body.addWidget(rows)
        memory_body.addStretch()
        self.pages.addWidget(scroll(memory))
        self.filter.textChanged.connect(self._render_memory)

        actions = box(horizontal=True)
        self.feedback = label('', 'muted', True)
        actions.addWidget(self.feedback, 1)
        actions.addWidget(button('关闭', self.reject, 'quiet'))
        save = button('保存画像', self.accept, 'primary')
        self.pages.currentChanged.connect(lambda index: save.setVisible(index == 0))
        actions.addWidget(save)
        layout.addLayout(actions)
        self._render_facts()
        self._render_memory()

    def _add_preference(self):
        self.preference_editor.show()
        self.preference_save.show()
        self.preference_editor.setFocus()

    def _save_preference(self):
        text = self.preference_editor.text().strip()
        if not text:
            self.feedback.setText('请填写要记住的偏好。')
            return

        def saved(_):
            self.preference_editor.clear()
            self.preference_editor.hide()
            self.preference_save.hide()

        self._operate('memory', '', 'add', {'summary': text}, saved)

    def values(self):
        return {key: field.text() for key, field in self.inputs.items() if field.text() != self.original.get(key, '')}

    def _render_facts(self):
        empty_layout(self.fact_cards)
        rows = [row for row in self.workspace_state.get('facts', {}).values()
                if row.get('status') != 'deleted' and (row.get('source') or row.get('candidate'))]
        for row in sorted(rows, key=lambda item: (item['status'] != 'conflict', item['key'])):
            conflict = row.get('candidate')
            frame, content = card('urgent' if conflict else 'rowCard')
            head = box(horizontal=True)
            head.addWidget(label(profile_label(row['key']), 'section'), 1)
            state = {'conflict': '有新依据待核对', 'disabled': '已停用'}.get(row['status'], '有原文依据')
            head.addWidget(label(state, 'badge'))
            content.addLayout(head)
            content.addWidget(label(row.get('value', ''), wrap=True))
            if conflict:
                content.addWidget(label('新依据中的值 · ' + conflict['value'], 'muted', True))
            actions = box(horizontal=True)
            refs = [item for item in (row.get('source'), (conflict or {}).get('source')) if item]
            actions.addWidget(button('查看依据', lambda _, title=profile_label(row['key']), refs=refs:
                                     self._source(title, refs), 'quiet', 'link'))
            actions.addStretch()
            if conflict:
                for caption, action in (('保留当前值', 'keep'), ('采用新值', 'candidate')):
                    actions.addWidget(button(caption, lambda _, key=row['key'], action=action:
                                             self._operate('fact', key, action), 'primary' if action == 'candidate' else ''))
            else:
                action = 'enable' if row['status'] == 'disabled' else 'disable'
                actions.addWidget(button('恢复使用' if action == 'enable' else '停用',
                                         lambda _, key=row['key'], action=action: self._operate('fact', key, action)))
                actions.addWidget(button('删除', lambda _, key=row['key']: self._delete('fact', key), 'danger'))
            content.addLayout(actions)
            self.fact_cards.addWidget(frame)

    def _render_memory(self, *_):
        empty_layout(self.memory_cards)
        query = self.filter.text().strip().casefold()
        rows = [row for row in self.workspace_state.get('memories', [])
                if query in ' '.join([row['title'], row['scope'], row['summary'],
                                     *(item['course'] for item in row['schedule'])]).casefold()]
        if not rows:
            frame, body = card('intro', margins=(20, 19, 20, 19))
            body.addWidget(label('未找到匹配的资料' if query else '还没有排程资料', 'section'))
            body.addWidget(label('在追踪消息中发现对后续排程有用的课表、校历或课程规则时，会保存原文依据。', 'muted', True))
            self.memory_cards.addWidget(frame)
        statuses = {'check_scope': '待确认归属', 'check_revision': '待核对版本', 'disabled': '已停用',
                    'superseded': '历史版本', 'active': '可用于排程'}
        for row in rows:
            frame, body = card(margins=(16, 13, 16, 13))
            head = box(horizontal=True)
            head.addWidget(label(row['title'], 'section', True), 1)
            expired = row['valid_to'] and row['valid_to'] < date.today().isoformat()
            state = '已过期' if expired and row['status'] == 'active' else statuses.get(row['status'], row['status'])
            head.addWidget(label(state, 'badgeOk' if state == '可用于排程' else 'badge'),
                           alignment=Qt.AlignmentFlag.AlignTop)
            body.addLayout(head)
            body.addWidget(label('  ·  '.join(filter(None, (MEMORY_KINDS[row['kind']], row['scope'], row['term']))), 'kicker', True))
            body.addWidget(label(row['summary'], wrap=True))
            dates = ' 至 '.join(filter(None, (row['valid_from'], row['valid_to'])))
            changed = datetime.fromtimestamp(row['updated_at']).strftime('%m/%d %H:%M')
            body.addWidget(label(f'{dates or "有效期未标注"}  ·  更新于 {changed}  ·  第 {row["version"]} 版', 'small', True))
            if row['status'] == 'check_scope' and row.get('scope_options'):
                body.addWidget(label('通知中的适用选项 · ' + '、'.join(row['scope_options']), 'muted', True))
            actions = box(horizontal=True)
            actions.addWidget(button('查看资料', lambda _, r=row: self._memory_detail(r), 'quiet', 'link'))
            actions.addStretch()
            actions.addWidget(button('删除', lambda _, key=row['id']: self._delete('memory', key), 'quiet'))
            if row['status'] in ('check_scope', 'check_revision'):
                title = '确认适用于我' if row['status'] == 'check_scope' else '采用此版'
                actions.addWidget(button(title, lambda _, key=row['id']: self._operate('memory', key, 'confirm'), 'primary'))
            elif row['kind'] == 'timetable' and row['status'] == 'active':
                actions.addWidget(button('一键加入月历', lambda _, r=row: self._preview_import(r), 'quiet', 'calendar'))
            body.addLayout(actions)
            self.memory_cards.addWidget(frame)

    def _source(self, title, refs):
        def show(rows):
            if self.isVisible():
                self.app.calendar._evidence_dialog(title, rows, parent=self)
        self.app.run('', lambda: self.app.service.evidence_for_refs(refs, account=self.account), show, 'evidence')

    def _operate(self, category, identifier, action, values=None, callback=None):
        def apply():
            output = self.app.service.profile_workspace_action(self.account, category, identifier, action, values)
            return output, (None if action == 'preview' else self.app.service.profile_workspace(self.account))

        def loaded(result):
            if not self.isVisible():
                return
            output, state = result
            if state is not None:
                self.workspace_state = state
                if category == 'fact' and identifier in self.inputs:
                    value = state['values'].get(identifier, '')
                    self.original[identifier] = value
                    self.inputs[identifier].setText(value)
                self._render_facts()
                self._render_memory()
                if category == 'fact' or action == 'import':
                    self.app.calendar.reload()
                self.feedback.setText(f'已加入 {output} 个课次' if action == 'import' else '已保存')
            if callback:
                callback(output)

        self.feedback.setText('正在读取…' if action == 'preview' else '正在保存…')
        self.app.run('', apply, loaded, 'calendar-write:profile-memory', lambda exc: self.feedback.setText(str(exc)))

    def _memory_detail(self, row):
        dialog = QDialog(self)
        dialog.setWindowTitle('记忆详情')
        dialog.resize(660, 530)
        outer = box(dialog, margins=(22, 20, 22, 20), spacing=12)
        outer.addWidget(label(row['title'], 'large', True))
        outer.addWidget(label(row['summary'], 'muted', True))
        content = QWidget()
        body = box(content, margins=(0, 0, 5, 0))
        weekdays = '一二三四五六日'
        for lesson in row['schedule']:
            frame, inner = card('rowCard')
            inner.addWidget(label(lesson['course'], 'section', True))
            when = '周' + weekdays[lesson['weekday'] - 1]
            times = '–'.join(filter(None, (lesson['start_time'], lesson['end_time'])))
            weeks = ', '.join(map(str, lesson['weeks']))
            inner.addWidget(label('  ·  '.join(filter(None, (when, times, lesson['period'], lesson['location'],
                                                            f'教学周 {weeks}' if weeks else ''))), 'muted', True))
            if lesson['except_dates']:
                inner.addWidget(label('例外日期 · ' + '、'.join(lesson['except_dates']), 'small', True))
            body.addWidget(frame)
        for ref in row['sources']:
            frame, inner = card('rowCard')
            inner.addWidget(label(f'{ref.get("document") or "原文"}  ·  第 {ref["section"]} 段' if ref.get('section')
                                  else '原消息', 'kicker', True))
            inner.addWidget(label(ref['quote'], wrap=True))
            body.addWidget(frame)
        body.addStretch()
        outer.addWidget(scroll(content), 1)
        actions = box(horizontal=True)
        if row['sources']:
            actions.addWidget(button('查看原消息', lambda: self._source(row['title'], row['sources']), 'quiet', 'link'))
        actions.addWidget(button('返回', dialog.reject, 'quiet'))
        if row.get('previous'):
            previous = next((item for item in self.workspace_state.get('memories', [])
                             if item['id'] == row['previous']), None)
            if previous:
                actions.addWidget(button('对照上一版', lambda: self._memory_detail(previous), 'quiet'))
        actions.addStretch()
        for caption, action in (('删除', 'delete'), ('恢复使用' if row['status'] == 'disabled' else '停用',
                                                     'enable' if row['status'] == 'disabled' else 'disable'),
                                ('编辑资料', 'edit')):
            if action == 'disable' and row['status'] == 'superseded':
                continue
            item = button(caption, lambda _, action=action: self._detail_action(dialog, row, action),
                          'danger' if action == 'delete' else '')
            actions.addWidget(item)
        outer.addLayout(actions)
        self.app.present_panel(dialog)

    def _detail_action(self, dialog, row, action):
        dialog.accept()
        if action == 'delete':
            self._delete('memory', row['id'])
        elif action == 'edit':
            edit = QDialog(self)
            edit.setWindowTitle('编辑排程资料')
            edit.resize(520, 360)
            outer = box(edit, margins=(21, 20, 21, 20), spacing=11)
            outer.addWidget(label('编辑排程资料', 'section'))
            form = QFormLayout()
            outer.addLayout(form)
            inputs = {}
            for key, caption in (('title', '名称'), ('scope', '适用范围'), ('valid_from', '有效起始'),
                                 ('valid_to', '有效结束'), ('summary', '摘要')):
                field = QTextEdit() if key == 'summary' else QLineEdit(row[key])
                if key.startswith('valid'):
                    field.setPlaceholderText('YYYY-MM-DD，可留空')
                if key == 'summary':
                    field.setAcceptRichText(False)
                    field.setPlainText(row[key])
                inputs[key] = field
                form.addRow(caption, field)
            outer.addWidget(button('保存资料', edit.accept, 'primary'))
            outer.addWidget(button('返回', edit.reject, 'quiet'))
            def finished(result):
                if result == QDialog.DialogCode.Accepted:
                    values = {key: field.toPlainText() if key == 'summary' else field.text()
                              for key, field in inputs.items()}
                    self._operate('memory', row['id'], 'edit', values)
            self.app.present_panel(edit, finished)
        else:
            self._operate('memory', row['id'], action)

    def _delete(self, category, identifier):
        dialog = QDialog(self)
        dialog.setWindowTitle('删除确认')
        actions = box(dialog, margins=(20, 17, 20, 17))
        actions.addWidget(label('删除后，这条记录将从当前账号的画像或记忆中移除。', wrap=True))
        row = box(horizontal=True)
        row.addStretch()
        row.addWidget(button('返回', dialog.reject, 'quiet'))
        row.addWidget(button('确认删除', dialog.accept, 'danger'))
        actions.addLayout(row)
        def finished(result):
            if result == QDialog.DialogCode.Accepted:
                self._operate(category, identifier, 'delete')
        self.app.present_panel(dialog, finished)

    def _preview_import(self, row):
        def preview(info):
            self.feedback.clear()
            dialog = QDialog(self)
            dialog.setWindowTitle('确认加入月历')
            dialog.resize(570, 400)
            outer = box(dialog, margins=(22, 19, 22, 19), spacing=11)
            outer.addWidget(label('课表导入预览', 'large'))
            outer.addWidget(label(f'{info["start"]} 至 {info["end"]}  ·  将新增 {info["total"]} 个课次', 'muted', True))
            content = QWidget()
            body = box(content)
            if info['overlaps']:
                body.addWidget(label(f'发现 {len(info["overlaps"])} 处时间重叠', 'error'))
                for collision in info['overlaps'][:8]:
                    lesson, event = collision['lesson'], collision['event']
                    body.addWidget(label(f'{lesson["date"]}  {lesson["title"]}  与  {event["title"]}', 'muted', True))
            for lesson in info['lessons']:
                body.addWidget(label('  ·  '.join(filter(None, (lesson['date'], lesson['time'],
                                                                lesson['title'], lesson['location']))), wrap=True))
            body.addStretch()
            outer.addWidget(scroll(content), 1)
            actions = box(horizontal=True)
            actions.addStretch()
            actions.addWidget(button('返回', dialog.reject, 'quiet'))
            confirm = button('确认加入', dialog.accept, 'primary')
            confirm.setEnabled(info['total'] > 0)
            actions.addWidget(confirm)
            outer.addLayout(actions)
            def finished(result):
                if result == QDialog.DialogCode.Accepted:
                    self._operate('memory', row['id'], 'import')
            self.app.present_panel(dialog, finished)
        self._operate('memory', row['id'], 'preview', callback=preview)
