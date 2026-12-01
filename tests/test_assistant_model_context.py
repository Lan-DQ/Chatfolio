from chatfolio_assistant.guidance import model_history
from chatfolio_assistant.reply_suggestion import answer_with_next_question


def test_provider_suggestion_is_removed_during_chunking_and_route_retry():
    events = []

    class Provider:
        on_stream = staticmethod(lambda kind, value: events.append((kind, value)))

        def answer(self, messages, report):
            self.on_stream('output', '半句\n<next_')
            self.on_stream('reset', '')
            content = '答案第一行\n第二行\n<next_question>帮我对比这两条路线</next_question>'
            for ch in content:
                self.on_stream('output', ch)
            return content

    body, suggestion = answer_with_next_question(Provider(), [], None)
    assert body == '答案第一行\n第二行'
    assert suggestion == '帮我对比这两条路线'
    current = events[events.index(('reset', '')) + 1:]
    assert ''.join(value for kind, value in current if kind == 'output') == body


def test_context_is_bounded_and_local_evidence_is_a_boundary():
    history = [
        {'role': 'user', 'content': '来自上一段任务'},
        {'role': 'assistant', 'content': '群内隐私原文', 'has_chat_sources': True},
        {'role': 'user', 'content': '继续做代号蓝豆的方案'},
        {'role': 'assistant', 'content': '先做 A。'},
        {'role': 'user', 'content': '预算只有七天。'},
        {'role': 'assistant', 'content': '那先分优先级。'},
    ]
    assert model_history(history) == history[2:]
    assert model_history(history + [{'role': 'user', 'content': '私密任务', 'local_only': True}]) == []
    batch = model_history([{'role': 'user', 'content': '问' * 800}] * 50)
    assert sum(len(item['content']) for item in batch) <= 4000
