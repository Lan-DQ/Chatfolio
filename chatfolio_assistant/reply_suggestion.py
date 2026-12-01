"""Read an optional next user question from the same streamed model reply."""
from chatfolio_assistant.guidance import credential_in_text


_MARKER = '\n<next_question>'
_END = '</next_question>'
INSTRUCTION = ('回答完用户的问题后，如果根据当前对话能预见一个具体、有用且还没解决的下一步，'
               '可以另起一行输出 <next_question>一句用户可能接着说的话</next_question>。'
               '这是可编辑的输入建议，写成用户口吻。不要重复用户问过的问题，不确定就省略这一行。')


def answer_with_next_question(tools, messages, report):
    stream = getattr(tools, 'on_stream', None)
    pending = ''
    in_suggestion = False

    def forward(kind, value=''):
        nonlocal pending, in_suggestion
        if kind != 'output':
            if kind == 'reset':
                pending, in_suggestion = '', False
            return stream(kind, value)
        if in_suggestion:
            return
        text = pending + value
        before, found, _ = text.partition(_MARKER)
        if found:
            pending, in_suggestion = '', True
        else:
            size = min(len(before), len(_MARKER) - 1)
            while size and not _MARKER.startswith(before[-size:]):
                size -= 1
            pending = before[-size:] if size else ''
            before = before[:-size] if size else before
        if before:
            stream('output', before)

    if stream:
        tools.on_stream = forward
    try:
        answer = tools.answer(messages, report) or ''
        if stream and pending and answer and not in_suggestion:
            stream('output', pending)
    finally:
        if stream:
            tools.on_stream = stream
    body, _, tail = answer.partition(_MARKER)
    tail = tail.strip()
    if tail.endswith(_END):
        suggestion = tail[:-len(_END)].strip()
        if (body.strip() and 2 <= len(suggestion) <= 80 and not any(c in suggestion for c in '<>\r\n')
                and not credential_in_text(suggestion)):
            return body.rstrip(), suggestion
    return body.rstrip(), ''
