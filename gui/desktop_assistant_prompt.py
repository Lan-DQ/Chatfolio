"""Offer an editable next question in the assistant composer after a finished reply."""

import re

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QLabel, QLineEdit, QStyle


_NO_FOLLOWUP = re.compile(r'(?:别|不要|不用|不必|不需要|停止|关闭).{0,8}(?:建议|推荐|续问|补全|预测|追问)|'
                          r'(?:只|仅)(?:告诉我|解释|说明)|只看结果')
_UNAVAILABLE = re.compile(r'(?:没有收到|未收到).{0,8}(?:回复|响应)|(?:这次|本次)(?:没有|未能)完成|'
                          r'^(?:目前|现在|暂时|抱歉[，,]?)?(?:我|此版本|当前账号)?(?:无法|不能|不支持|没有权限|无权)|'
                          r'^(?:网络|服务|连接|请求)(?:暂时)?(?:失败|中断|超时|不可用)|请先.{0,12}(?:配置|登录|连接微信)')


def _compact(text):
    return re.sub(r'[\W_]+', '', text).casefold()


def _question_key(text):
    key = _compact(text)
    key = re.sub(r'^(?:(?:请问|请|帮我|给我|那|能不能|可不可以|是否可以|可以|能|你能))+', '', key)
    key = re.sub(r'(?:一下子?|具体的?|一个|个(?=例子)|一遍|[吗嘛啊呢吧呀]$)', '', key)
    return key


def _valid_model_suggestion(value):
    if not isinstance(value, str):
        return ''
    text = value.strip()
    if (not 3 <= len(text) <= 100 or re.search(r'[\r\n<>]|://|\*\*|sk-[a-zA-Z0-9-]{10,}', text)
            or re.match(r'^(?:助手|AI|用户|建议(?:你|的续问)?)[：:]', text)
            or re.fullmatch(r'(?:还(?:有|想知道)什么|然后呢|继续|下一步|能举个具体例子吗)[？?。]*', text)):
        return ''
    return text


TRACKING_QUESTIONS = ('指给我看要勾选的会话', '指给我看首次读取范围', '指给我看开启追踪按钮')
CONNECTION_QUESTION = '带我打开微信连接引导'
PROGRESS_QUESTION = '帮我看看当前引导进度'


def active_guide_question(workflow):
    if (workflow is None or not workflow.isVisible() or not workflow.locate.isVisible()
            or getattr(workflow, 'done', False) or getattr(workflow, 'turn', {}).get('overview_step') == -1):
        return ''
    if hasattr(workflow, 'tracking_index'):
        if workflow.steps[workflow.index] == 'connection':
            return CONNECTION_QUESTION
        if not workflow._tracking_waiting:
            return TRACKING_QUESTIONS[workflow.tracking_index]
        return PROGRESS_QUESTION
    return PROGRESS_QUESTION


def next_question(turn, history=(), *, live_guide=''):
    """Offer a concrete next step for this result, unless the chat already took it."""
    if not turn or turn.get('interrupted') or turn.get('choices') or turn.get('deferred'):
        return ''
    prompt = turn.get('prompt', '')
    answer = turn.get('answer', '')
    if (not answer and not live_guide) or not prompt or prompt == '[已隐藏访问凭证]':
        return ''
    if _NO_FOLLOWUP.search(prompt) or _UNAVAILABLE.search(answer.strip()) or _UNAVAILABLE.search(turn.get('note') or ''):
        return ''
    if live_guide:
        last_exchange = (turn.get('guide_exchanges') or [{}])[-1]
        return live_guide if live_guide != last_exchange.get('prompt') else ''
    if re.fullmatch(r'(?:好的?|谢谢(?:你)?|明白了?|知道了?|不用了?|行|可以了)[。！!]*', prompt.strip()):
        return ''

    profile = turn.get('profile_task') or {}
    # Also understand older saved chats which only have the visible answer.
    stage = profile.get('stage')
    if not stage and '从我的群聊里补充画像' in answer and '画像' in prompt:
        stage = 'awaiting_source'
    if stage == 'awaiting_source':
        # An old client can mistakenly ask for access *after* the user already granted it.
        # Don't use its reply to send the user through the same loop.
        profile_requests = [row.get('prompt', '') for row in history[-6:]] + [prompt]
        if any(re.search(r'(?:查|读|从|用|分析|提取).{0,10}(?:群消息|群聊|聊天记录)|'
                         r'(?:查完|查过|查好了).{0,12}画像', request) for request in profile_requests):
            return ''
        candidate = '从我的群聊里补充画像'
    elif stage == 'checked':
        candidate = '打开画像与记忆' if profile.get('saved') or profile.get('conflicts') else ''
    elif answer.rstrip().endswith(('？', '?')) or re.search(r'请(?:先)?(?:明确|指定|选择|告诉我|确认名称)|引导哪个功能', answer):
        return ''
    else:
        candidate = _suggest_from_result(turn, prompt, answer)
    if not candidate:
        return ''
    prompts = [row.get('prompt', '') for row in history] + [prompt]
    key = _question_key(candidate)
    if not key or any(key in _question_key(previous) for previous in prompts):
        return ''
    return candidate


def _suggest_from_result(turn, prompt, answer):
    action = turn.get('action') or {}
    receipt = action.get('receipt') or turn.get('tag_receipt') or {}
    if (receipt.get('ids') or receipt.get('owned')) and receipt.get('tag'):
        return f"怎么查看带「{receipt['tag']}」标签的会话？"
    if turn.get('guide_subject') == 'tracking':
        stage = turn.get('tracking_stage')
        if stage in ('select', 'scope', 'start', 'connection'):
            return '带我继续追踪会话'
        if stage == 'done':
            return '打开月历'
        return ''
    if action.get('kind') == 'refresh':
        return '怎么查看这次刷新的进度？'
    if (not action and re.search(r'追踪|跟踪', prompt + answer)
            and re.search(r'勾选.{0,8}会话|首次读取范围|开启追踪', answer)
            and not re.search(r'追踪已开启|已开始追踪|追踪已完成', answer)):
        return '带我一步步追踪群聊'
    if action or turn.get('guide_subject'):
        return ''
    if turn.get('chat_retrieval'):
        if (turn.get('sources') and re.search(r'总结|概括|梳理|重要', prompt)
                and re.search(r'通知|公告', prompt) and re.search(r'通知|公告|事项', answer)
                and not re.search(r'我需要|我应该|处理|截止', prompt)):
            return '看看刚才的通知，有哪些需要我处理？'
        return ''
    if '待定还需核对' in answer:
        return '打开待定'
    if turn.get('coverage') and any(term in prompt for term in ('日程', '月历', '待定', '日历')):
        return '打开月历'
    if turn.get('guide'):
        if '插件' in prompt and re.search(r'安装|下载|怎么装', prompt):
            return '带我从本地文件安装插件' if re.search(r'本地|文件|ZIP', prompt, re.I) else '带我从插件市场安装插件'
        if re.search(r'怎么|如何|在哪', prompt) and re.search(r'点击?|打开|选择', answer):
            return '引导一下'
        return ''
    if '我是 Chatfolio' in answer or '「会话」用于' in answer:
        return '带我熟悉一下这个软件'
    suggested = _valid_model_suggestion(turn.get('next_question'))
    if suggested:
        return suggested
    # Two named alternatives in the user's own question give a specific follow-up.
    comparison = re.fullmatch(r'(?:比较|对比)(.{1,12})(?:和|与)(.{1,12})[。？?]?', prompt.strip())
    if comparison and '适合' not in answer:
        return f'{comparison[1]}和{comparison[2].rstrip("。？?")}分别适合什么情况？'
    return ''


class AssistantPrompt(QLineEdit):
    empty_hint = '比如，带我新建一个日程'

    def __init__(self):
        super().__init__()
        self._suggestion = ''
        self._dismissed = False
        self._composing = False
        self.overflow = None
        self.setPlaceholderText(self.empty_hint)
        self.textChanged.connect(self._update_hint)

    def set_suggestion(self, suggestion):
        if self._suggestion != suggestion:
            self._suggestion = suggestion
            self._dismissed = False
        self._update_hint()

    def _can_complete(self):
        return bool(self._suggestion and not self._dismissed and not self._composing and not self.text())

    def create_overflow_hint(self):
        # Long predictions should remain legible even when the assistant pane is narrow.
        self.overflow = QLabel()
        self.overflow.setObjectName('muted')
        self.overflow.setAccessibleName('Tab 续问建议')
        self.overflow.setTextFormat(Qt.TextFormat.PlainText)
        self.overflow.setWordWrap(True)
        self.overflow.hide()
        return self.overflow

    def _update_hint(self):
        active = self._can_complete()
        hint = f'Tab 补全 · {self._suggestion}' if active else self.empty_hint
        if self.overflow is not None:
            margins = self.textMargins()
            frame = self.style().pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth, None, self)
            available = self.contentsRect().width() - margins.left() - margins.right() - 2 * frame - 12
            wrap = active and self.fontMetrics().horizontalAdvance(hint) > available
            if wrap:
                self.overflow.setText(self._suggestion)
                hint = '按 Tab 填入上方建议'
            self.overflow.setVisible(wrap)
        if hint != self.placeholderText():
            self.setPlaceholderText(hint)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_hint()

    def inputMethodEvent(self, event):
        self._composing = bool(event.preeditString())
        self._update_hint()
        super().inputMethodEvent(event)

    def event(self, event):
        if (event.type() == QEvent.Type.KeyPress and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and self._can_complete()):
            if event.key() == Qt.Key.Key_Tab:
                self.insert(self._suggestion)
                event.accept()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._dismissed = True
                self._update_hint()
                event.accept()
                return True
        return super().event(event)
