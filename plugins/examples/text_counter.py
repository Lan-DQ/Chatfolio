"""An external Chatfolio workspace panel which counts text locally."""
import json
import sys


PANEL = {
    'type': 'panel',
    'controls': [
        {'id': 'input', 'kind': 'textarea', 'label': '输入'},
        {'id': 'result', 'kind': 'text', 'label': '结果', 'value': ''},
    ],
    'actions': [{'id': 'count', 'label': '统计', 'primary': True}],
}


def emit(output, message):
    output.write((json.dumps(message, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8'))
    output.flush()


def serve(source, output):
    greeted = False
    while line := source.readline(512 * 1024 + 1):
        if len(line) > 512 * 1024:
            return
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(message, dict):
            continue
        kind = message.get('type')
        if kind == 'shutdown':
            return
        if not greeted and kind == 'hello' and message.get('protocol') == 1:
            greeted = True
            emit(output, PANEL)
        elif greeted and kind == 'action' and message.get('id') == 'count':
            values = message.get('values')
            text = values.get('input') if isinstance(values, dict) else None
            if isinstance(text, str):
                result = f'{len(text)} 字符 · {len(text.splitlines())} 行'
                emit(output, {'type': 'set', 'values': {'result': result}})


if __name__ == '__main__':
    serve(sys.stdin.buffer, sys.stdout.buffer)
