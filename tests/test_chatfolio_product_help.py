import json
from datetime import datetime

import pytest

from chatfolio_assistant.engine import AssistantEngine
from chatfolio_assistant.guidance import guidance
from gui.desktop_help import TOPICS
from test_workspace_assistant_engine import MAIN, Tools


TOPIC_ROWS = tuple((topic.name, topic.lead, topic.sections) for topic in TOPICS)


class GuideTools:
    def __init__(self, reply):
        self.reply = reply
        self.events = []
        self.on_stream = lambda *event: self.events.append(event)
        self.controls = ()

    def guide(self, messages, function, report):
        self.on_stream('thinking', '')
        self.on_stream('output', self.reply['content'])
        if function:
            self.controls = function['function']['parameters']['properties']['target']['enum']
        return self.reply


def ask(question, history=(), tools=None, **state):
    guide_state = {'page': 'tracking', 'ai_ready': True, 'topics': TOPIC_ROWS, **state}
    return guidance(tools, question, question, guide_state, history, None)


def test_old_route_conversation_stays_in_ai_settings_without_a_model_call():
    history = []
    questions = ('路由怎么搞', 'ai里面的', '怎么配置这个路由', '软件内的',
                 '我说的是ai与接口里面的', '没打开啊')
    for question in questions:
        answer, action = ask(question, history)
        assert action == {'kind': 'api_route_guide', 'mode': 'backup'}
        assert '备用线路' in answer and '当前需要操作的位置' in answer
        history.extend([{'role': 'user', 'content': question},
                        {'role': 'assistant', 'content': '你指的是系统网络吗？'}])


def test_route_guidance_uses_last_mode_and_distinguishes_other_features():
    assert ask('路由怎么搞', ai_ready=False)[1]['mode'] == 'primary'
    assert ask('备用路由在哪')[1]['mode'] == 'manage'
    history = [{'role': 'user', 'content': '备用路由在哪'},
               {'role': 'assistant', 'guide_subject': 'api-routes', 'guide_mode': 'manage'}]
    assert ask('没打开啊', history)[1]['mode'] == 'manage'
    assert ask('软件里的', history)[1]['mode'] == 'manage'
    assert ask('怎么配置路由器的默认网关') is None
    tools = GuideTools({'content': '你可以在「普通导出」里导出。'})
    assert ask('下一步怎么导出', history, tools)[1] is None
    assert tools.controls and all(not control.startswith('api') for control in tools.controls)


def test_model_cannot_stream_or_claim_unexecuted_workbench_actions():
    tools = GuideTools({'content': '我把 AI 与接口页面打开了。请点「测试连接」。'})
    answer, action = ask('告诉我怎么测试连接', tools=tools)
    assert answer == '请点「测试连接」。'
    assert action is None
    assert tools.events == [('thinking', '')]
    assert 'api.test' in tools.controls
    assert 'tracking' not in tools.controls

    instruction = {'operation': 'callout', 'target': 'api.test', 'message': '已经为你点了测试连接。'}
    tools.reply = {'content': '', 'tool_calls': [{'function': {
        'name': 'show_control', 'arguments': json.dumps(instruction, ensure_ascii=False),
    }}]}
    _, action = ask('告诉我怎么测试连接', tools=tools)
    assert action['target'] == 'api.test'
    assert action['message'] == '请找到「测试连接」，然后按界面提示继续。'


class ScenarioTools(Tools):
    def schedules(self, first, last):
        self.state['schedules'] = first, last
        return [{'date': first, 'time': '09:00', 'title': '实验报告'}], []


def scenario(prompt, **options):
    state = {}
    assistant = AssistantEngine(state, tools_factory=ScenarioTools, clock=lambda: datetime(2026, 12, 1, 12))
    guide_state = {'page': 'chats', 'ai_ready': True, 'topics': TOPIC_ROWS}
    answer = assistant.ask(prompt, guide_state=guide_state, **options)
    return state, answer


@pytest.mark.parametrize(('prompt', 'kind', 'target'), [
    ('我是新手，带我熟悉这个软件', 'guided_workflow', 'overview'),
    ('带我走一遍新手教程', 'guided_workflow', 'overview'),
    ('怎么绑定微信', 'guided_workflow', 'connect'),
    ('教我一步步接入微信再追踪一个群', 'guided_workflow', 'connect-track'),
    ('如何跟踪几个群聊', 'guided_workflow', 'track'),
    ('带我把这个群加入追踪', 'guided_workflow', 'track'),
    ('教我复查之前分析过的内容', 'review_tour', None),
    ('带我做一次全部复查', 'review_tour', None),
    ('全部复查怎么操作', 'review_tour', None),
    ('教我设置主模型', 'api_route_guide', 'primary'),
    ('教我怎么接入 AI', 'api_route_guide', 'primary'),
    ('WorkBuddy 怎么授权', 'api_route_guide', 'primary'),
    ('教我加个后备模型', 'api_route_guide', 'backup'),
    ('备用路由顺序怎么改', 'api_route_guide', 'manage'),
    ('一步一步带我新建一个日程', 'schedule_tour', None),
    ('帮我加个日程', 'schedule_tour', None),
    ('待定怎么核对', 'pending_tour', ''),
    ('带我核对待定里的「实验报告」', 'pending_tour', '实验报告'),
    ('如何打开待定里的查看依据', 'pending_tour', ''),
    ('打开插件市场', 'ui_guide', 'plugins'),
    ('请帮我打开个人画像', 'ui_guide', 'profile'),
    ('带我去主题设置', 'ui_guide', 'appearance'),
    ('打开用量页', 'ui_guide', 'usage'),
    ('进入AI分析状态', 'ui_guide', 'activity'),
    ('切到软件更新', 'ui_guide', 'updates'),
    ('打开使用指南', 'ui_guide', 'help'),
    ('请标一下「估算复查用量」', 'ui_guide', 'tracking.recheck_estimate'),
    ('画个气泡指一下「另存附件副本」', 'ui_guide', 'archive.attachments'),
    ('帮我高亮「打包为标签」', 'ui_guide', 'chats.tag_pack'),
    ('高亮「采用默认方案」', 'ui_guide', 'pending.defaults'),
    ('标亮「检查更新」', 'ui_guide', 'updates.check'),
])
def test_software_tour_and_control_prompt_matrix(prompt, kind, target):
    state, result = scenario(prompt)
    action = result['action']
    assert action and action['kind'] == kind
    assert action.get('target', action.get('workflow', action.get('mode', action.get('hint')))) == target
    assert not ({'mutation', 'read', 'export', 'schedules', 'input'} & state.keys())


@pytest.mark.parametrize('prompt', [
    '只告诉我怎么新建事项',
    '只告诉我怎么配置AI',
    'Chatfolio能干嘛',
    '你会干啥？',
    '怎么去重待定？',
    '不要高亮，只说说备用路由是什么',
    '我用的是 QoderCN，账号池有什么用',
    'DeepSeek官方的访问凭证填哪',
    '我的群聊怎么勾选',
    '极省 Token 有啥用',
    '首次读取范围从哪天算',
    '估算复查用量在哪里',
    '全部复查大概用多少 Token',
    '刷新和全部复查有什么区别',
    '同步之后会查几条群消息吗',
    '刷新后会不会读群聊记录？',
    '以前导出的几何项目群记录会被覆盖吗',
    '怎么把几何项目群的聊天导出',
    '刷新几何项目群会发生什么？',
    '导出几何项目群会不会把文件发给别人？',
    '如何给群打标签',
    '个人画像的偏好是什么',
    '只告诉我如何打开待定里的查看依据',
    '使用指南怎么重新开始新手教程',
    '安装插件后还能更新软件吗',
    '切换主题会影响数据吗',
])
def test_explanation_questions_do_not_touch_workbench_data(prompt):
    state, result = scenario(prompt)
    assert result['answer']
    assert not result['action']
    assert not ({'mutation', 'read', 'export', 'schedules', 'group_calls'} & state.keys())


@pytest.mark.parametrize(('prompt', 'action', 'access'), [
    ('打开会话页', 'ui_guide', None),
    ('看一下今天日程有什么', None, 'schedules'),
    ('看看待定有没有重复', None, 'check-only'),
    ('查一下待定有没有重复，有的话就合并', 'merge_pending', 'mutation'),
    ('帮我刷新几何项目群', 'refresh', None),
    ('帮我在数据页刷新所有已追踪群', 'refresh', None),
    ('打开数据并刷新几何项目群', 'refresh', None),
    ('把「几何项目群」导出', 'export', 'export'),
    ('请帮我导出几何项目群昨天的消息', 'export', 'export'),
    ('几何项目群谁发过实验报告', None, 'read'),
    ('在各群里帮我查一下实验报告', None, 'read'),
])
def test_explicit_actions_and_reads_follow_the_requested_path(prompt, action, access):
    state, result = scenario(prompt, session_id=None)
    assert (result['action'] or {}).get('kind') == action
    if access == 'check-only':
        assert state['mutation'] is False
    elif access == 'read':
        assert state['read'][0] == MAIN['id']
        assert result['sources']
    elif access:
        assert state[access]
    assert ('export' in state) == (access == 'export')
    assert ('read' in state) == (access == 'read')
    assert ('schedules' in state) == (access == 'schedules')


@pytest.mark.parametrize(('initial', 'follow_up', 'kind', 'target'), [
    ('怎么下载安装插件', '引导一下', 'plugin_tour', 'choose'),
    ('别人发给我插件的 ZIP，从哪安装', '带我操作一下', 'plugin_tour', 'file'),
    ('怎么在插件市场里安装文本整理台', '那你一步一步带我试一下', 'plugin_tour', 'catalog'),
    ('怎么配置备用路由', '这一步点哪里', 'api_route_guide', 'backup'),
    ('全部复查是什么', '带我做', 'review_tour', None),
    ('只告诉我怎么新建事项', '演示一下', 'schedule_tour', None),
    ('待定事项怎么选择方案', '下一步怎么做', 'pending_tour', None),
    ('怎么绑定微信', '继续引导', 'guided_workflow', 'connect'),
    ('怎么看自己能不能更新软件', '给我指引一下', 'ui_guide', 'updates.check'),
    ('怎么换主题', '请给我引导一下', 'theme_tour', None),
    ('怎么普通导出', '那我下一步点什么', 'ui_guide', 'archive.select'),
    ('怎样添加偏好', '好，一步一步来', 'ui_guide', 'profile.memory'),
])
def test_short_followup_coaching_keeps_the_latest_workbench_topic(initial, follow_up, kind, target):
    history = [{'role': 'user', 'content': initial},
               {'role': 'assistant', 'content': '先来了解这个功能。'}]
    state, result = scenario(follow_up, history=history)
    action = result['action']
    assert action and action['kind'] == kind
    assert action.get('target', action.get('workflow', action.get('mode'))) == target
    assert not state


def test_plugin_help_explains_real_options_before_starting_the_tour():
    state, result = scenario('怎么下载安装插件')
    assert result['action'] is None
    assert all(word in result['answer'] for word in ('插件中心', '发现插件', '从文件安装'))
    assert not state


def test_intervening_chat_query_does_not_resume_an_old_plugin_tour():
    state, result = scenario('引导一下', history=[
        {'role': 'user', 'content': '怎么下载安装插件'},
        {'role': 'user', 'content': '群里谁发了实验报告', 'chat_retrieval': True},
    ])
    assert result['action'] is None and '哪个功能' in result['answer']
    assert not state


def test_known_help_drops_an_unregistered_control_made_up_by_the_model():
    tools = GuideTools({'content': '点「模型购买中心」，打开「快速验证向导」。'})
    answer, action = ask('告诉我怎么测试连接', tools=tools)
    assert '测试连接' in answer
    assert '模型购买中心' not in answer and '快速验证向导' not in answer
    assert action is None
