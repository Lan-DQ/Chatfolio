"""Validate the JSON Lines interface for out-of-process workspace plugins."""

import json
import re


PROTOCOL = 1
MAX_LINE = 128 * 1024
MAX_MESSAGES_PER_READ = 80
IDENTIFIER = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}')
CONTROL_TYPES = {'text', 'input', 'textarea', 'select', 'checkbox', 'file', 'progress'}


class ProtocolError(ValueError):
    pass


def _shape(item, required, optional=()):
    if not isinstance(item, dict) or not set(required) <= item.keys() or item.keys() - set(required) - set(optional):
        raise ProtocolError('消息字段无效。')


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ProtocolError('控件或消息编号无效。')
    return value


def _string(value, limit):
    if not isinstance(value, str) or len(value) > limit or any(
            ord(char) < 32 and char not in '\n\t\r' or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ProtocolError('文本格式或长度无效。')
    return value


def _flag(value):
    if type(value) is not bool:
        raise ProtocolError('布尔值无效。')
    return value


def _items(raw, limit, normalize):
    if not isinstance(raw, list) or len(raw) > limit:
        raise ProtocolError('控件、选项或按钮数量超出限制。')
    result = [normalize(item) for item in raw]
    if len({item['id'] for item in result}) != len(result):
        raise ProtocolError('编号不能重复。')
    return result


def _option(raw):
    _shape(raw, ('id', 'label'))
    return {'id': _identifier(raw['id']), 'label': _string(raw['label'], 72)}


def _action(raw):
    _shape(raw, ('id', 'label'), ('primary',))
    result = _option({key: raw[key] for key in ('id', 'label')})
    return {**result, 'primary': _flag(raw.get('primary', False))}


def _control(raw):
    if not isinstance(raw, dict) or raw.get('kind') not in CONTROL_TYPES:
        raise ProtocolError('控件类型无效。')
    kind = raw['kind']
    fields = {'select': ('options',), 'file': ('mode',)}.get(kind, ())
    _shape(raw, ('id', 'kind', 'label', *fields), () if kind == 'file' else ('value',))
    result = {'id': _identifier(raw['id']), 'kind': kind, 'label': _string(raw['label'], 72)}
    if kind == 'select':
        result['options'] = _items(raw['options'], 50, _option)
    if kind == 'file':
        if raw['mode'] not in ('open', 'save', 'directory'):
            raise ProtocolError('文件选择方式无效。')
        result['mode'] = raw['mode']
    if 'value' in raw:
        value = raw['value']
        if kind == 'checkbox':
            _flag(value)
        elif kind == 'progress':
            if type(value) is not int or not 0 <= value <= 100:
                raise ProtocolError('进度须在 0 到 100 之间。')
        elif kind == 'select':
            if not isinstance(value, str) or value not in {item['id'] for item in result['options']}:
                raise ProtocolError('选中项不在选项列表中。')
        else:
            _string(value, 8000 if kind in ('text', 'textarea') else 1500)
        result['value'] = value
    return result


def decode(line):
    try:
        item = json.loads(line.decode('utf-8'))
        if not isinstance(item, dict):
            raise ProtocolError('插件消息必须是对象。')
        kind = item.get('type')
        if kind == 'panel':
            _shape(item, ('type', 'controls', 'actions'))
            return {'type': kind, 'controls': _items(item['controls'], 24, _control),
                    'actions': _items(item['actions'], 8, _action)}
        if kind == 'status':
            _shape(item, ('type', 'text'), ('busy',))
            return {'type': kind, 'text': _string(item['text'], 300),
                    **({'busy': _flag(item['busy'])} if 'busy' in item else {})}
        if kind == 'set':
            _shape(item, ('type', 'values'))
            values = item['values']
            if not isinstance(values, dict) or len(values) > 24:
                raise ProtocolError('输出值无效。')
            for key, value in values.items():
                _identifier(key)
                if type(value) is not int or not 0 <= value <= 100:
                    _string(value, 8000)
            return item
        if kind == 'request':
            method = item.get('method')
            if method not in ('navigate', 'context'):
                raise ProtocolError('宿主请求类型无效。')
            _shape(item, ('type', 'id', 'method', 'event'), ('page',) if method == 'navigate' else ())
            event = item['event']
            if type(event) is not int or not 1 <= event <= 2 ** 31 - 1:
                raise ProtocolError('操作事件编号无效。')
            result = {'type': kind, 'id': _identifier(item['id']), 'method': method, 'event': event}
            if method == 'navigate':
                result['page'] = _identifier(item.get('page'))
            return result
        raise ProtocolError('插件使用了未知消息类型。')
    except (UnicodeError, json.JSONDecodeError, RecursionError, TypeError) as error:
        raise ProtocolError('插件消息不是有效 UTF-8 JSON。') from error


class LineBuffer:
    def __init__(self):
        self.pending = b''

    def feed(self, data):
        if len(data) > MAX_LINE * 4:
            raise ProtocolError('插件发出的数据太多。')
        lines = (self.pending + data).split(b'\n')
        self.pending = lines.pop()
        if len(lines) > MAX_MESSAGES_PER_READ or any(len(line) > MAX_LINE for line in (*lines, self.pending)):
            raise ProtocolError('插件发出的消息太大或太密集。')
        return [decode(line) for line in lines if line.strip()]


def encode(item):
    line = json.dumps(item, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(line) > MAX_LINE:
        raise ProtocolError('发送给插件的内容太多，请缩短输入。')
    return line + b'\n'
