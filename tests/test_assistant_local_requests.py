from datetime import datetime

import pytest

from chatfolio_assistant.engine import AssistantEngine
from workspace_service import WorkspaceService


class LocalAccount:
    def __init__(self):
        self.groups = [
            dict(id='g1', title='几何项目群', tracked=True),
            dict(id='g2', title='周末读书群', tracked=True),
            dict(id='g3', title='美食分享群', tracked=False),
        ]
        self.rows = {
            'g1': [dict(text='请大家周三前提交实验报告。', role='other'),
                   dict(text='我就读于实验大学。', role='self')],
            'g2': [dict(text='我是大四。', role='self', status='recalled'),
                   dict(text='我就读于另一所大学。', role='other')],
            'g3': [dict(text='周末吃什么？', role='self'),
                   dict(text='请大家欣赏一下今天的晚霞。', role='other')],
        }
        self.tags = []
        self.facts = []
        self.reads = []
        self.active_tracking = ['g1', 'private-conversation']


class LocalTools:
    def __init__(self, account, cancelled=None):
        self.account = account

    def check(self):
        pass

    def ready(self):
        return True

    def groups(self):
        return self.account.groups

    def tracked_session_ids(self):
        return self.account.active_tracking

    def rank_groups(self, groups, *_args):
        return groups

    def sample_messages(self, group, start, end, report, *, terms):
        self.account.reads.append(group['id'])
        return self.account.rows[group['id']], [], False

    def tag_groups(self, ids, tag):
        self.account.tags.append((ids, tag))

    def save_profile_evidence(self, facts):
        self.account.facts.extend(facts)
        return len(facts), 0

    def answer(self, messages, report):
        return '好的。'

    def guide(self, messages, function, report):
        return None


@pytest.fixture
def local():
    account = LocalAccount()
    engine = AssistantEngine(account, tools_factory=LocalTools, clock=lambda: datetime(2026, 12, 1, 12))

    def ask(text, **kwargs):
        return engine.ask(text, guide_state={'page': 'data', 'ai_ready': True}, **kwargs)

    return account, ask


def test_task_tag_uses_chat_content_and_excludes_idle_groups(local):
    account, ask = local
    answer = ask('帮我给任务群打标签')
    assert account.tags == [(['g1'], '任务通知')]
    assert answer['action']['kind'] == 'tags_saved'
    assert set(account.reads) == {'g1', 'g2', 'g3'}


def test_named_tag_keeps_label_and_does_not_sample_other_chats(local):
    account, ask = local
    ask('把几何项目群打上「课程」标签')
    assert account.tags == [(['g1'], '课程')]
    assert not account.reads


def test_task_tag_preserves_supplied_plain_label(local):
    account, ask = local
    ask('帮我给任务群打标签，标签叫任务群')
    assert account.tags == [(['g1'], '任务群')]


def test_profile_uses_only_current_users_own_live_statements(local):
    account, ask = local
    result = ask('从我的群聊里补充本人画像')
    assert {(key, value) for _, key, value, _ in account.facts} == {
        ('organization', '实验大学'), ('student_status', '是')}
    assert '2 项' in result['answer']


@pytest.mark.parametrize('question', ['帮我刷新一下追踪', '帮我刷新一下我已追踪的聊天'])
def test_unspecified_tracked_refresh_ignores_unrelated_visible_chat(local, question):
    account, ask = local
    result = ask(question, session_id='g3')
    assert result['action'] == dict(kind='refresh', page='data', session_ids=account.active_tracking)
    assert not account.reads


def test_explicit_refresh_group_precedes_tracked_default(local):
    _, ask = local
    result = ask('帮我刷新一下几何项目群', session_id='g3')
    assert result['action'] == dict(kind='refresh', page='data', session_id='g1')


def test_short_reply_completes_previous_refresh_request(local):
    account, ask = local
    result = ask('我已追踪的聊天', history=(
        {'role': 'user', 'content': '帮我刷新一下'},
        {'role': 'assistant', 'content': '请选择要刷新的会话。'}))
    assert result['action'] == dict(kind='refresh', page='data', session_ids=account.active_tracking)


def test_refresh_without_tracked_groups_reports_empty_scope(local):
    account, ask = local
    account.active_tracking.clear()
    result = ask('帮我刷新一下我已追踪的聊天', session_id='g3')
    assert result['action'] is None and not result['choices']
    assert '追踪' in result['answer']


@pytest.mark.parametrize('question', [
    '别给任务群打标签', '不用给任务群打标签', '先不要从群聊里填写本人画像', '先别刷新已追踪的聊天',
])
def test_negation_never_writes_or_refreshes(local, question):
    account, ask = local
    result = ask(question)
    assert not account.tags and not account.facts
    assert (result.get('action') or {}).get('kind') not in {'refresh', 'tags_saved'}


def test_refresh_skips_paused_and_other_accounts_in_real_tracking_store(tmp_path, monkeypatch):
    service = WorkspaceService(tmp_path)
    try:
        service._account = 'user1'
        monkeypatch.setattr(service, 'assistant_ready', lambda: True)
        monkeypatch.setattr(service, 'sessions', lambda: [])
        service.workspace.begin_tracking('user1', [
            {'wxid': 'active@chatroom', 'title': '在追踪群'},
            {'wxid': 'friend', 'title': '个人会话'},
            {'wxid': 'paused@chatroom', 'title': '已暂停群'},
        ], 100, now=200)
        service.workspace.set_paused('user1', 'paused@chatroom', True)
        service.workspace.begin_tracking('user2', [{'wxid': 'elsewhere', 'title': '另一账号会话'}], 100, now=200)
        engine = AssistantEngine(service)
        for prompt, expected in (
            ('帮我刷新一下我已追踪的聊天', {'active@chatroom', 'friend'}),
            ('全部刷新', {'active@chatroom', 'friend'}),
            ('刷新所有已追踪的群', {'active@chatroom'}),
        ):
            result = engine.ask(prompt, guide_state={'page': 'data', 'ai_ready': True})
            assert set(result['action']['session_ids']) == expected, prompt
    finally:
        service.close()
