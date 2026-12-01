from datetime import datetime

from chatfolio_assistant.conversations import _persisted_turn
from chatfolio_assistant.engine import AssistantEngine
from test_assistant_local_requests import LocalAccount, LocalTools


class ConversationTools(LocalTools):
    def answer(self, messages, report):
        self.account.explanations.append(messages)
        return '例如你明确说过“我是研二”，就可以填入年级。'


def session():
    account = LocalAccount()
    account.explanations = []
    engine = AssistantEngine(account, tools_factory=ConversationTools, clock=lambda: datetime(2026, 12, 1))
    history = []

    def ask(text):
        result = engine.ask(text, history=history)
        stored = _persisted_turn(dict(result, prompt=text))
        for role, value in [('user', text), ('assistant', result['answer'])]:
            history.append(dict(role=role, content=value, profile_task=stored.get('profile_task')))
        return result

    return account, ask, engine


def test_profile_goal_survives_example_read_and_write_reminder():
    account, ask, _ = session()
    first = ask('帮我补充一下个人画像')
    assert first['profile_task']['stage'] == 'awaiting_source'
    example = ask('能举个具体例子吗？')
    assert account.explanations and '本人' in account.explanations[0][0]['content']
    assert example['profile_task']['stage'] == 'awaiting_source'
    assert not account.reads and not account.facts
    scan = ask('那你查群消息吧')
    receipt = scan['profile_task']
    assert receipt['saved'] == 2 and receipt['checked'] == 3
    assert len(account.reads) == 3
    for prompt in ('查完帮我补充好个人画像啊', '那你查群消息吧'):
        result = ask(prompt)
        assert result['profile_task'] == receipt and '已补充 2 项' in result['answer']
    assert len(account.reads) == 3 and len(account.facts) == 2


def test_named_source_after_example_limits_scan_to_one_group():
    account, ask, _ = session()
    ask('帮我补全个人画像')
    ask('可以举个例子吗？')
    scope = ask('那你从几何项目群里查吧')
    assert scope['profile_task']['group_ids'] == ['g1'] and account.reads == ['g1']


def test_generic_legacy_group_read_followed_by_profile_reminder_preserves_group_scope():
    account, _, engine = session()
    result = engine.ask('查完帮我补充好个人画像啊', history=[
        {'role': 'user', 'content': '帮我补充一下个人画像'},
        {'role': 'user', 'content': '能举个具体例子吗？'},
        {'role': 'user', 'content': '那你查群消息吧', 'chat_retrieval': True, 'chat_scope': ['g1']},
    ])
    assert account.reads == ['g1'] and result['profile_task']['saved'] == 2


def test_local_example_and_cancellation_do_not_read_or_use_provider():
    account, ask, _ = session()
    ask('只用本地，帮我补全个人画像')
    ask('能举个具体例子吗？')
    assert not account.explanations and not account.reads
    result = ask('先别查我的群消息了')
    assert not result.get('profile_task') and not account.reads and not account.facts


def test_new_subject_after_profile_is_not_interpreted_as_permission():
    account, ask, _ = session()
    ask('帮我补全个人画像')
    result = ask('打开日程页面')
    assert not result.get('profile_task')
    assert not account.reads


def test_missing_source_does_not_select_all_groups():
    account, ask, _ = session()
    ask('帮我补全个人画像')
    res = ask('从星河研讨群里查吧')
    assert res['profile_task']['stage'] == 'awaiting_source'
    assert not account.reads

def test_second_example_receives_first_actual_reply_but_new_topic_clears_goal():
    account, ask, _ = session()
    ask('帮我补全个人画像')
    first = ask('举个例子')
    ask('再举个具体例子')
    assert any(item['role'] == 'assistant' and item['content'] == first['answer']
               for item in account.explanations[-1])
    assert 'profile_task' not in ask('为什么天空是蓝色的？')
    assert not account.reads and not account.facts
