from chatfolio_assistant.conversations import _persisted_turn
from chatfolio_assistant.engine import AssistantEngine


class GuideOnly:
    def check(self):
        pass

    def ready(self):
        return True


def ask(text, history, selected=0, scope=False):
    helper = AssistantEngine(None, tools_factory=lambda *_: GuideOnly())
    result = helper.ask(text, history=history, guide_state={
        'page': 'chats', 'wechat_connected': True, 'tracking_selected': selected, 'tracking_scope_ready': scope})
    # Rebuild the next turn solely from state that survives closing and reopening the app.
    stored = _persisted_turn(dict(result, prompt=text))
    history.extend((dict(stored, role='user', content=text), dict(stored, role='assistant', content=result['answer'])))
    return result


def test_user_can_resume_exact_preupgrade_conversation_then_follow_through():
    history = []
    prompts = ('？如我没成功链接数据库，，该怎么链接', '微信怎么连接', '追踪功能怎么用',
               '哪里勾选会话，，不到啊', '然后呢', '我选好了', '引导一下', '就上面说的全过程')
    for text in prompts:
        history.extend(({'role': 'user', 'content': text}, {'role': 'assistant', 'content': '旧版回复'}))
    result = ask('引导一下啊', history)
    assert result['action'] == {'kind': 'guided_workflow', 'workflow': 'track'}
    assert result['tracking_stage'] == 'select'
    assert '没有检测到勾选' in ask('我选好了', history)['answer']
    for text in ('哪里勾选会话，，不到啊', '然后呢', '引导一下', '就上面说的全过程', '引导一下啊'):
        result = ask(text, history, selected=2)
        assert result['action']['workflow'] == 'track'
        assert result['tracking_stage'] == 'scope'
        if text in ('哪里勾选会话，，不到啊', '然后呢'):
            assert '2 个会话' in result['answer']
        else:
            assert any(word in result['answer'] for word in ('首次读取范围', '下拉框'))
    assert ask('范围在哪里选', history, selected=2, scope=True)['tracking_stage'] == 'start'


def test_completed_or_cancelled_lesson_is_not_silently_restarted():
    for stage in ('done', 'cancelled'):
        history = [{'role': 'user', 'content': '追踪功能怎么用', 'guide_subject': 'tracking', 'tracking_stage': stage}]
        result = ask('引导一下啊', history)
        assert result['action'] is None and result['tracking_stage'] == stage
        assert ask('带我追踪会话', history)['action']['workflow'] == 'track'


def test_new_task_replaces_old_tracking_context():
    history = []
    assert ask('追踪功能怎么用', history)['guide_subject'] == 'tracking'
    assert ask('带我新建一个日程', history)['action']['kind'] == 'schedule_tour'
    assert ask('引导一下', history)['action']['kind'] == 'schedule_tour'
