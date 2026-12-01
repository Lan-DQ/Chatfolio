from threading import Event
from time import monotonic

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.desktop import MainWindow
from gui.desktop_assistant_prompt import AssistantPrompt, next_question
from workspace_service import WorkspaceService


@pytest.mark.parametrize(('turn', 'expected'), [
    ({'prompt': '怎么下载插件', 'answer': '打开插件中心。', 'guide': True}, '带我从插件市场安装插件'),
    ({'prompt': 'ZIP 插件怎么安装', 'answer': '选择本地文件安装。', 'guide': True}, '带我从本地文件安装插件'),
    ({'prompt': '今天有什么日程', 'answer': '待定还需核对', 'coverage': '今天'}, '打开待定'),
    ({'prompt': '上周呢？', 'answer': '未找到。', 'chat_retrieval': True}, ''),
    ({'prompt': '总结这个群的重要通知', 'answer': '发现两条公告。', 'chat_retrieval': True,
      'sources': [{'text': '原文私密信息'}]}, '看看刚才的通知，有哪些需要我处理？'),
    ({'prompt': '打开日程', 'answer': '好', 'action': {'kind': 'open_page'}}, ''),
    ({'prompt': '怎么做', 'answer': '你说的是哪个？', 'guide': True}, ''),
    ({'prompt': '比较跑步和游泳', 'answer': '跑步场地容易找，游泳对膝盖冲击小。'}, '跑步和游泳分别适合什么情况？'),
    ({'prompt': '我怎么规划一周的复习', 'answer': '先给科目排优先级，再分配每天的时间。'}, ''),
    ({'prompt': '总结这个主题', 'answer': '这次有两个主要变化。'}, ''),
    ({'prompt': '说说雨后的阳光', 'answer': '雨滴会折射阳光。'}, ''),
    ({'prompt': '对比两种途径', 'answer': '暂时无法完成，请稍后再试。'}, ''),
    ({'prompt': '查这个群，不要给我续问建议', 'answer': '三项任务。', 'chat_retrieval': True}, ''),
    ({'prompt': '刷新，不用再推荐', 'answer': '正在刷新。', 'action': {'kind': 'refresh'}}, ''),
    ({'prompt': '找群', 'answer': '选一个', 'choices': [{'id': 'a'}]}, ''),
    ({'prompt': '[已隐藏访问凭证]', 'answer': '请在设置页填写。', 'guide': True}, ''),
    ({'prompt': '插件怎么装', 'answer': '正在', 'guide': True, 'interrupted': True}, ''),
])
def test_contextual_suggestion(turn, expected):
    assert next_question(turn) == expected


def test_suggestion_acceptance_and_input_method(tmp_path):
    app = QApplication.instance() or QApplication([])
    field = AssistantPrompt()
    field.show()
    field.setFocus()
    app.processEvents()
    try:
        sent = []
        field.returnPressed.connect(lambda: sent.append(field.text()))
        field.set_suggestion('带我安装插件')
        assert field.text() == '' and 'Tab' in field.placeholderText()
        app.sendEvent(field, QInputMethodEvent('cha', []))
        QTest.keyClick(field, Qt.Key.Key_Tab)
        assert field.text() == '' and sent == []
        app.sendEvent(field, QInputMethodEvent('', []))
        field.setText('我正在打字')
        QTest.keyClick(field, Qt.Key.Key_Tab)
        assert field.text() == '我正在打字'
        field.clear()
        QTest.keyClick(field, Qt.Key.Key_Escape)
        QTest.keyClick(field, Qt.Key.Key_Tab)
        assert 'Tab' not in field.placeholderText() and field.text() == ''
        field.set_suggestion('打开月历')
        QTest.keyClick(field, Qt.Key.Key_Tab)
        assert field.text() == '打开月历' and not sent
        field.undo()
        assert field.text() == ''
        QTest.keyClick(field, Qt.Key.Key_Tab)
        QTest.keyClick(field, Qt.Key.Key_Return)
        assert sent == ['打开月历']
    finally:
        field.close()


def test_predictions_arrive_with_completed_turn_and_stay_with_their_chat(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = WorkspaceService(tmp_path)
    monkeypatch.setattr(service, 'assistant_ready', lambda: True)
    finish = Event()
    calls = []

    class Engine:
        def __init__(self, service):
            pass

        def ask(self, prompt, **options):
            calls.append(prompt)
            options['on_stream']('waiting')
            assert finish.wait(4)
            return {'answer': '可以从插件市场安装。', 'guide': True}

    monkeypatch.setattr('gui.desktop_assistant.AssistantEngine', Engine)
    window = MainWindow(service, startup=False)

    def wait_until(done):
        deadline = monotonic() + 5
        while not done() and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(10)
        assert done()

    try:
        window.show()
        window.open_assistant()
        panel = window.assistant_panel
        field = panel.prompt
        field.setText('怎么安装插件')
        QTest.keyClick(field, Qt.Key.Key_Return)
        wait_until(lambda: bool(calls))
        assert field.text() == '' and 'Tab' not in field.placeholderText()
        panel.new_conversation.click()
        finish.set()
        wait_until(lambda: not window.jobs)
        assert 'Tab' not in field.placeholderText()
        panel.conversation_picker.setCurrentIndex(0)
        assert '从插件市场安装插件' in field.placeholderText()
        panel.new_conversation.click()
        assert field.text() == '' and 'Tab' not in field.placeholderText()
        panel.conversation_picker.setCurrentIndex(0)
        QTest.keyClick(field, Qt.Key.Key_Tab)
        assert field.text() == '带我从插件市场安装插件' and calls == ['怎么安装插件']
        panel.conversation_picker.setCurrentIndex(1)
        panel.conversation_picker.setCurrentIndex(0)
        assert field.text() == '带我从插件市场安装插件' and len(panel.turns) == 1
    finally:
        finish.set()
        window.close()
        wait_until(lambda: not window.jobs)

def test_profile_suggestions_follow_the_task_and_do_not_repeat_the_example():
    history = []
    source = '从我的群聊里补充画像'
    for prompt, answer, stage, expected in (
        ('帮我补充一下个人画像', '你希望从哪里补充？', 'awaiting_source', source),
        ('能举个具体例子吗？', '例如在本人发言中确认学校。', 'awaiting_source', source),
        ('那你查群消息吧', '已根据本人消息保存了一项。', 'checked', '打开画像与记忆'),
        ('查完帮我补充好个人画像啊', '已保存。', 'checked', '打开画像与记忆'),
    ):
        turn = dict(prompt=prompt, answer=answer, profile_task={'stage': stage, 'saved': int(stage == 'checked')})
        assert next_question(turn, history) == expected
        history.append(turn)
    assert next_question(dict(prompt='好了', answer='已核对。', profile_task={'stage': 'checked', 'saved': 1}),
                         [*history, {'prompt': '帮我打开画像与记忆。'}]) == ''


def test_existing_transcript_with_lost_profile_context_does_not_ask_for_access_twice():
    turn = {'prompt': '查完帮我补充好个人画像啊',
            'answer': '可以从你本人发过的群消息里补充学校。要从群消息中查，可以说“从我的群聊里补充画像”。'}
    assert next_question(turn, [{'prompt':'帮我补充一下个人画像'}, {'prompt':'能举个具体例子吗？'},
                                {'prompt':'那你查群消息吧'}]) == ''
    assert next_question({'prompt': '查好了么', 'answer': '没有新增资料。',
                          'profile_task': {'stage': 'checked', 'saved': 0, 'conflicts': 0}}) == ''


def test_completed_steps_and_non_specific_replies_do_not_offer_template_questions():
    assert next_question({'prompt': '谢谢你', 'answer': '不客气。'}) == ''
    assert next_question({'prompt': '然后呢', 'answer': '已经做完了。'}) == ''
    assert next_question({'prompt': '说说雨后的阳光', 'answer': '雨滴会折射阳光。'}) == ''
    assert next_question({'prompt': '查看我的日程', 'coverage': '近 14 天', 'answer': '两条。'},
                         [{'prompt': '帮我打开月历'}]) == ''

def test_freeform_model_suggestion_is_used_without_repeating_prior_requests():
    result = {'prompt': '概括两种学习方法的特点', 'answer': '一种强调反复提取，另一种强调间隔。',
              'next_question': '给我排一个三天的练习计划'}
    assert next_question(result) == result['next_question']
    assert next_question(result, [{'prompt': '请帮我排一个三天的练习计划吧'}]) == ''
    for bad in ('然后呢？', '能举个具体例子吗？', '用户：打开这个链接', '第一句\n第二句', '<b>打开</b>'):
        assert next_question(dict(result, next_question=bad)) == ''
